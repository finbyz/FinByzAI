from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import frappe
from frappe import _
from frappe.desk.form.assign_to import _add as add_assignment, close_all_assignments
from frappe.model.rename_doc import rename_doc
from frappe.utils import add_to_date, cint, get_system_timezone, now_datetime, validate_email_address

from .access import require_operate
from .configuration import automation_enabled, int_setting, workflow_runtime_allowed
from .constants import (
	ACTION_NODE_TYPES,
	EXTERNAL_ACTION_NODE_TYPES,
	MAX_RECURSION_DEPTH,
	MAX_SNAPSHOT_COLLECTION_ROWS,
	RETRY_DELAYS_SECONDS,
	ROLLBACK_SAFE_EXTERNAL_NODE_TYPES,
	RUN_TERMINAL_STATUSES,
	TOKEN_TERMINAL_STATUSES,
)
from .errors import AutomationCancelledError, AutomationError, AutomationTransientError
from .notifications import enqueue_notification_for_user
from .observability import increment_metric, record_enrollment_decision, record_incident
from .principal import (
	_assert_worker_execution,
	check_execution_permission,
	current_execution_user,
	execution_principal,
	preview_principal,
	is_valid_execution_user,
)
from .registry import CONTACT_CHANNEL_FIELDS, assert_field_access, is_eligible_doctype, round_robin_assignment
from .schema import (
	canonical_json,
	condition_fields,
	event_filter_matches,
	event_wait_data_source,
	event_wait_timeout_mode,
	evaluate_expression,
	parse_object,
	resolve_value,
)
from finbyzai.permission_messages import check_doc_permission

EMAIL_CHECK_UNKNOWN = "DNS_UNAVAILABLE"


def _email_check_reason(email: str) -> str | None:
	"""None when the address looks deliverable: valid syntax and a domain that accepts mail.

	EMAIL_CHECK_UNKNOWN when DNS could not answer, so nothing can be said either way.

	A mailbox cannot be confirmed without sending, so this stops at the domain's MX/A record.
	"""
	if not validate_email_address(email, throw=False):
		return "INVALID_FORMAT"
	domain = email.rsplit("@", 1)[-1].lower()
	try:
		import dns.exception
		import dns.resolver

		resolver = dns.resolver.Resolver()
		resolver.lifetime = 3
		try:
			answer = resolver.resolve(domain, "MX")
			# RFC 7505 "null MX" (MX 0 .): the domain explicitly accepts no mail.
			if all(str(record.exchange).rstrip(".") == "" for record in answer):
				return "NO_MAIL_SERVER"
			return None
		except dns.resolver.NoAnswer:
			resolver.resolve(domain, "A")
			return None
		except dns.resolver.NXDOMAIN:
			return "DOMAIN_NOT_FOUND"
	except dns.resolver.NoAnswer:
		return "NO_MAIL_SERVER"
	except dns.resolver.NXDOMAIN:
		return "DOMAIN_NOT_FOUND"
	except Exception:
		# DNS temporarily unavailable (timeout, no nameservers, resolver missing): the
		# address is neither proven nor disproven. Callers see EMAIL_CHECK_UNKNOWN and
		# can branch on it; it is never reported as "valid" without the flag.
		return EMAIL_CHECK_UNKNOWN


def _mail_servers(domain: str) -> list[str]:
	"""MX hosts of a domain, best first. A domain without MX records is its own mail server."""
	import dns.resolver

	resolver = dns.resolver.Resolver()
	resolver.lifetime = 3
	try:
		answer = resolver.resolve(domain, "MX")
		return [str(record.exchange).rstrip(".") for record in sorted(answer, key=lambda record: record.preference)]
	except dns.resolver.NoAnswer:
		return [domain]


def _public_address(host: str) -> str | None:
	"""First IP of `host` when every address it resolves to is public, else None."""
	import ipaddress
	import socket

	try:
		infos = socket.getaddrinfo(host, 25, proto=socket.IPPROTO_TCP)
	except (OSError, UnicodeError):
		return None
	addresses = []
	for info in infos:
		try:
			ip = ipaddress.ip_address(info[4][0])
		except ValueError:
			return None
		if not ip.is_global or ip.is_multicast:
			return None
		addresses.append(str(ip))
	return addresses[0] if addresses else None


def _mailbox_status(email: str, timeout: int = 8) -> str:
	"""WF-29: ask the recipient's mail server whether it accepts this address, without sending a message.

	"confirmed"   the server accepted the address and does not accept random addresses
	"not_found"   the server said the mailbox does not exist (a 5xx answer for this address)
	"unconfirmed" no clear answer: port 25 blocked, temporary error (greylisting), catch-all domain,
	              or a server that does not answer before the message is sent. Never a rejection.
	"""
	import smtplib

	domain = email.rsplit("@", 1)[-1].lower()
	sender = frappe.db.get_value("Email Account", {"default_outgoing": 1, "enable_outgoing": 1}, "email_id") or f"postmaster@{domain}"
	try:
		servers = _mail_servers(domain)[:2]
	except Exception:
		return "unconfirmed"
	for host in servers:
		# The MX host comes from record data (often a public web form). Only probe public
		# addresses, and connect to the checked IP so a second lookup cannot differ.
		address = _public_address(host)
		if not address:
			continue
		try:
			with smtplib.SMTP(address, 25, timeout=timeout) as smtp:
				smtp.ehlo_or_helo_if_needed()
				smtp.mail(sender)
				code, _message = smtp.rcpt(email)
				if 500 <= code < 600:
					return "not_found" if code in {550, 551, 553} else "unconfirmed"
				if code not in {250, 251}:
					return "unconfirmed"
				# A server that accepts anything (catch-all) proves nothing about this mailbox.
				probe_code, _message = smtp.rcpt(f"no-such-mailbox-{frappe.generate_hash(length=10)}@{domain}")
				return "unconfirmed" if probe_code in {250, 251} else "confirmed"
		except (OSError, smtplib.SMTPException):
			continue
	return "unconfirmed"


def _email_verification(email: str, check_mailbox: bool = False) -> dict:
	"""Syntax and domain check; with check_mailbox the mail server is asked about the mailbox too."""
	reason = _email_check_reason(email)
	unknown = reason == EMAIL_CHECK_UNKNOWN
	# valid stays True when DNS was unreachable, so an outage never rejects a good
	# address; `status` tells a workflow when the answer is only a guess.
	status = "unknown" if unknown else ("valid" if reason is None else "invalid")
	result = {
		"email": email,
		"valid": reason is None or unknown,
		"status": status,
		"reason": reason,
		"mailbox": "not_checked",
	}
	if reason is None and check_mailbox:
		result["mailbox"] = _mailbox_status(email)
		if result["mailbox"] == "not_found":
			result.update(valid=False, reason="MAILBOX_NOT_FOUND")
	return result


def _set_field(record, fieldname: str, value) -> None:
	"""Contact e-mail and phone live in child tables, so they are added as primary entries."""
	if record.doctype == "Contact" and fieldname in CONTACT_CHANNEL_FIELDS:
		value = str(value or "").strip()
		if not value:
			return
		if fieldname == "email_id":
			record.add_email(value, is_primary=1)
		else:
			record.add_phone(value, is_primary_mobile_no=1 if fieldname == "mobile_no" else 0, is_primary_phone=1 if fieldname == "phone" else 0)
		return
	record.set(fieldname, value)


CONTACT_MERGE_CHILD_KEYS = {
	"email_ids": ("email_id",),
	"phone_nos": ("phone",),
	"links": ("link_doctype", "link_name"),
}
CONTACT_MERGE_PRIMARY_FLAGS = {
	"email_ids": ("is_primary",),
	"phone_nos": ("is_primary_phone", "is_primary_mobile_no"),
	"links": (),
}
# Filled from the child tables by Contact.validate, or computed: never copied directly.
# Row identity and audit columns stay with the survivor, not copied from the removed Contact.
CONTACT_MERGE_CHILD_SKIP_COLUMNS = {
	"name", "parent", "parentfield", "parenttype", "idx", "owner", "creation", "modified", "modified_by", "docstatus",
}
CONTACT_MERGE_SKIP_FIELDS = {"email_id", "phone", "mobile_no", "full_name", "user", "name", "is_primary_contact"}


MERGE_CONTACT_LIMIT = 50


def _merge_target(enrolled: str, matches: list[str], keep: str) -> str:
	"""The one Contact that survives when the enrolled Contact and all its duplicates are merged (WF-24)."""
	if keep == "enrolled":
		return enrolled
	if keep == "match":
		return matches[0]  # the duplicates arrive oldest first
	created = dict(frappe.get_all("Contact", filters={"name": ["in", [enrolled, *matches]]}, fields=["name", "creation"], as_list=True))
	# A tie keeps the enrolled Contact when the older one wins, and the duplicate when the newer one wins.
	key = lambda name: (created.get(name), name != enrolled)
	return (max if keep == "newest" else min)([enrolled, *matches], key=key)


def _merge_contacts(enrolled: str, matches: list[str], keep: str, workflow: str = "") -> dict:
	"""Merge the enrolled Contact and every duplicate into one, and leave a note on the Contact that is kept."""
	target = _merge_target(enrolled, matches, keep)
	merged: list[str] = []
	copied = {"rows": [], "fields": []}
	for name in (enrolled, *matches):
		if name == target:
			continue
		part = _copy_contact_data(target, name)
		rename_doc("Contact", name, target, merge=True, ignore_permissions=True)
		merged.append(name)
		copied["rows"].extend(part["rows"])
		copied["fields"].extend(field for field in part["fields"] if field not in copied["fields"])
	summary = _("Merged {0} into {1}.").format(", ".join(merged), target)
	if workflow:
		summary = f"{summary} {_('Workflow {0}.').format(workflow)}"
	try:
		frappe.get_doc("Contact", target).add_comment("Info", summary)
	except Exception:
		frappe.log_error(title="Workflow merge note failed", message=f"Contact {target}: {summary}")
	return {"target": target, "merged": merged, "copied": copied, "summary": summary}


def _copy_contact_data(survivor_name: str, removed_name: str) -> dict:
	"""Copy rows and values that only the removed Contact has onto the survivor before the merge."""
	survivor = frappe.get_doc("Contact", survivor_name, for_update=True)
	removed = frappe.get_doc("Contact", removed_name)
	copied = {"rows": [], "fields": []}
	for table, keys in CONTACT_MERGE_CHILD_KEYS.items():
		def key(row):
			return tuple(str(row.get(field) or "").strip().lower() for field in keys)

		present = {key(row) for row in survivor.get(table) or []}
		for row in removed.get(table) or []:
			row_key = key(row)
			if not any(row_key) or row_key in present:
				continue
			values = {field: row.get(field) for field in row.meta.get_valid_columns() if field not in CONTACT_MERGE_CHILD_SKIP_COLUMNS}
			for flag in CONTACT_MERGE_PRIMARY_FLAGS[table]:
				# Keep the removed Contact's primary flag only when the survivor has none of that kind.
				if values.get(flag) and any(existing.get(flag) for existing in survivor.get(table) or []):
					values[flag] = 0
			survivor.append(table, values)
			present.add(row_key)
			copied["rows"].append({"table": table, "value": " / ".join(str(row.get(field) or "") for field in keys)})
	for field in survivor.meta.fields:
		if (
			field.fieldname in CONTACT_MERGE_SKIP_FIELDS
			or field.fieldtype in frappe.model.no_value_fields
			or field.fieldtype in frappe.model.table_fields
			or field.fieldtype == "Check"
			or field.read_only
		):
			continue
		if survivor.get(field.fieldname) in (None, "") and removed.get(field.fieldname) not in (None, ""):
			survivor.set(field.fieldname, removed.get(field.fieldname))
			copied["fields"].append(field.fieldname)
	if copied["rows"] or copied["fields"]:
		survivor.flags.ignore_mandatory = True
		survivor.save(ignore_permissions=True)
	return copied


def _notification_email_html(message: str, record, record_url: str) -> str:
	"""Plain notification text as e-mail HTML, with a link to the record."""
	from frappe.utils import escape_html

	body = escape_html(message or "").replace("\n", "<br>")
	label = escape_html(f"{_(record.doctype)} {record.name}")
	return f'<p>{body}</p><p><a href="{escape_html(record_url)}">{label}</a></p>'


def _notification_log_text(subject: str, message: str) -> dict:
	"""Subject and body for an in-app Notification Log, escaped because Desk shows them as HTML.

	Both can hold record values (for example a Lead name from a public web form).
	"""
	from frappe.utils import escape_html

	return {"subject": escape_html(subject or ""), "email_content": escape_html(message or "").replace("\n", "<br>")}


def _render_record_text(value, record) -> str:
	"""Fill {{ doc.field }} placeholders in comment and note text from the record."""
	text = str(value or "")
	if "{{" not in text and "{%" not in text:
		return text
	try:
		from .safe_template import render

		return render(text, {"doc": record}, finalize=lambda val: "" if val is None else val)
	except Exception as exc:
		# A bad placeholder must not fail the run; keep the text as typed. Say so in the
		# log, or a user later receives a literal "{{ doc.x }}" and nobody can tell why.
		frappe.logger("automation_runtime", allow_site=True).warning(
			"Template text kept as typed (%s: %s): %.200s", type(exc).__name__, exc, text
		)
		return text


def _new_trace_id() -> str:
	return frappe.generate_hash(length=20)


def _graph(version) -> dict:
	return parse_object(version.graph_json, "published workflow graph")


def accepts_manual_enrollment(version_name: str | None) -> bool:
	"""WF-04: a manual trigger, or the workflow setting that adds manual start to other triggers."""
	if not version_name:
		return False
	if published_trigger_type(version_name) == "trigger.manual":
		return True
	try:
		settings = parse_object(frappe.db.get_value("Automation Workflow Version", version_name, "settings_json") or "{}", "workflow settings")
	except Exception:
		return False
	return bool(cint(settings.get("allow_manual_enrollment")))


def published_trigger_type(version_name: str | None) -> str | None:
	"""Return the pinned version's start-node type, or None when no version is available."""
	if not version_name:
		return None
	version = frappe.get_doc("Automation Workflow Version", version_name)
	graph = _graph(version)
	start_node_id = graph.get("start_node_id")
	start_node = next((node for node in graph.get("nodes") or [] if node.get("id") == start_node_id), None)
	return str(start_node.get("type")) if start_node and start_node.get("type") else None


def _node_map(graph: dict) -> dict[str, dict]:
	return {node["id"]: node for node in graph.get("nodes") or []}


def _deduplicate_fields(node: dict) -> tuple[list[str], str]:
	config = node.get("config") or {}
	if cint(node.get("type_version") or 1) >= 2:
		return [str(field) for field in config.get("match_fields") or [] if str(field or "").strip()], str(config.get("match_mode") or "all")
	field = str(config.get("match_field") or "").strip()
	return ([field] if field else []), "all"


def _duplicate_filter(node: dict, record, values=None) -> tuple[dict, list[str]]:
	fields, mode = _deduplicate_fields(node)
	values = values or record
	predicates = [{field: values.get(field)} for field in fields if values.get(field) not in (None, "")]
	if not predicates or (mode == "all" and len(predicates) != len(fields)):
		return {}, []
	filters: dict[str, Any] = {"name": ("!=", record.name)}
	if mode == "all":
		for predicate in predicates:
			filters.update(predicate)
	else:
		filters["or_filters"] = predicates
	return filters, [next(iter(predicate)) for predicate in predicates]


def _find_duplicate(node: dict, record, values=None):
	filters, matched_fields = _duplicate_filter(node, record, values)
	if not filters:
		return None, []
	or_filters = filters.pop("or_filters", None)
	if not or_filters:
		return frappe.db.exists(record.doctype, filters), matched_fields
	rows = frappe.get_all(record.doctype, filters=filters, or_filters=or_filters, pluck="name", limit=1)
	return (rows[0] if rows else None), matched_fields


def _number(value: Any) -> float:
	if isinstance(value, bool):
		raise AutomationError(_("Boolean values cannot be converted to numbers."))
	if isinstance(value, (int, float)):
		return float(value)
	text = str(value or "").strip().replace("\u00a0", "").replace(" ", "")
	if not text:
		raise AutomationError(_("A numeric transform input is empty."))
	# Accept common 1,234.56 and 1.234,56 forms without depending on server locale.
	if "," in text and "." in text:
		decimal = "," if text.rfind(",") > text.rfind(".") else "."
		thousands = "." if decimal == "," else ","
		text = text.replace(thousands, "").replace(decimal, ".")
	elif "," in text:
		parts = text.split(",")
		text = ".".join(parts) if len(parts[-1]) != 3 else "".join(parts)
	text = re.sub(r"[^0-9+\-.]", "", text)
	try:
		return float(text)
	except ValueError as exc:
		raise AutomationError(_("Value {0} is not a number.").format(value)) from exc


def _readable_phone(raw: str, country_code: str, phone_format: str) -> str | None:
	"""WF-42: "0791234567" -> "+41 79 123 45 67" (or "+41791234567" with phone_format "e164").

	Returns None when the number cannot be parsed, so the caller keeps its digit-only fallback.
	"""
	try:
		import phonenumbers
	except ImportError:
		return None
	region = phonenumbers.region_code_for_country_code(cint(country_code)) or "CH"
	number = "+" + raw[2:] if raw.startswith("00") else raw
	try:
		parsed = phonenumbers.parse(number, region)
	except phonenumbers.NumberParseException:
		return None
	if not phonenumbers.is_possible_number(parsed):
		return None
	style = phonenumbers.PhoneNumberFormat.E164 if phone_format == "e164" else phonenumbers.PhoneNumberFormat.INTERNATIONAL
	return phonenumbers.format_number(parsed, style)


def _transform_output(config: dict, values: list[Any], *, seed: str) -> Any:
	operation = str(config.get("operation") or "")
	if operation == "coalesce":
		return next((item for item in values if item not in (None, "")), None)
	if operation == "concat":
		return str(config.get("separator") or "").join("" if item is None else str(item) for item in values)
	if operation == "upper":
		return str(values[0] if values else "").upper()
	if operation == "lower":
		return str(values[0] if values else "").lower()
	if operation == "parse_number":
		return _number(values[0])
	if operation == "format_number":
		decimals = min(max(cint(config.get("decimals", 2)), 0), 12)
		formatted = f"{_number(values[0]):,.{decimals}f}"
		if not cint(config.get("use_grouping", 1)):
			formatted = formatted.replace(",", "")
		return formatted
	if operation == "format_phone":
		digits = re.sub(r"\D", "", str(values[0] if values else ""))
		if not 3 <= len(digits) <= 15:
			raise AutomationError(_("Phone transform requires between 3 and 15 digits."))
		raw = str(values[0]).strip()
		# Default country is Switzerland (41) when the step sets none.
		country_code = re.sub(r"\D", "", str(config.get("country_code") or "")) or "41"
		readable = _readable_phone(raw, country_code, str(config.get("phone_format") or "international"))
		if readable:
			return readable
		if raw.startswith("00"):
			digits = digits[2:]
		elif not raw.startswith("+") and not digits.startswith(country_code):
			digits = country_code + digits.lstrip("0")
		return f"+{digits}"
	if operation == "format_currency":
		decimals = min(max(cint(config.get("decimals", 2)), 0), 12)
		currency = str(config.get("currency") or "").strip()
		return f"{currency} {_number(values[0]):,.{decimals}f}".strip()
	if operation == "random_number":
		minimum = float(config.get("minimum", 0))
		maximum = float(config.get("maximum", 100))
		fraction = int.from_bytes(hashlib.sha256(seed.encode()).digest()[:8], "big") / 2**64
		value = minimum + fraction * (maximum - minimum)
		return int(value) if cint(config.get("integer", 1)) else value
	if operation == "math":
		numbers = [_number(value) for value in values]
		if not numbers:
			raise AutomationError(_("Math transform needs at least one input."))
		result = numbers[0]
		for number in numbers[1:]:
			math_operation = str(config.get("math_operation") or "add")
			if math_operation == "add": result += number
			elif math_operation == "subtract": result -= number
			elif math_operation == "multiply": result *= number
			elif math_operation == "divide":
				if number == 0: raise AutomationError(_("Math transform cannot divide by zero."))
				result /= number
			elif math_operation == "modulo":
				if number == 0: raise AutomationError(_("Math transform cannot divide by zero."))
				result %= number
			elif math_operation == "power": result **= number
		return result
	raise AutomationError(_("Unsupported transform operation."))


def _record_key(doctype: str, name: str) -> str:
	return f"{doctype}:{name}"


def _record_fields(graph: dict, settings: dict) -> set[str]:
	"""Find the already-validated primary-record fields needed by the pinned version."""
	fields = set(condition_fields(settings.get("goal_condition")))
	fields.update(condition_fields(settings.get("eligibility_condition")))
	for node in graph.get("nodes") or []:
		config = node.get("config") or {}
		field_by_type = {
			"condition.switch": "field",
			"delay.until_date": "field",
			"transform.associated_record": "reference_field",
			"transform.child_records": "child_table_field",
		}.get(node.get("type"))
		if field_by_type and config.get(field_by_type):
			fields.add(str(config[field_by_type]))
		if node.get("type") == "condition.deduplicate":
			fields.update(_deduplicate_fields(node)[0])
	stack: list[Any] = [node.get("config") or {} for node in graph.get("nodes") or []]
	while stack:
		value = stack.pop()
		if isinstance(value, dict):
			fields.update(condition_fields(value.get("condition")))
			if value.get("kind") == "record_field" and value.get("field"):
				fields.add(str(value["field"]))
			if value.get("field") and value.get("kind") is None and set(value).intersection({"offset_minutes", "seconds"}):
				fields.add(str(value["field"]))
			stack.extend(value.values())
		elif isinstance(value, list):
			stack.extend(value)
	return fields


def _child_snapshot_fields(graph: dict) -> dict[str, set[str]]:
	result: dict[str, set[str]] = {}
	for node in graph.get("nodes") or []:
		if node.get("type") != "transform.child_records":
			continue
		config = node.get("config") or {}
		parent_field = str(config.get("child_table_field") or "")
		child_field = str(config.get("fetch_field") or "")
		if parent_field and child_field:
			result.setdefault(parent_field, set()).add(child_field)
	return result


def _table_multiselect_definition(doctype: str, fieldname: str):
	field = frappe.get_meta(doctype).get_field(fieldname)
	if not field or field.fieldtype != "Table MultiSelect" or not field.options:
		return None
	child_meta = frappe.get_meta(field.options)
	links = [child for child in child_meta.fields if child.fieldtype == "Link"]
	listed = [child for child in links if child.in_list_view]
	link = listed[0] if len(listed) == 1 else links[0] if len(links) == 1 else None
	if not link or not link.options:
		raise AutomationError(_("Table MultiSelect {0}.{1} has no unambiguous Link field.").format(doctype, fieldname))
	return field, link


def _multiselect_names(doctype: str, fieldname: str, value: Any, *, validate_links: bool = False) -> list[str]:
	definition = _table_multiselect_definition(doctype, fieldname)
	if not definition:
		raise AutomationError(_("Field {0}.{1} is not a Table MultiSelect field.").format(doctype, fieldname))
	_field, link = definition
	if value in (None, ""):
		return []
	if not isinstance(value, list):
		raise AutomationError(_("Table MultiSelect values must be a list."))
	result = []
	for item in value:
		if isinstance(item, str):
			candidate = item
		elif hasattr(item, "get"):
			candidate = item.get(link.fieldname)
		else:
			candidate = None
		candidate = str(candidate or "").strip()
		if not candidate or candidate in result:
			continue
		if validate_links and not frappe.db.exists(link.options, candidate):
			raise AutomationError(_("{0} {1} does not exist.").format(link.options, candidate))
		result.append(candidate)
	return result


def _snapshot_record(record, graph: dict, settings: dict) -> dict:
	values = {"doctype": record.doctype, "name": record.name}
	child_fields = _child_snapshot_fields(graph)
	child_snapshots: dict[str, list[dict]] = {}
	for fieldname in sorted(_record_fields(graph, settings)):
		field = frappe.get_meta(record.doctype).get_field(fieldname)
		value = record.get(fieldname)
		if field and field.fieldtype == "Table MultiSelect":
			names = _multiselect_names(record.doctype, fieldname, value)
			if len(names) > MAX_SNAPSHOT_COLLECTION_ROWS:
				raise AutomationError(_("Collection field {0} exceeds the snapshot row limit.").format(fieldname))
			values[fieldname] = sorted(names)
			definition = _table_multiselect_definition(record.doctype, fieldname)
			link_field = definition[1].fieldname if definition else None
			wanted = child_fields.get(fieldname, set()) - ({link_field} if link_field else set())
			if wanted:
				child_snapshots[fieldname] = [
					{child_field: row.get(child_field) for child_field in sorted(wanted)}
					for row in (value or [])
				]
		elif field and field.fieldtype == "Table":
			rows = value or []
			if len(rows) > MAX_SNAPSHOT_COLLECTION_ROWS:
				raise AutomationError(_("Collection field {0} exceeds the snapshot row limit.").format(fieldname))
			wanted = child_fields.get(fieldname, set())
			values[fieldname] = [
				{child_field: row.get(child_field) for child_field in sorted(wanted)} for row in rows
			]
		else:
			values[fieldname] = value
	if child_snapshots:
		values["__automation_child_records__"] = child_snapshots
	stack = [graph, settings]
	segment_matches = {}
	while stack:
		value = stack.pop()
		if isinstance(value, dict):
			if value.get("kind") == "predicate" and value.get("operator") == "in_segment":
				segment_matches[str(value.get("value"))] = evaluate_expression(value, record)
			else:
				stack.extend(value.values())
		elif isinstance(value, list):
			stack.extend(value)
	if segment_matches:
		values["__automation_segment_matches__"] = segment_matches
	return values


def _read_record(run, current_record):
	if str(run.read_mode or "CURRENT") != "ENROLLMENT_SNAPSHOT":
		return current_record
	snapshot = parse_object(run.enrollment_snapshot_json or "{}", "enrollment snapshot")
	return frappe._dict(snapshot)


def _trigger_condition(graph: dict) -> dict | None:
	start = _node_map(graph).get(graph.get("start_node_id")) or {}
	return (start.get("config") or {}).get("condition")


def _policy_dependency_fields(settings: dict, graph: dict) -> set[str]:
	"""Fields whose live changes can alter an active run's lifecycle."""
	fields = set(condition_fields(settings.get("goal_condition")))
	if cint(settings.get("unenroll_when_ineligible")):
		fields.update(condition_fields(settings.get("eligibility_condition") or _trigger_condition(graph)))
	return fields


def _active_policy_candidates(record_doctype: str, record_name: str) -> list[dict]:
	if not frappe.db.table_exists("Automation Run"):
		return []
	runs = frappe.get_list(
		"Automation Run",
		filters={
			"record_doctype": record_doctype,
			"record_name": record_name,
			"status": ["in", ["QUEUED", "RUNNING", "WAITING"]],
		},
		fields=["name", "workflow", "workflow_version", "read_mode"],
		order_by="creation asc",
		ignore_permissions=True,
		limit=0,
	)
	if not runs:
		return []
	workflow_names = sorted({row.workflow for row in runs})
	workflow_states = {
		row.name: row.status
		for row in frappe.get_list(
			"Automation Workflow",
			filters={"name": ["in", workflow_names]},
			fields=["name", "status"],
			ignore_permissions=True,
			limit=0,
		)
	}
	allowed = {
		workflow_name
		for workflow_name in workflow_names
		if workflow_states.get(workflow_name) == "ACTIVE" and workflow_runtime_allowed(workflow_name)
	}
	version_names = sorted({row.workflow_version for row in runs if row.workflow in allowed})
	if not version_names:
		return []
	versions = {
		row.name: row
		for row in frappe.get_list(
			"Automation Workflow Version",
			filters={"name": ["in", version_names]},
			fields=["name", "workflow", "settings_json", "graph_json", "execution_user"],
			ignore_permissions=True,
			limit=0,
		)
	}
	candidates = []
	for run in runs:
		version = versions.get(run.workflow_version)
		if not version or run.workflow not in allowed or version.workflow != run.workflow:
			continue
		settings = parse_object(version.settings_json or "{}", "workflow settings")
		read_mode = str(run.read_mode or settings.get("read_mode") or "CURRENT").upper()
		has_goal_events = bool(settings.get("goal_events"))
		if read_mode == "ENROLLMENT_SNAPSHOT" and not has_goal_events:
			continue
		graph = parse_object(version.graph_json, "published workflow graph")
		dependencies = _policy_dependency_fields(settings, graph) if read_mode != "ENROLLMENT_SNAPSHOT" else set()
		if dependencies or has_goal_events:
			candidates.append(
				{
					"run": run.name,
					"workflow": run.workflow,
					"version": version,
					"settings": settings,
					"graph": graph,
					"dependencies": dependencies,
				}
			)
	return candidates


def active_policy_dependency_fields(record_doctype: str, record_name: str) -> set[str]:
	"""Fast capture-time union used to avoid irrelevant outbox traffic."""
	fields: set[str] = set()
	for candidate in _active_policy_candidates(record_doctype, record_name):
		fields.update(candidate["dependencies"])
	return fields


def _matching_suppression(workflow_name: str, record) -> Any | None:
	"""The rule that keeps `record` out of the workflow. One lookup, shared with the
	send-time consent check (finbyzai.hub.channels.consent.can_send)."""
	from finbyzai.hub.channels.consent import suppression_rule

	return suppression_rule(workflow_name, record)


def _timeline_note(doctype: str, name: str, text: str) -> None:
	"""EM-36: one line on the record's timeline. A failure here never stops the workflow."""
	if not doctype or not name or not frappe.db.exists(doctype, name):
		return
	try:
		frappe.get_doc({
			"doctype": "Comment", "comment_type": "Info", "reference_doctype": doctype,
			"reference_name": name, "content": text,
		}).insert(ignore_permissions=True)
	except Exception:
		frappe.log_error(title="Workflow timeline note failed")


def _workflow_title(workflow_name: str) -> str:
	return frappe.db.get_value("Automation Workflow", workflow_name, "title") or workflow_name


def _append_event(
	run_name: str, event_type: str, *, node_id: str | None = None, payload: dict | None = None, occurred_at=None
) -> None:
	# The run row serializes event writers. Derive the next sequence from the
	# append-only event stream so a stale in-memory Run document cannot reuse it.
	frappe.db.get_value("Automation Run", run_name, "name", for_update=True)
	state_version = cint(
		frappe.db.get_value("Automation Run Event", {"run": run_name}, [{"MAX": "sequence_no"}])
	) + 1
	frappe.db.set_value("Automation Run", run_name, "state_version", state_version, update_modified=False)
	frappe.get_doc(
		{
			"doctype": "Automation Run Event",
			"run": run_name,
			"sequence_no": state_version,
			"event_type": event_type,
			"node_id": node_id,
			"payload_json": json.dumps(payload or {}, default=str),
			"occurred_at": occurred_at or now_datetime(),
		}
	).insert(ignore_permissions=True)
	frappe.publish_realtime(
		"automation_run_updated",
		{"run_id": run_name, "event_type": event_type, "node_id": node_id, "sequence_no": state_version},
		doctype="Automation Run",
		docname=run_name,
		after_commit=True,
	)


def _cancel_open_run_artifacts(
	run_name: str,
	*,
	completed_at: datetime,
	include_running_tokens: bool = False,
	error_code: str = "WF_RUN_CANCELLED",
	error_message: str = "Workflow run was cancelled.",
) -> None:
	"""Close every durable child row when a run reaches a cancelled state."""
	token_terminal = list(TOKEN_TERMINAL_STATUSES)
	if not include_running_tokens:
		token_terminal.append("RUNNING")
	frappe.db.set_value(
		"Automation Run Token",
		{"run": run_name, "status": ["not in", token_terminal]},
		{
			"status": "CANCELLED",
			"completed_at": completed_at,
			"lease_owner": None,
			"lease_until": None,
			"error_message": error_message,
		},
		update_modified=False,
	)
	frappe.db.set_value(
		"Automation Action Attempt",
		{"run": run_name, "status": ["in", ["STARTED", "WAITING"]]},
		{
			"status": "CANCELLED",
			"completed_at": completed_at,
			"error_code": error_code,
			"error_message": error_message,
		},
		update_modified=False,
	)
	frappe.db.set_value(
		"Automation Timer",
		{"run": run_name, "status": "ACTIVE"},
		{"status": "CANCELLED", "released_at": completed_at},
		update_modified=False,
	)
	if frappe.db.table_exists("Automation Human Approval"):
		approval_rows = frappe.get_all(
			"Automation Human Approval",
			filters={"run": run_name, "status": "PENDING"},
			fields=["name", "todo"],
			limit_page_length=0,
		)
		if approval_rows:
			frappe.db.set_value(
				"Automation Human Approval",
				{"name": ["in", [row.name for row in approval_rows]]},
				{"status": "CANCELLED", "decision_comment": error_message, "reviewed_at": completed_at},
				update_modified=False,
			)
			for row in approval_rows:
				if row.todo:
					frappe.db.set_value("ToDo", row.todo, "status", "Cancelled", update_modified=False)


def _queue_token(token_name: str) -> None:
	if not automation_enabled():
		return
	site = str(getattr(frappe.local, "site", "site")).replace(".", "-")
	frappe.enqueue(
		"finbyzai.workflow_builder.engine.execute_token",
		token_name=token_name,
		queue="default",
		enqueue_after_commit=True,
		job_id=f"automation-{site}-token-{token_name}",
		deduplicate=True,
	)


def _agent_automation_limit_hit(workflow_name: str, record_key: str, limits: dict, skip: tuple[str, ...] = ()) -> str | None:
	"""Check limits under the workflow row lock held by enroll(), which serializes
	enrolments of one workflow. (frappe.get_all takes no for_update; it was passed here
	before and failed on every enrolment.)"""
	now = now_datetime()
	base = {"workflow": workflow_name}

	def at_limit(filters, limit):
		return len(frappe.get_all(
			"Automation Run", filters={**base, **filters}, pluck="name",
			limit_page_length=limit,
		)) >= limit

	debounce = max(cint(limits.get("debounce_seconds")), 0)
	if debounce and at_limit({"record_key": record_key, "creation": [">", add_to_date(now, seconds=-debounce)]}, 1):
		return "AUTOMATION_DEBOUNCED"
	max_runs = max(cint(limits.get("max_runs_per_hour")), 0)
	if max_runs and at_limit({"creation": [">", add_to_date(now, hours=-1)]}, max_runs):
		return "AUTOMATION_RATE_LIMIT"
	max_open = max(cint(limits.get("max_concurrent_runs")), 0)
	# a person who picks records and presses Run chooses the load; "concurrency" may be skipped
	if max_open and "concurrency" not in skip and at_limit({"status": ["not in", sorted(RUN_TERMINAL_STATUSES)]}, max_open):
		return "AUTOMATION_CONCURRENCY_LIMIT"
	return None


def enroll(
	workflow_name: str,
	record_doctype: str,
	record_name: str,
	*,
	source: str,
	occurrence_key: str,
	workflow_version: str | None = None,
	require_active_version: bool = False,
	causation_id: str | None = None,
	recursion_depth: int = 0,
	skip_limits: tuple[str, ...] = (),
	event_topic: str | None = None,
	event_payload: dict | None = None,
) -> str | None:
	if not workflow_runtime_allowed(workflow_name):
		return None
	workflow = frappe.get_doc("Automation Workflow", workflow_name, for_update=True)
	if workflow.status != "ACTIVE" or not workflow.active_version:
		return None
	if workflow.primary_doctype != record_doctype or not frappe.db.exists(record_doctype, record_name):
		return None
	if recursion_depth > int_setting("max_recursion_depth", MAX_RECURSION_DEPTH):
		return None
	version = frappe.get_doc("Automation Workflow Version", workflow_version or workflow.active_version)
	if require_active_version and version.name != workflow.active_version:
		return None
	if version.workflow != workflow.name:
		raise AutomationError(_("The requested workflow version does not belong to this workflow."))
	if version.primary_doctype != record_doctype:
		raise AutomationError(_("The requested workflow version cannot enroll this DocType."))
	settings = parse_object(version.settings_json or "{}", "workflow settings")
	graph = _graph(version)
	record = frappe.get_doc(record_doctype, record_name)
	trace_id = _new_trace_id()
	if not frappe.has_permission(record_doctype, ptype="read", doc=record, user=version.execution_user):
		record_enrollment_decision(
			workflow=workflow.name, workflow_version=version.name, record_doctype=record_doctype,
			record_name=record_name, source=source, occurrence_key=occurrence_key, decision="REJECTED",
			reason_code="RECORD_PERMISSION_DENIED", evidence={}, trace_id=trace_id,
		)
		return None
	eligibility = settings.get("eligibility_condition") or _trigger_condition(graph)
	with preview_principal(version.execution_user):
		eligible = evaluate_expression(eligibility, record)
	if eligibility and not eligible:
		record_enrollment_decision(
			workflow=workflow.name, workflow_version=version.name, record_doctype=record_doctype,
			record_name=record_name, source=source, occurrence_key=occurrence_key, decision="REJECTED",
			reason_code="ELIGIBILITY_CONDITION_FALSE", evidence={"fields": sorted(condition_fields(eligibility))}, trace_id=trace_id,
		)
		return None
	read_mode = str(settings.get("read_mode") or "CURRENT").upper()
	if read_mode not in {"CURRENT", "ENROLLMENT_SNAPSHOT"}:
		raise AutomationError(_("Published workflow has an invalid record read mode."))
	suppression = _matching_suppression(workflow.name, record)
	if suppression:
		record_enrollment_decision(
			workflow=workflow.name, workflow_version=version.name, record_doctype=record_doctype,
			record_name=record_name, source=source, occurrence_key=occurrence_key, decision="SUPPRESSED",
			reason_code="SUPPRESSION_RULE", evidence={"rule": suppression.name, "title": suppression.title}, trace_id=trace_id,
		)
		return None
	goal_condition = settings.get("goal_condition")
	with preview_principal(version.execution_user):
		goal_met = evaluate_expression(goal_condition, record) if goal_condition else False
	if goal_met:
		record_enrollment_decision(
			workflow=workflow.name, workflow_version=version.name, record_doctype=record_doctype,
			record_name=record_name, source=source, occurrence_key=occurrence_key, decision="GOAL_ALREADY_MET",
			reason_code="GOAL_CONDITION_TRUE", evidence={"fields": sorted(condition_fields(goal_condition))}, trace_id=trace_id,
		)
		return None
	reenrollment = str(settings.get("reenrollment") or "NEVER").upper()
	duplicate_occurrence = frappe.db.get_value(
		"Automation Enrollment Ledger",
		{
			"workflow": workflow.name,
			"record_key": _record_key(record_doctype, record_name),
			"occurrence_key": occurrence_key,
		},
		"name",
		for_update=True,
	)
	if duplicate_occurrence:
		record_enrollment_decision(
			workflow=workflow.name, workflow_version=version.name, record_doctype=record_doctype,
			record_name=record_name, source=source, occurrence_key=occurrence_key, decision="DUPLICATE",
			reason_code="OCCURRENCE_ALREADY_PROCESSED", evidence={"ledger": duplicate_occurrence}, trace_id=trace_id,
		)
		return None
	previous = frappe.db.get_value(
		"Automation Enrollment Ledger",
		{"workflow": workflow.name, "record_key": _record_key(record_doctype, record_name)},
		["name", "run", "enrollment_count"],
		as_dict=True,
		order_by="creation desc",
		for_update=True,
	)
	if previous and reenrollment == "NEVER":
		record_enrollment_decision(
			workflow=workflow.name, workflow_version=version.name, record_doctype=record_doctype,
			record_name=record_name, source=source, occurrence_key=occurrence_key, decision="DUPLICATE",
			reason_code="REENROLLMENT_DISABLED", evidence={"previous_run": previous.run}, trace_id=trace_id,
		)
		return None
	if previous and reenrollment == "AFTER_COMPLETION":
		previous_status = frappe.db.get_value("Automation Run", previous.run, "status")
		if previous_status not in RUN_TERMINAL_STATUSES:
			record_enrollment_decision(
				workflow=workflow.name, workflow_version=version.name, record_doctype=record_doctype,
				record_name=record_name, source=source, occurrence_key=occurrence_key, decision="REJECTED",
				reason_code="PREVIOUS_RUN_ACTIVE", evidence={"previous_run": previous.run, "status": previous_status}, trace_id=trace_id,
			)
			return None
	limits = settings.get("agent_automation_limits")
	if isinstance(limits, dict) and (reason := _agent_automation_limit_hit(workflow.name, _record_key(record_doctype, record_name), limits, skip_limits)):
		record_enrollment_decision(
			workflow=workflow.name, workflow_version=version.name, record_doctype=record_doctype,
			record_name=record_name, source=source, occurrence_key=occurrence_key, decision="REJECTED",
			reason_code=reason, evidence={}, trace_id=trace_id,
		)
		return None
	if reenrollment not in {"NEVER", "AFTER_COMPLETION", "ALWAYS"}:
		raise AutomationError(_("Published workflow has an invalid re-enrollment policy."))
	from .commerce import event_context
	try:
		context = event_context(event_topic, event_payload, version.execution_user)
	except frappe.PermissionError:
		record_enrollment_decision(
			workflow=workflow.name, workflow_version=version.name, record_doctype=record_doctype,
			record_name=record_name, source=source, occurrence_key=occurrence_key, decision="REJECTED",
			reason_code="EVENT_SOURCE_PERMISSION_DENIED", evidence={}, trace_id=trace_id,
		)
		return None
	snapshot = {}
	if read_mode == "ENROLLMENT_SNAPSHOT":
		with preview_principal(version.execution_user):
			snapshot = _snapshot_record(record, graph, settings)
	run = frappe.get_doc(
		{
			"doctype": "Automation Run",
			"workflow": workflow.name,
			"workflow_version": version.name,
			"record_doctype": record_doctype,
			"record_name": record_name,
			"record_key": _record_key(record_doctype, record_name),
			"source": source,
			"read_mode": read_mode,
			"enrollment_snapshot_json": json.dumps(snapshot, default=str) if snapshot else None,
			"event_context_json": json.dumps(context, default=str) if context else None,
			"status": "QUEUED",
			"trace_id": trace_id,
			"causation_id": causation_id,
			"recursion_depth": recursion_depth,
			"state_version": 0,
		}
	).insert(ignore_permissions=True)
	frappe.get_doc(
		{
			"doctype": "Automation Enrollment Ledger",
			"workflow": workflow.name,
			"record_doctype": record_doctype,
			"record_name": record_name,
			"record_key": _record_key(record_doctype, record_name),
			"run": run.name,
			"occurrence_key": occurrence_key,
			"enrollment_count": cint(previous.enrollment_count) + 1 if previous else 1,
			"last_enrolled_at": now_datetime(),
		}
	).insert(ignore_permissions=True)
	token = frappe.get_doc(
		{
			"doctype": "Automation Run Token",
			"run": run.name,
			"node_id": graph["start_node_id"],
			"occurrence": 1,
			"status": "READY",
			"available_at": now_datetime(),
			"attempts": 0,
		}
	).insert(ignore_permissions=True)
	_append_event(run.name, "RUN_CREATED", payload={"source": source, "record_key": run.record_key})
	record_enrollment_decision(
		workflow=workflow.name, workflow_version=version.name, record_doctype=record_doctype,
		record_name=record_name, source=source, occurrence_key=occurrence_key, decision="ENROLLED",
		reason_code="MATCHED", evidence={"read_mode": read_mode}, trace_id=trace_id, run=run.name,
	)
	_timeline_note(record_doctype, record_name, _("Entered workflow {0}.").format(_workflow_title(workflow.name)))
	_queue_token(token.name)
	return run.name


def _completed_outputs(run_name: str) -> dict[str, Any]:
	outputs = {}
	for row in frappe.get_list(
		"Automation Run Token",
		filters={"run": run_name, "status": "COMPLETED"},
		fields=["node_id", "output_json"],
		ignore_permissions=True,
		limit=0,
	):
		outputs[row.node_id] = json.loads(row.output_json or "{}")
	return outputs


def _assignments(config: dict, *, record, outputs: dict[str, Any]) -> dict:
	values = {}
	for assignment in config.get("assignments") or []:
		fieldname = assignment.get("field")
		if not fieldname:
			raise AutomationError(_("Every assignment needs a field."))
		values[fieldname] = resolve_value(assignment.get("value"), record=record, outputs=outputs)
	return values


def _update_assignments(config: dict, *, value_record, live_record, outputs: dict[str, Any]) -> dict:
	values = {}
	for assignment in config.get("assignments") or []:
		fieldname = str(assignment.get("field") or "").strip()
		if not fieldname:
			raise AutomationError(_("Every assignment needs a field."))
		operation = str(assignment.get("operation") or "set")
		if operation == "clear":
			values[fieldname] = [] if _table_multiselect_definition(live_record.doctype, fieldname) else None
			continue
		resolved = resolve_value(assignment.get("value"), record=value_record, outputs=outputs)
		if operation == "set":
			values[fieldname] = resolved
			continue
		if operation not in {"append", "remove"} or not _table_multiselect_definition(live_record.doctype, fieldname):
			raise AutomationError(_("Append and remove are available only for Table MultiSelect fields."))
		current = _multiselect_names(live_record.doctype, fieldname, live_record.get(fieldname))
		requested = _multiselect_names(live_record.doctype, fieldname, resolved, validate_links=True)
		if operation == "append":
			values[fieldname] = [*current, *(name for name in requested if name not in current)]
		else:
			removed = set(requested)
			values[fieldname] = [name for name in current if name not in removed]
	return values


def _coerce_assignment_value(doctype: str, fieldname: str, value: Any) -> Any:
	definition = _table_multiselect_definition(doctype, fieldname)
	if not definition:
		return value
	_field, link = definition
	return [{link.fieldname: name} for name in _multiselect_names(doctype, fieldname, value, validate_links=True)]


def _effect_key(run_name: str, node_id: str, occurrence: int) -> str:
	return f"{run_name}:{node_id}:{occurrence}"


def _calculate_numeric_adjustment(current: float, operation: str, amount: float) -> float:
	if operation == "add":
		return current + amount
	if operation == "subtract":
		return current - amount
	if operation == "multiply":
		return current * amount
	if operation == "set":
		return amount
	raise AutomationError(_("Unsupported numeric adjustment operation."))


NOTIFY_AUDIENCE_LIMIT = 500


def _fixed_delay_due_at(config: dict, current=None):
	current = current or now_datetime()
	if str(config.get("duration_unit") or "") != "business_days":
		return add_to_date(current, seconds=cint(config.get("seconds")))
	days = max(cint(config.get("duration")), 1)
	due_at = current
	while days:
		due_at += timedelta(days=1)
		if due_at.weekday() < 5:
			days -= 1
	return due_at


def _next_round_robin_member(run, node: dict, users: list[str]) -> str:
	"""Atomically advance the immutable workflow-version/node cursor."""
	cursor_key = hashlib.sha256(f"{run.workflow_version}\0{node['id']}".encode()).hexdigest()
	# A missing-row SELECT followed by INSERT takes competing InnoDB gap locks and
	# can deadlock under the exact concurrent burst this cursor must serialize.
	# Upsert the identity first, then lock the one materialized row.
	cursor_table = frappe.qb.DocType("Automation Round Robin Cursor")
	now = now_datetime()
	(
		frappe.qb.into(cursor_table)
		.columns(
			cursor_table.name,
			cursor_table.creation,
			cursor_table.modified,
			cursor_table.modified_by,
			cursor_table.owner,
			cursor_table.docstatus,
			cursor_table.idx,
			cursor_table.cursor_key,
			cursor_table.workflow_version,
			cursor_table.node_id,
			cursor_table.next_index,
		)
		.insert(
			frappe.generate_hash(length=10), now, now, current_execution_user(), current_execution_user(),
			0, 0, cursor_key, run.workflow_version, node["id"], 0,
		)
		.on_duplicate_key_update(cursor_table.cursor_key, cursor_key)
	).run()
	cursor_name = frappe.db.get_value(
		"Automation Round Robin Cursor", {"cursor_key": cursor_key}, "name", for_update=True
	)
	cursor = frappe.get_doc("Automation Round Robin Cursor", cursor_name)
	index = cint(cursor.next_index) % len(users)
	cursor.next_index = cint(cursor.next_index) + 1
	cursor.member_hash = hashlib.sha256(canonical_json(users).encode()).hexdigest()
	cursor.save(ignore_permissions=True)
	return users[index]


def _round_robin_users(config: dict) -> tuple[list[str], dict]:
	"""Resolve the configured pool without guessing between usernames and User Groups."""
	assignment = round_robin_assignment(config)
	group = assignment["group"]
	if assignment["assignment_type"] == "group":
		if not group or not frappe.db.exists("User Group", group):
			raise AutomationError(_("Choose an existing User Group for round robin assignment."))
		members = [
			row.user
			for row in frappe.get_list(
				"User Group Member",
				filters={"parent": group},
				fields=["user"],
				ignore_permissions=True,
				order_by="idx asc",
				limit=0,
			)
			if row.user
		]
		users = _enabled_user_names(members)
	elif assignment["assignment_type"] == "users":
		users = _enabled_user_names(assignment["users"])
	elif assignment["assignment_type"] == "legacy":
		if not group:
			raise AutomationError(_("Round robin assignment requires a member pool."))
		if frappe.db.exists("User Group", group):
			members = [
				row.user
				for row in frappe.get_list(
					"User Group Member",
					filters={"parent": group},
					fields=["user"],
					ignore_permissions=True,
					order_by="idx asc",
					limit=0,
				)
				if row.user
			]
			users = _enabled_user_names(members)
		else:
			users = _enabled_user_names([u.strip() for u in group.replace(";", ",").split(",") if u.strip()])
	else:
		raise AutomationError(_("Choose User Group or Specific Users for round robin assignment."))
	if not users:
		raise AutomationError(_("The round robin member pool has no enabled users."))
	return users, assignment


def _reserve_drip_slot(run, node: dict, config: dict) -> dict:
	"""Reserve one durable, transaction-locked batch slot for this node."""
	cursor_key = hashlib.sha256(f"{run.workflow_version}\0{node['id']}\0drip".encode()).hexdigest()
	cursor_table = frappe.qb.DocType("Automation Drip Cursor")
	now = now_datetime()
	(
		frappe.qb.into(cursor_table)
		.columns(
			cursor_table.name,
			cursor_table.creation,
			cursor_table.modified,
			cursor_table.modified_by,
			cursor_table.owner,
			cursor_table.docstatus,
			cursor_table.idx,
			cursor_table.cursor_key,
			cursor_table.workflow_version,
			cursor_table.node_id,
			cursor_table.window_start,
			cursor_table.issued,
		)
		.insert(
			frappe.generate_hash(length=10), now, now, current_execution_user(), current_execution_user(),
			0, 0, cursor_key, run.workflow_version, node["id"], now, 0,
		)
		.on_duplicate_key_update(cursor_table.cursor_key, cursor_key)
	).run()
	# Read and write the locked row directly. frappe.get_doc would use the transaction's older
	# snapshot under REPEATABLE READ, so concurrent runs failed with "not found" or
	# "modified after you have opened it" (WF-41 at volume).
	cursor = frappe.db.get_value(
		"Automation Drip Cursor", {"cursor_key": cursor_key}, ["name", "window_start", "issued"], as_dict=True, for_update=True
	)
	if not cursor:
		raise AutomationError(_("The drip batch cursor could not be reserved."))
	window_start = frappe.utils.get_datetime(cursor.window_start)
	issued = cint(cursor.issued)
	batch_size = cint(config.get("batch_size"))
	interval = cint(config.get("interval_seconds"))
	if window_start <= now and (now - window_start).total_seconds() >= interval:
		window_start = now
		issued = 0
	if issued >= batch_size:
		window_start = max(window_start, now)
		window_start = add_to_date(window_start, seconds=interval)
		issued = 0
	issued += 1
	frappe.db.set_value(
		"Automation Drip Cursor", cursor.name, {"window_start": window_start, "issued": issued}, update_modified=True
	)
	return {"due_at": str(window_start), "batch_size": batch_size, "position": issued, "released": window_start <= now}


def _enabled_user_names(identifiers: list[str]) -> list[str]:
	users: list[str] = []
	seen: set[str] = set()
	for identifier in identifiers:
		identifier = str(identifier or "").strip()
		if not identifier:
			continue
		row = frappe.db.get_value("User", identifier, ["name", "enabled"], as_dict=True)
		if not row:
			row = frappe.db.get_value("User", {"email": identifier}, ["name", "enabled"], as_dict=True)
		if row and row.enabled and row.name not in seen:
			seen.add(row.name)
			users.append(row.name)
	return users


def _claim_effect(
	run, token, node, request_payload: dict, *, initial_status: str = "STARTED"
) -> tuple[Any, bool]:
	key = _effect_key(run.name, node["id"], cint(token.occurrence))
	name = frappe.db.get_value("Automation Effect Ledger", {"effect_key": key}, "name", for_update=True)
	if name:
		ledger = frappe.get_doc("Automation Effect Ledger", name)
		if ledger.status == "COMPLETED":
			return ledger, True
		if ledger.request_hash != frappe.utils.sha256_hash(canonical_json(request_payload)):
			raise AutomationError(_("The action request changed for an existing effect key."))
		if ledger.status == "FAILED":
			# A failed effect is safe to retry because the provider did not accept
			# responsibility for delivery. Re-arm the durable ledger before the
			# worker is enqueued; UNKNOWN_COMMIT deliberately remains blocked.
			ledger.status = initial_status
			ledger.result_json = None
			ledger.completed_at = None
			ledger.save(ignore_permissions=True)
		return ledger, False
	ledger = frappe.get_doc(
		{
			"doctype": "Automation Effect Ledger",
			"effect_key": key,
			"request_hash": frappe.utils.sha256_hash(canonical_json(request_payload)),
			"status": initial_status,
			"run": run.name,
			"node_id": node["id"],
		}
	).insert(ignore_permissions=True)
	return ledger, False


def _execute_action(run, token, node, record, value_record, outputs: dict[str, Any]) -> dict:
	config = node.get("config") or {}
	request_payload = {"type": node["type"], "type_version": cint(node.get("type_version") or 1), "config": config, "record_key": run.record_key}
	ledger, completed = _claim_effect(run, token, node, request_payload)
	if completed:
		return json.loads(ledger.result_json or "{}")
	node_type = node["type"]
	if node_type == "action.update_record":
		record = frappe.get_doc(record.doctype, record.name, for_update=True)
		values = _update_assignments(config, value_record=value_record, live_record=record, outputs=outputs)
		check_execution_permission(record, "write")
		for fieldname, value in values.items():
			assert_field_access(
				record.doctype,
				fieldname,
				permission_type="write",
				user=current_execution_user(),
				capability=("assignment_scalar", "assignment_collection"),
			)
			_set_field(record, fieldname, _coerce_assignment_value(record.doctype, fieldname, value))
		record.save(ignore_permissions=True)
		result = {"doctype": record.doctype, "name": record.name, "updated_fields": sorted(values)}
	elif node_type == "action.numeric_adjust":
		# Serialize adjustments from different workflow runs so none overwrite a
		# value read concurrently by another worker.
		record = frappe.get_doc(record.doctype, record.name, for_update=True)
		check_execution_permission(record, "write")
		fieldname = str(config.get("field") or "")
		if not fieldname:
			raise AutomationError(_("Numeric adjust requires a field."))
		assert_field_access(record.doctype, fieldname, permission_type="write", user=current_execution_user(), capability="assignment_scalar")
		amount = frappe.utils.flt(config.get("amount") or 0)
		operation = str(config.get("operation") or "add")
		current = frappe.utils.flt(record.get(fieldname))
		new_value = _calculate_numeric_adjustment(current, operation, amount)
		record.set(fieldname, new_value)
		record.save(ignore_permissions=True)
		result = {"doctype": record.doctype, "name": record.name, "field": fieldname, "previous": current, "new_value": new_value}
	elif node_type == "action.delete_record":
		check_execution_permission(record, "delete")
		frappe.delete_doc(record.doctype, record.name, ignore_permissions=True)
		result = {"doctype": record.doctype, "name": record.name, "deleted": True}
	elif node_type == "action.create_record":
		target_doctype = config.get("target_doctype")
		if not is_eligible_doctype(target_doctype, permission_type="create", user=current_execution_user()):
			raise AutomationError(_("Execution user cannot create the configured DocType."))
		values = _assignments(config, record=value_record, outputs=outputs)
		for fieldname, value in list(values.items()):
			assert_field_access(
				target_doctype,
				fieldname,
				permission_type="create",
				user=current_execution_user(),
				capability=("assignment_scalar", "assignment_collection"),
			)
			values[fieldname] = _coerce_assignment_value(target_doctype, fieldname, value)
		# A record a workflow creates belongs to the record that triggered it.
		# action.create_todo gets that link for free from add_assignment; this
		# node had no equivalent, so a ToDo it created was orphaned - not on the
		# source record's timeline and invisible from its assignments. Fill the
		# standard Dynamic Link pair when the target has one and the author did
		# not set it themselves.
		target_meta = frappe.get_meta(target_doctype)
		if target_meta.get_field("reference_type") and target_meta.get_field("reference_name"):
			values.setdefault("reference_type", record.doctype)
			values.setdefault("reference_name", record.name)
		channels = {key: values.pop(key) for key in list(values) if target_doctype == "Contact" and key in CONTACT_CHANNEL_FIELDS}
		target = frappe.get_doc({"doctype": target_doctype, **values})
		for key, value in channels.items():
			_set_field(target, key, value)
		target.insert(ignore_permissions=True)
		result = {"doctype": target.doctype, "name": target.name}
	elif node_type == "action.manage_association":
		check_execution_permission(record, "write")
		target_doctype = str(config.get("target_doctype") or "")
		target_name = str(config.get("target_name") or "")
		link_field = str(config.get("link_field") or "")
		operation = config.get("operation") or "link"
		assert_field_access(record.doctype, link_field, permission_type="write", user=current_execution_user(), capability="assignment_scalar")
		field = frappe.get_meta(record.doctype).get_field(link_field)
		if not field or field.fieldtype != "Link" or field.options != target_doctype:
			raise AutomationError(_("Association field must link to the configured target DocType."))
		if operation == "link":
			target = frappe.get_doc(target_doctype, target_name)
			check_execution_permission(target, "read")
			record.set(link_field, target_name)
			record.save(ignore_permissions=True)
		else:
			if record.get(link_field) == target_name:
				record.set(link_field, None)
				record.save(ignore_permissions=True)
		result = {"doctype": record.doctype, "name": record.name, "operation": operation, "target_name": target_name}
	elif node_type == "action.round_robin":
		check_execution_permission(record, "read")
		users, assignment = _round_robin_users(config)
		group = assignment["group"]
		if cint(node.get("type_version") or 1) >= 2:
			assigned_user = _next_round_robin_member(run, node, users)
		else:
			idx = int(hashlib.sha1(record.name.encode()).hexdigest(), 16) % len(users)
			assigned_user = users[idx]
		
		add_assignment(
			{
				"assign_to": json.dumps([assigned_user]),
				"doctype": record.doctype,
				"name": record.name,
				"description": _("Round robin assignment from workflow"),
				"assigned_by": current_execution_user(),
			},
			ignore_permissions=True,
		)
		result = {"doctype": record.doctype, "name": record.name, "assigned_to": assigned_user, "group": group or None, "assignment_type": assignment["assignment_type"], "assignment_version": cint(node.get("type_version") or 1)}
	elif node_type == "action.create_todo":
		check_execution_permission(record, "read")
		allocated_to = str(config.get("allocated_to") or "").strip()
		if not allocated_to:
			raise AutomationError(_("Create ToDo needs a user to assign it to."))
		open_filters = {
			"reference_type": record.doctype,
			"reference_name": record.name,
			"allocated_to": allocated_to,
			"status": "Open",
		}
		if frappe.db.exists("ToDo", open_filters):
			# Frappe skips a user who already has an open ToDo for the record. Say so
			# instead of reporting success for a ToDo this step did not create.
			raise AutomationError(
				_("{0} already has an open ToDo for {1} {2}.").format(allocated_to, record.doctype, record.name)
			)
		add_assignment(
			{
				"assign_to": json.dumps([allocated_to]),
				"doctype": record.doctype,
				"name": record.name,
				"description": _render_record_text(config.get("description"), record)
				or _("Automation task for {0}").format(record.name),
				"priority": config.get("priority") or "Medium",
				"date": config.get("date"),
				"assigned_by": current_execution_user(),
			},
			ignore_permissions=True,
		)
		# Look the new ToDo up directly: assign_to.get returns at most 5, unordered.
		todo_name = frappe.db.get_value("ToDo", open_filters, "name", order_by="creation desc")
		if not todo_name:
			raise AutomationError(_("The ToDo could not be created."))
		result = {"doctype": "ToDo", "name": todo_name, "allocated_to": allocated_to}
	elif node_type == "action.add_comment":
		from frappe.utils import escape_html

		check_execution_permission(record, "write")
		comment = record.add_comment(
			"Comment",
			text=escape_html(_render_record_text(config.get("content"), record)),
			comment_email=current_execution_user(),
		)
		result = {"comment": comment.name if comment else None}
	elif node_type == "action.create_note":
		from frappe.utils import escape_html

		check_execution_permission(record, "read")
		note_user = current_execution_user()
		if not frappe.has_permission("Note", ptype="create", user=note_user):
			frappe.log_error(
				title="Workflow create_note refused",
				message=f"{note_user} may not create a Note ({record.doctype} {record.name}).",
			)
			result = {"note": None, "skipped": "no_create_permission"}
		else:
			link = f'<p><a href="/app/{frappe.scrub(record.doctype).replace("_", "-")}/{escape_html(record.name)}">{escape_html(record.doctype)} {escape_html(record.name)}</a></p>'
			note = frappe.get_doc(
				{
					"doctype": "Note",
					"title": escape_html(_render_record_text(config.get("title"), record))[:140],
					"content": f"{escape_html(_render_record_text(config.get('content'), record))}{link}",
				}
			).insert(ignore_permissions=True)
			result = {"note": note.name}
	elif node_type == "action.copy_record":
		check_execution_permission(record, "read")
		if not frappe.has_permission(record.doctype, ptype="create", user=current_execution_user()):
			raise frappe.PermissionError
		copied = frappe.copy_doc(record)
		copied.flags.ignore_links = False
		copied.insert(ignore_permissions=True)
		result = {"doctype": copied.doctype, "name": copied.name}
	elif node_type == "action.merge_contact":
		if record.doctype != "Contact":
			raise AutomationError(_("Merge contact can only run in a Contact workflow."))
		check_execution_permission(record, "write")
		fields = [str(field) for field in config.get("match_fields") or []]
		predicates = [{field: value_record.get(field)} for field in fields if value_record.get(field) not in (None, "")]
		if not predicates or (config.get("match_mode", "all") == "all" and len(predicates) != len(fields)):
			raise AutomationError(_("The enrolled Contact has no complete merge identity."))
		filters = {"name": ("!=", record.name)}
		or_filters = None
		if config.get("match_mode", "all") == "all":
			for predicate in predicates:
				filters.update(predicate)
		else:
			or_filters = predicates
		matches = frappe.get_list(
			"Contact",
			filters=filters,
			or_filters=or_filters,
			pluck="name",
			order_by="creation asc",
			limit=MERGE_CONTACT_LIMIT + 1,
			user=current_execution_user(),
		)
		if not matches:
			raise AutomationError(_("No canonical Contact matches the configured identity fields."))
		if len(matches) > MERGE_CONTACT_LIMIT:
			raise AutomationError(_("More than {0} Contacts match. Narrow the identity fields before merging.").format(MERGE_CONTACT_LIMIT))
		for match in matches:
			check_execution_permission(frappe.get_doc("Contact", match), "write")
		# WF-24: every duplicate is merged into one Contact. Which one survives follows the step setting
		# (default: the oldest). What only a removed Contact holds (phones, e-mails, links, empty fields)
		# is copied onto the survivor first, and the survivor gets a note on its timeline.
		merge = _merge_contacts(record.name, matches, str(config.get("keep") or "oldest"), run.workflow)
		survivor = merge["target"]
		result = {
			"canonical_contact": survivor,
			"merged_contact": merge["merged"][0],
			"merged_contacts": merge["merged"],
			"kept": "enrolled" if survivor == record.name else "match",
			"summary": merge["summary"],
			"copied": merge["copied"],
			"matched_fields": [next(iter(item)) for item in predicates],
			# The enrolled Contact is only deleted when a duplicate is kept. The path ends either way.
			"deleted": record.name in merge["merged"],
			"terminate_path": True,
		}
	elif node_type == "action.unassign_record":
		check_execution_permission(record, "write")
		open_count = frappe.db.count("ToDo", {"reference_type": record.doctype, "reference_name": record.name, "status": "Open"})
		close_all_assignments(record.doctype, record.name, ignore_permissions=True)
		result = {"closed_assignments": open_count}
	elif node_type == "action.verify_email":
		check_execution_permission(record, "read")
		email = str(resolve_value(config.get("email"), record=value_record, outputs=outputs) or "").strip()
		result = _email_verification(email, bool(cint(config.get("check_mailbox"))))
		valid = result["valid"]
		store_field = str(config.get("store_in_field") or "").strip()
		if store_field:
			target = frappe.get_doc(record.doctype, record.name, for_update=True)
			check_execution_permission(target, "write")
			assert_field_access(
				target.doctype, store_field, permission_type="write", user=current_execution_user(), capability="assignment_scalar"
			)
			if result["status"] != "unknown":
				target.set(store_field, "Valid" if valid else "Invalid")
				target.save(ignore_permissions=True)
				result["stored_in"] = store_field
	elif node_type == "action.mark_communications_read":
		check_execution_permission(record, "write")
		updated = frappe.db.count("Communication", {"reference_doctype": record.doctype, "reference_name": record.name, "sent_or_received": "Received", "seen": 0})
		frappe.db.set_value("Communication", {"reference_doctype": record.doctype, "reference_name": record.name, "sent_or_received": "Received", "seen": 0}, {"seen": 1, "unread_notification_sent": 1}, update_modified=False)
		result = {"updated": updated}
	elif node_type == "action.remove_from_workflow":
		check_execution_permission(record, "read")
		target = str(config.get("target_workflow") or "current")
		target_workflow = run.workflow if target == "current" else target
		if not frappe.db.exists("Automation Workflow", {"name": target_workflow, "primary_doctype": record.doctype}):
			raise AutomationError(_("Target workflow does not exist for this record type."))
		other_runs = frappe.get_all(
			"Automation Run",
			filters={"workflow": target_workflow, "record_doctype": record.doctype, "record_name": record.name, "status": ["not in", list(RUN_TERMINAL_STATUSES)], "name": ("!=", run.name)},
			pluck="name",
			limit=0,
		)
		cancelled_at = now_datetime()
		for other_run in other_runs:
			_cancel_open_run_artifacts(
				other_run,
				completed_at=cancelled_at,
				error_code="REMOVED_BY_WORKFLOW",
				error_message="Record was removed from this workflow by another workflow action.",
			)
			frappe.db.set_value(
				"Automation Run",
				other_run,
				{"status": "CANCELLED", "completed_at": cancelled_at, "error_code": "REMOVED_BY_WORKFLOW"},
				update_modified=False,
			)
		result = {"cancelled_runs": len(other_runs), "target_workflow": target_workflow, "terminate_path": target_workflow == run.workflow}
	elif node_type == "action.complete_goal":
		check_execution_permission(record, "read")
		result = {"goal": str(config.get("goal") or "Goal reached")[:140], "terminate_path": True}
	elif node_type == "action.go_to":
		check_execution_permission(record, "read")
		result = {"target_node_id": str(config.get("target_node_id") or "")}
	elif node_type == "action.notify_user":
		check_execution_permission(record, "read")
		audience = str(config.get("audience") or "specific")
		if audience == "assigned":
			recipients = frappe.get_all("ToDo", filters={"reference_type": record.doctype, "reference_name": record.name, "status": "Open"}, pluck="allocated_to", limit=500)
		elif audience == "all":
			recipients = frappe.get_all("User", filters={"enabled": 1, "user_type": "System User"}, pluck="name", limit=NOTIFY_AUDIENCE_LIMIT + 1)
			if len(recipients) > NOTIFY_AUDIENCE_LIMIT:
				# Keep the cap, but do not cut the audience silently.
				frappe.logger("automation_runtime", allow_site=True).warning(
					"Notify audience 'all' truncated to %s users in run %s", NOTIFY_AUDIENCE_LIMIT, run.name
				)
				recipients = recipients[:NOTIFY_AUDIENCE_LIMIT]
		else:
			recipients = [config.get("for_user")]
		recipients = _enabled_user_names(recipients)
		if not recipients:
			raise AutomationError(_("The notification audience contains no enabled users."))
		sent = []
		channels = set(str(config.get("channels") or "in_app").replace(" ", "").split(","))
		subject = _render_record_text(config.get("subject"), record) or _("Workflow notification")
		message = _render_record_text(config.get("message"), record)
		record_url = frappe.utils.get_url_to_form(record.doctype, record.name)
		for recipient in recipients:
			delivered = False
			if "in_app" in channels:
				delivered = enqueue_notification_for_user(recipient, {
					"type": "Alert",
					**_notification_log_text(subject, message),
					"document_type": record.doctype,
					"document_name": record.name,
					"from_user": current_execution_user(),
				})
			user_email, user_mobile = frappe.db.get_value("User", recipient, ["email", "mobile_no"]) or (None, None)
			if "email" in channels and user_email:
				delivered = _notify_through_outbox(
					ledger, run, record, recipient, "EMAIL",
					lambda: frappe.sendmail(
						recipients=[user_email],
						subject=subject,
						message=_notification_email_html(message, record, record_url),
						reference_doctype=record.doctype,
						reference_name=record.name,
					),
				) or delivered
			if "sms" in channels and user_mobile:
				from frappe.core.doctype.sms_settings.sms_settings import send_sms

				delivered = _notify_through_outbox(
					ledger, run, record, recipient, "SMS",
					lambda: send_sms([user_mobile], f"{subject}: {message} {record_url}"[:480], success_msg=False),
				) or delivered
			if delivered:
				sent.append(recipient)
		if not sent:
			raise AutomationError(_("Notification recipients are disabled, missing, or have no email address."))
		result = {"for_user": sent[0] if len(sent) == 1 else None, "recipients": sent, "recipient_count": len(sent)}
	else:
		raise AutomationError(_("Unsupported action node."))
	ledger.status = "COMPLETED"
	ledger.result_json = json.dumps(result, default=str)
	ledger.completed_at = now_datetime()
	ledger.save(ignore_permissions=True)
	return result


def _notify_through_outbox(ledger, run, record, user: str, channel: str, transmit) -> bool:
	"""Send one staff notification through the hub outbox. False when the user opted out
	of this channel, so the step can try the next channel or recipient."""
	from finbyzai.hub.channels import outbox

	key = hashlib.sha256(f"notify:{ledger.effect_key}:{channel}:{user}".encode()).hexdigest()
	try:
		outbox.deliver(
			key,
			transmit,
			channel=channel,
			contacts=[("User", user)],
			reference=(record.doctype, record.name),
			source=("Automation Run", run.name),
		)
	except outbox.OutboxRefused:
		return False
	return True


def _send_key(ledger) -> str | None:
	try:
		return json.loads(ledger.result_json or "{}").get("_send_key")
	except (ValueError, TypeError, AttributeError):
		return None


def _external_result(ledger, output: dict) -> str:
	key = _send_key(ledger)
	return json.dumps({**output, "_send_key": key} if key else output, default=str)


def _claim_send_key(ledger_name: str, node_type: str, payload: dict) -> str:
	"""Commit the resolved delivery claim before queuing mail or contacting a provider."""
	from .external import AutomationUnknownCommitError

	ledger = frappe.get_doc("Automation Effect Ledger", ledger_name, for_update=True)
	if ledger.status != "PROCESSING" or _send_key(ledger):
		raise AutomationUnknownCommitError(_("This send already has a claim; verify delivery before retrying."))
	# effect_key includes the run, node ID and occurrence. Deliberate new
	# occurrences can send again while a retry always uses the same step identity.
	key = frappe.utils.sha256_hash(canonical_json([ledger.effect_key, node_type, payload]))
	ledger.result_json = json.dumps({"_send_key": key})
	ledger.save(ignore_permissions=True)
	if frappe.in_test:
		frappe.db.savepoint(EXTERNAL_FINALIZE_SAVEPOINT)
	else:
		frappe.db.commit()
	return key


def _schedule_external_action(run, token, node) -> dict:
	request_payload = {"type": node["type"], "config": node.get("config") or {}, "record_key": run.record_key}
	ledger, completed = _claim_effect(run, token, node, request_payload, initial_status="PENDING")
	if completed:
		output = json.loads(ledger.result_json or "{}")
		output.pop("_send_key", None)
		return {"status": "COMPLETE", "output": output}
	if ledger.status == "UNKNOWN_COMMIT":
		raise AutomationError(_("External effect has an unknown delivery state and requires operator reconciliation."))
	frappe.enqueue(
		"finbyzai.workflow_builder.engine.execute_external_effect",
		ledger_name=ledger.name,
		token_name=token.name,
		queue="default",
		enqueue_after_commit=True,
		job_id=f"automation-external-{ledger.name}",
		deduplicate=True,
	)
	return {"status": "WAIT_EXTERNAL", "output": {"effect": ledger.name}}


def _claim_external_effect_delivery(ledger_name: str, token_name: str):
	"""Atomically give one worker ownership of a queued provider call."""
	# Lock the workflow before its run, matching the state-change path. Disabling
	# then wins the race cleanly: a worker blocked behind cancellation observes
	# the terminal run and cannot send.
	token_run = frappe.db.get_value("Automation Run Token", token_name, "run")
	if not token_run:
		return None
	workflow_name = frappe.db.get_value("Automation Run", token_run, "workflow")
	if not workflow_name:
		return None
	workflow = frappe.get_doc("Automation Workflow", workflow_name, for_update=True)
	run = frappe.get_doc("Automation Run", token_run, for_update=True)
	token = frappe.get_doc("Automation Run Token", token_name, for_update=True)
	ledger = frappe.get_doc("Automation Effect Ledger", ledger_name, for_update=True)
	if (
		token.run != run.name
		or token.status != "WAITING"
		or run.status in RUN_TERMINAL_STATUSES
		or ledger.run != run.name
		or ledger.node_id != token.node_id
		or ledger.status not in {"PENDING", "STARTED"}
		or workflow.name != run.workflow
	):
		return None
	if workflow.status != "ACTIVE" or not workflow_runtime_allowed(run.workflow):
		token.status = "HELD"
		token.save(ignore_permissions=True)
		return None
	ledger.status = "PROCESSING"
	ledger.save(ignore_permissions=True)
	# Provider I/O happens after this transaction boundary. Competing workers can
	# now observe PROCESSING and must return without contacting the provider.
	# Frappe integration tests own their wrapping transaction and must remain
	# rollback-isolated; production workers require the explicit durability point.
	if not frappe.in_test:
		frappe.db.commit()
	return ledger


def _business_hours_state(config: dict, server_now: datetime | None = None) -> dict:
	tz_name = str(config.get("timezone") or "").strip()
	try:
		tz = ZoneInfo(tz_name)
	except (ZoneInfoNotFoundError, ValueError) as exc:
		# ZoneInfo("") raises ValueError, not ZoneInfoNotFoundError.
		raise AutomationError(_("Business-hours timezone is invalid.")) from exc
	system_tz = ZoneInfo(get_system_timezone())
	server_now = server_now or now_datetime()
	local_now = server_now.replace(tzinfo=system_tz).astimezone(tz)
	calendar = str(config.get("calendar") or "").strip()
	if calendar and not frappe.db.exists("Holiday List", calendar):
		raise AutomationError(_("Business-hours Holiday List does not exist."))
	from erpnext.setup.doctype.holiday_list.holiday_list import is_holiday

	weekdays = {cint(day) for day in config.get("weekdays", [0, 1, 2, 3, 4])}
	try:
		start_hour, start_minute = (int(part) for part in str(config.get("start_time") or "09:00").split(":"))
		end_hour, end_minute = (int(part) for part in str(config.get("end_time") or "17:00").split(":"))
	except (TypeError, ValueError) as exc:
		raise AutomationError(_("Business-hours start or end time is invalid.")) from exc
	start_minutes = start_hour * 60 + start_minute
	end_minutes = end_hour * 60 + end_minute
	# An end before the start is an overnight window (e.g. 22:00-06:00, rule 4.5).
	if not weekdays or start_minutes == end_minutes or min(start_minutes, end_minutes) < 0 or max(start_minutes, end_minutes) >= 24 * 60:
		raise AutomationError(_("Business-hours configuration is invalid."))

	def is_workday(candidate) -> bool:
		return candidate.weekday() in weekdays and not bool(calendar and is_holiday(calendar, candidate))

	local_minutes = local_now.hour * 60 + local_now.minute
	today = local_now.date()
	if start_minutes < end_minutes:
		released = is_workday(today) and start_minutes <= local_minutes < end_minutes
	else:
		# Overnight: hours after midnight belong to the evening the window opened.
		released = (local_minutes >= start_minutes and is_workday(today)) or (
			local_minutes < end_minutes and is_workday(today - timedelta(days=1))
		)
	if released:
		return {"released": True, "due_at": str(server_now), "timezone": tz_name}
	if local_minutes < start_minutes:
		next_local = local_now.replace(hour=start_hour, minute=start_minute, second=0, microsecond=0)
	else:
		next_local = (local_now + timedelta(days=1)).replace(hour=start_hour, minute=start_minute, second=0, microsecond=0)
	for _day in range(366):
		if is_workday(next_local.date()):
			break
		next_local += timedelta(days=1)
	else:
		raise AutomationError(_("Business-hours calendar has no working day in the next year."))
	due_at = next_local.astimezone(system_tz).replace(tzinfo=None)
	return {"released": False, "due_at": str(due_at), "timezone": tz_name}


def _hold_for_execution_window(run, token, node: dict, graph: dict, settings: dict) -> bool:
	"""Durably postpone action nodes outside the workflow-wide execution window."""
	window = settings.get("execution_window")
	if not node.get("type", "").startswith("action.") or not isinstance(window, dict) or not window.get("enabled"):
		return False
	current = json.loads(token.output_json or "{}")
	if current.get("execution_window") and current.get("released"):
		return False
	state = _business_hours_state(window)
	if state["released"]:
		return False
	frappe.get_doc(
		{
			"doctype": "Automation Timer",
			"run": run.name,
			"token": token.name,
			"node_id": node["id"],
			"timer_type": "DELAY",
			"due_at": state["due_at"],
			"status": "ACTIVE",
		}
	).insert(ignore_permissions=True)
	_finish_or_continue(
		run,
		token,
		graph,
		{"status": "WAIT_TIMER", "output": {**state, "execution_window": True}},
	)
	return True


def _execute_node(run, token, node, record, value_record, outputs: dict[str, Any]) -> dict:
	node_type = node["type"]
	config = node.get("config") or {}
	if node_type.startswith("trigger."):
		return {"status": "COMPLETE", "output": parse_object(run.get("event_context_json") or "{}", "trigger event")}
	if node_type == "end.complete":
		return {"status": "COMPLETE", "output": {}}
	if node_type == "condition.if_else":
		if cint(node.get("type_version") or 1) >= 2:
			matched_handle = "none"
			branch_name = "None"
			for branch in config.get("branches") or []:
				if not isinstance(branch, dict) or not evaluate_expression(branch.get("condition"), value_record, outputs):
					continue
				matched_handle = str(branch.get("handle") or "")
				branch_name = str(branch.get("name") or matched_handle)
				break
			matched = matched_handle != "none"
			return {
				"status": "COMPLETE",
				"output": {"matched": matched, "selected_handle": matched_handle, "branch_name": branch_name},
				"handle": matched_handle,
			}
		matched = evaluate_expression(config.get("condition"), value_record, outputs)
		handle = "true" if matched else "false"
		return {
			"status": "COMPLETE",
			"output": {"matched": matched, "selected_handle": handle, "branch_name": "Yes" if matched else "No"},
			"handle": handle,
		}
	if node_type == "condition.random_split":
		branches = [branch for branch in config.get("branches") or [] if isinstance(branch, dict)]
		seed = f"{run.name}\0{node['id']}\0{getattr(token, 'occurrence', 0)}".encode()
		bucket = int.from_bytes(hashlib.sha256(seed).digest()[:8], "big") / 2**64 * 100
		cumulative = 0.0
		selected = branches[-1] if branches else {}
		for branch in branches:
			cumulative += float(branch.get("percentage") or 0)
			if bucket < cumulative:
				selected = branch
				break
		handle = str(selected.get("handle") or "")
		return {
			"status": "COMPLETE",
			"output": {"selected_handle": handle, "branch_name": str(selected.get("name") or handle), "bucket": round(bucket, 6)},
			"handle": handle,
		}
	if node_type == "condition.switch":
		field = str(config.get("field") or "")
		raw_value = value_record.get(field)
		value = "" if raw_value is None else str(raw_value)
		matched_handle = "default"
		for case in config.get("cases") or []:
			if str(case.get("value") or "") == value:
				matched_handle = str(case.get("handle") or case.get("value") or "")
				break
		return {"status": "COMPLETE", "output": {"value": value, "matched_handle": matched_handle}, "handle": matched_handle}
	if node_type == "condition.deduplicate":
		exists, matched_fields = _find_duplicate(node, record, value_record)
		is_duplicate = bool(exists)
		return {
			"status": "COMPLETE",
			"output": {"duplicate_name": exists if is_duplicate else None, "is_duplicate": is_duplicate, "matched_fields": matched_fields},
			"handle": "duplicate" if is_duplicate else "unique",
		}
	if node_type == "delay.fixed":
		current = json.loads(token.output_json or "{}")
		if current.get("released"):
			return {"status": "COMPLETE", "output": current}
		due_at = _fixed_delay_due_at(config)
		frappe.get_doc(
			{
				"doctype": "Automation Timer",
				"run": run.name,
				"token": token.name,
				"node_id": node["id"],
				"timer_type": "DELAY",
				"due_at": due_at,
				"status": "ACTIVE",
			}
		).insert(ignore_permissions=True)
		return {"status": "WAIT_TIMER", "output": {"due_at": str(due_at)}}
	if node_type == "delay.drip":
		current = json.loads(token.output_json or "{}")
		if current.get("released"):
			return {"status": "COMPLETE", "output": current}
		state = _reserve_drip_slot(run, node, config)
		if state["released"]:
			return {"status": "COMPLETE", "output": state}
		frappe.get_doc({"doctype": "Automation Timer", "run": run.name, "token": token.name, "node_id": node["id"], "timer_type": "DELAY", "due_at": state["due_at"], "status": "ACTIVE"}).insert(ignore_permissions=True)
		return {"status": "WAIT_TIMER", "output": state}
	if node_type == "delay.until_date":
		current = json.loads(token.output_json or "{}")
		if current.get("released"):
			return {"status": "COMPLETE", "output": current}
		mode = str(config.get("mode") or ("literal" if config.get("datetime") else "field"))
		if mode == "literal":
			due_value = config.get("datetime")
			source = {"mode": "literal"}
		else:
			fieldname = str(config.get("field") or "")
			assert_field_access(record.doctype, fieldname, permission_type="read", user=current_execution_user(), capability="scalar_read")
			due_value = value_record.get(fieldname)
			source = {"mode": "field", "field": fieldname}
			if due_value in (None, ""):
				raise AutomationError(_("Wait-until field {0} has no date value.").format(fieldname))
		due_at = frappe.utils.get_datetime(due_value)
		if due_at <= now_datetime():
			return {"status": "COMPLETE", "output": {"due_at": str(due_at), "released": True, **source}}
		frappe.get_doc({"doctype": "Automation Timer", "run": run.name, "token": token.name, "node_id": node["id"], "timer_type": "DELAY", "due_at": due_at, "status": "ACTIVE"}).insert(ignore_permissions=True)
		return {"status": "WAIT_TIMER", "output": {"due_at": str(due_at), **source}}
	if node_type == "delay.until_event":
		current = json.loads(token.output_json or "{}")
		if current.get("released"):
			matched_handle = current.get("matched_handle", "timeout")
			handle = matched_handle if cint(node.get("type_version") or 1) < 2 or cint(config.get("branch_on_timeout")) else "default"
			return {"status": "COMPLETE", "output": current, "handle": handle}
		data_source = event_wait_data_source(config)
		if data_source == "action_output":
			event_source = config.get("event_source")
			event_source_id = resolve_value(event_source, record=value_record, outputs=outputs)
			event_source_doctype = resolve_value(
				config.get("event_source_doctype"), record=value_record, outputs=outputs
			) or ("Email Queue" if (event_source or {}).get("path") == "email_queue" else None)
			if not event_source_id or not event_source_doctype:
				raise AutomationError(_("The selected earlier action did not produce a usable event source."))
			if not frappe.db.exists(str(event_source_doctype), str(event_source_id)):
				raise AutomationError(_("The record produced by the selected earlier action no longer exists."))
			event_source_type = "ACTION_EMAIL" if event_source_doctype == "Email Queue" else "ACTION_RECORD"
		else:
			event_source_id = run.record_name
			event_source_doctype = run.record_doctype
			event_source_type = "ENROLLED_RECORD"
		timeout_mode = event_wait_timeout_mode(config)
		wait_indefinitely = timeout_mode == "indefinite"
		due_at = None if wait_indefinitely else add_to_date(
			now_datetime(), seconds=cint(config.get("timeout_seconds") or 86400)
		)
		frappe.get_doc(
			{
				"doctype": "Automation Timer",
				"run": run.name,
				"token": token.name,
				"node_id": node["id"],
				"timer_type": "EVENT_WAIT" if wait_indefinitely else "TIMEOUT",
				"event_topic": str(config.get("event_topic") or "").strip(),
				"record_doctype": run.record_doctype,
				"record_name": run.record_name,
				"source_type": event_source_type,
				"source_doctype": event_source_doctype,
				"source_name": event_source_id,
				"due_at": due_at,
				"status": "ACTIVE",
			}
		).insert(ignore_permissions=True)
		return {
			"status": "WAIT_TIMER",
			"output": {
				"due_at": str(due_at) if due_at else None,
				"event_source_id": event_source_id,
				"event_source_doctype": event_source_doctype,
				"event_source_type": event_source_type,
				"wait_indefinitely": wait_indefinitely,
			},
		}
	if node_type == "delay.business_hours":
		current = json.loads(token.output_json or "{}")
		if current.get("released"):
			return {"status": "COMPLETE", "output": current}
		state = _business_hours_state(config)
		if state["released"]:
			return {"status": "COMPLETE", "output": state}
		frappe.get_doc({"doctype": "Automation Timer", "run": run.name, "token": token.name, "node_id": node["id"], "timer_type": "DELAY", "due_at": state["due_at"], "status": "ACTIVE"}).insert(ignore_permissions=True)
		return {"status": "WAIT_TIMER", "output": state}
	if node_type == "transform.value":
		values = [resolve_value(value, record=value_record, outputs=outputs) for value in (config.get("values") or [])]
		value = _transform_output(config, values, seed=f"{run.name}\0{node['id']}\0{getattr(token, 'occurrence', 0)}")
		return {"status": "COMPLETE", "output": {"value": value}}
	if node_type == "transform.associated_record":
		reference_field = str(config.get("reference_field") or "")
		fetch_field = str(config.get("fetch_field") or "")
		ref_value = value_record.get(reference_field)
		if not ref_value:
			# Same output shape as a filled link, so later steps can always read linked_name.
			return {"status": "COMPLETE", "output": {"value": None, "linked_name": None}}
		meta = frappe.get_meta(record.doctype)
		df = meta.get_field(reference_field)
		if not df or df.fieldtype not in {"Link", "Dynamic Link"}:
			raise AutomationError(_("Reference field must be a Link field."))
		target_doctype = df.options
		if df.fieldtype == "Dynamic Link":
			target_doctype = value_record.get(df.options)
		assert_field_access(target_doctype, fetch_field, permission_type="read", user=current_execution_user(), capability="scalar_read")
		linked_record = frappe.get_doc(target_doctype, ref_value)
		check_execution_permission(linked_record, "read")
		fetched_value = linked_record.get(fetch_field)
		return {"status": "COMPLETE", "output": {"value": fetched_value, "linked_name": ref_value}}
	if node_type == "transform.child_records":
		child_table_field = str(config.get("child_table_field") or "")
		fetch_field = str(config.get("fetch_field") or "")
		field = frappe.get_meta(record.doctype).get_field(child_table_field)
		if not field or field.fieldtype not in {"Table", "Table MultiSelect"} or not field.options:
			raise AutomationError(_("Child-record source must be a child table field."))
		assert_field_access(
			field.options,
			fetch_field,
			permission_type="read",
			user=current_execution_user(),
			parenttype=record.doctype,
			capability="scalar_read",
		)
		children = value_record.get(child_table_field) or []
		if field.fieldtype == "Table MultiSelect" and children and isinstance(children[0], str):
			definition = _table_multiselect_definition(record.doctype, child_table_field)
			link_field = definition[1].fieldname if definition else None
			if fetch_field == link_field:
				values = list(children)
			else:
				snapshot_rows = (value_record.get("__automation_child_records__") or {}).get(child_table_field, [])
				values = [child.get(fetch_field) for child in snapshot_rows]
		else:
			values = [child.get(fetch_field) for child in children]
		return {"status": "COMPLETE", "output": {"values": values, "count": len(values)}}
	if node_type == "action.call_subflow":
		subflow_id = config.get("subflow_id")
		if not subflow_id:
			raise AutomationError(_("Subflow workflow ID is required."))
		wait_for_completion = bool(cint(config.get("wait_for_completion", 1)))
		# Propagate recursion depth so the MAX_RECURSION_DEPTH guard in enroll() fires
		# correctly for subflow chains (subflow-of-subflow-of-...). Without this the
		# guard always sees depth=0 and allows unbounded recursion.
		next_recursion_depth = cint(run.recursion_depth) + 1
		if wait_for_completion:
			request_payload = {"type": node["type"], "subflow_id": subflow_id}
			ledger, completed = _claim_effect(run, token, node, request_payload)
			if completed:
				result = json.loads(ledger.result_json or "{}")
				return {"status": "COMPLETE", "output": {"run_id": result.get("run_id") or result.get("subflow_run"), "status": result.get("status", "COMPLETED")}}
			subflow_run = enroll(
				subflow_id,
				record.doctype,
				record.name,
				source="SUBFLOW",
				occurrence_key=ledger.name,
				causation_id=ledger.name,
				recursion_depth=next_recursion_depth,
			)
			if not subflow_run:
				raise AutomationError(_("Subflow failed to enroll. Ensure it is active and matches the DocType."))
			return {"status": "WAIT_EXTERNAL", "output": {"effect": ledger.name, "run_id": subflow_run, "status": "WAITING"}}
		else:
			subflow_run = enroll(
				subflow_id,
				record.doctype,
				record.name,
				source="SUBFLOW",
				occurrence_key=f"{run.name}-{node['id']}",
				recursion_depth=next_recursion_depth,
			)
			return {"status": "COMPLETE", "output": {"run_id": subflow_run, "status": "QUEUED" if subflow_run else "NOT_ENROLLED"}}
	if node_type == "action.human_approval":
		from .approvals import create_approval

		return create_approval(run, token, node, record=value_record, outputs=outputs)
	if node_type in EXTERNAL_ACTION_NODE_TYPES:
		return _schedule_external_action(run, token, node)
	if node_type in ACTION_NODE_TYPES:
		return {"status": "COMPLETE", "output": _execute_action(run, token, node, record, value_record, outputs)}

	from .registry import get_node_definition
	definition = get_node_definition(node_type)
	if definition and definition.get("executor"):
		executor = frappe.get_attr(definition["executor"])
		result = executor(run, token, node, record, value_record, outputs)
		if isinstance(result, dict) and "status" in result and "output" in result:
			return result
		return {"status": "COMPLETE", "output": result or {}}

	raise AutomationError(_("Unsupported node type {0}.").format(node_type))


def _next_nodes(graph: dict, node_id: str, handle: str | None = None) -> list[str]:
	rows = []
	for edge in graph.get("edges") or []:
		if edge.get("source") != node_id:
			continue
		if handle and edge.get("source_handle") != handle:
			continue
		rows.append(edge["target"])
	return rows


def _node_type(graph: dict, node_id: str) -> str | None:
	return next((node.get("type") for node in graph.get("nodes") or [] if node.get("id") == node_id), None)


def _finish_or_continue(run, token, graph: dict, result: dict) -> None:
	if result["status"] in {"WAIT_TIMER", "WAIT_EXTERNAL", "WAIT_APPROVAL"}:
		token.status = "WAITING"
		token.output_json = json.dumps(result.get("output") or {}, default=str)
		token.save(ignore_permissions=True)
		run.status = "WAITING"
		run.save(ignore_permissions=True)
		event_type = {
			"WAIT_TIMER": "TIMER_CREATED",
			"WAIT_EXTERNAL": "EXTERNAL_EFFECT_QUEUED",
			"WAIT_APPROVAL": "APPROVAL_REQUESTED",
		}[result["status"]]
		_append_event(run.name, event_type, node_id=token.node_id, payload=result.get("output"))
		return
	token.status = "COMPLETED"
	token.output_json = json.dumps(result.get("output") or {}, default=str)
	token.completed_at = now_datetime()
	token.save(ignore_permissions=True)
	_append_event(run.name, "NODE_COMPLETED", node_id=token.node_id, payload=result.get("output"))
	if _node_type(graph, token.node_id) == "action.complete_goal":
		# WF-51: a goal step counts as goal reached, like goal conditions and goal events.
		_append_event(run.name, "RUN_GOAL_MET", node_id=token.node_id, payload={"reason_code": "GOAL_STEP", "goal": (result.get("output") or {}).get("goal")})
	record_deleted = bool((result.get("output") or {}).get("deleted"))
	terminate_path = bool((result.get("output") or {}).get("terminate_path"))
	go_to_target = str((result.get("output") or {}).get("target_node_id") or "").strip()
	next_nodes = [] if record_deleted or terminate_path else ([go_to_target] if go_to_target else _next_nodes(graph, token.node_id, result.get("handle")))
	if not next_nodes:
		run.status = "COMPLETED"
		run.completed_at = now_datetime()
		# The run intentionally remains an immutable audit trail after a delete
		# action removes its Dynamic Link target. Saving the terminal state must
		# therefore skip link existence validation for this one transition.
		run.flags.ignore_links = record_deleted
		run.save(ignore_permissions=True)
		increment_metric(run.workflow, run.workflow_version, "completed_runs")
		if run.started_at:
			increment_metric(run.workflow, run.workflow_version, "total_duration_seconds", max((run.completed_at - run.started_at).total_seconds(), 0))
		_append_event(run.name, "RUN_COMPLETED", node_id=token.node_id)
		if not record_deleted:
			_timeline_note(run.record_doctype, run.record_name, _("Completed workflow {0}.").format(_workflow_title(run.workflow)))
		_resolve_subflow_if_any(run)
		from finbyzai.hub.agent_runtime import on_run_completed

		on_run_completed(run)
		return
	run.status = "RUNNING"
	run.save(ignore_permissions=True)
	for node_id in next_nodes:
		existing = frappe.db.get_value(
			"Automation Run Token",
			{"run": run.name, "node_id": node_id, "occurrence": token.occurrence},
			"name",
		)
		if existing:
			continue
		next_token = frappe.get_doc(
			{
				"doctype": "Automation Run Token",
				"run": run.name,
				"node_id": node_id,
				"occurrence": token.occurrence,
				"status": "READY",
				"available_at": now_datetime(),
				"attempts": 0,
			}
		).insert(ignore_permissions=True)
		_queue_token(next_token.name)


def _is_transient_failure(exc: Exception) -> bool:
	if isinstance(exc, AutomationTransientError):
		return True
	if isinstance(exc, (frappe.QueryDeadlockError, frappe.QueryTimeoutError, ConnectionError, TimeoutError)):
		return True
	try:
		return bool(frappe.db.is_deadlocked(exc) or frappe.db.is_timedout(exc))
	except Exception:
		return False


def _failure_code(exc: Exception) -> str:
	"""Automation errors carry their own code; anything else is named by its class.

	A generic default merged unrelated bugs into one incident (same fingerprint)
	and hid the cause of failed runs.
	"""
	code = getattr(exc, "code", None)
	return str(code or type(exc).__name__)[:140]


def _handle_failure(run, token, attempt, exc: Exception) -> None:
	retryable = _is_transient_failure(exc)
	if not retryable and not isinstance(exc, AutomationError):
		# Keep the traceback of a terminal failure: the run only stores str(exc).
		frappe.log_error(
			title=_("Workflow step failed: {0}").format(type(exc).__name__)[:140],
			message=frappe.get_traceback(with_context=False),
			reference_doctype="Automation Run",
			reference_name=run.name,
		)
	attempt.status = "FAILED"
	attempt.error_code = _failure_code(exc)
	attempt.error_message = str(exc)[:2000]
	attempt.completed_at = now_datetime()
	attempt.save(ignore_permissions=True)
	attempts = cint(token.attempts)
	if retryable and attempts <= len(RETRY_DELAYS_SECONDS):
		delay = RETRY_DELAYS_SECONDS[attempts - 1]
		token.status = "WAITING"
		token.error_message = str(exc)[:2000]
		token.save(ignore_permissions=True)
		run.status = "WAITING"
		run.save(ignore_permissions=True)
		frappe.get_doc(
			{
				"doctype": "Automation Timer",
				"run": run.name,
				"token": token.name,
				"node_id": token.node_id,
				"timer_type": "RETRY",
				"due_at": add_to_date(now_datetime(), seconds=delay),
				"status": "ACTIVE",
			}
		).insert(ignore_permissions=True)
		increment_metric(run.workflow, run.workflow_version, "retries")
		_append_event(run.name, "NODE_RETRY_SCHEDULED", node_id=token.node_id, payload={"delay_seconds": delay, "error": str(exc)})
		return
	token.status = "FAILED"
	token.error_message = str(exc)[:2000]
	token.save(ignore_permissions=True)
	run.status = "FAILED"
	run.error_code = _failure_code(exc)
	run.error_message = str(exc)[:2000]
	run.completed_at = now_datetime()
	run.save(ignore_permissions=True)
	increment_metric(run.workflow, run.workflow_version, "failed_runs")
	increment_metric(run.workflow, run.workflow_version, "node_failures")
	record_incident(
		source_type="RUN", source_name=run.name, workflow=run.workflow, run=run.name,
		node_id=token.node_id, error_code=run.error_code, message=run.error_message, attempts=attempts,
	)
	_append_event(run.name, "NODE_FAILED", node_id=token.node_id, payload={"error": str(exc), "retryable": retryable})
	_resolve_subflow_if_any(run)


def _resolve_subflow_if_any(run) -> None:
	if not run.causation_id:
		return
	if run.status not in RUN_TERMINAL_STATUSES:
		return
	if not frappe.db.exists("Automation Effect Ledger", run.causation_id):
		return
	ledger = frappe.get_doc("Automation Effect Ledger", run.causation_id, for_update=True)
	if ledger.status != "STARTED":
		return
	token_name = frappe.db.get_value(
		"Automation Run Token",
		{"run": ledger.run, "node_id": ledger.node_id, "status": "WAITING"},
		"name",
		order_by="creation desc",
		for_update=True,
	)
	if not token_name:
		return
	parent_token = frappe.get_doc("Automation Run Token", token_name, for_update=True)
	parent_run = frappe.get_doc("Automation Run", parent_token.run, for_update=True)
	if parent_run.status in RUN_TERMINAL_STATUSES:
		ledger.status = "FAILED"
		ledger.result_json = json.dumps({"status": run.status, "run_id": run.name, "error": _("Parent run is already terminal.")})
		ledger.completed_at = now_datetime()
		ledger.save(ignore_permissions=True)
		return
	resolution = {"status": run.status, "run_id": run.name, "error": run.error_message}
	ledger.status = "COMPLETED" if run.status == "COMPLETED" else "FAILED"
	ledger.result_json = json.dumps(resolution, default=str)
	ledger.completed_at = now_datetime()
	ledger.save(ignore_permissions=True)
	attempt_name = frappe.db.get_value(
		"Automation Action Attempt",
		{"token": parent_token.name},
		"name",
		order_by="creation desc",
		for_update=True,
	)
	if not attempt_name:
		raise AutomationError(_("Waiting subflow parent has no action attempt."))
	parent_attempt = frappe.get_doc("Automation Action Attempt", attempt_name, for_update=True)
	if run.status == "COMPLETED":
		parent_attempt.status = "COMPLETED"
		parent_attempt.output_json = json.dumps(resolution, default=str)
		parent_attempt.completed_at = now_datetime()
		parent_attempt.save(ignore_permissions=True)
		parent_version = frappe.get_doc("Automation Workflow Version", parent_run.workflow_version)
		_finish_or_continue(parent_run, parent_token, _graph(parent_version), {"status": "COMPLETE", "output": resolution})
	else:
		message = _("Subflow {0} finished with status {1}: {2}").format(run.name, run.status, run.error_message or _("No error details"))
		_handle_failure(parent_run, parent_token, parent_attempt, AutomationError(message))


def _terminate_for_policy(run, token, *, status: str, event_type: str, reason_code: str) -> None:
	now = now_datetime()
	token.status = "COMPLETED" if status == "COMPLETED" else "CANCELLED"
	token.completed_at = now
	token.lease_owner = None
	token.lease_until = None
	token.save(ignore_permissions=True)
	_cancel_open_run_artifacts(
		run.name,
		completed_at=now,
		error_code="WF_POLICY_TERMINATED",
		error_message=f"Workflow lifecycle policy ended this run: {reason_code}.",
	)
	run.status = status
	run.completed_at = now
	run.current_node_id = token.node_id
	if status == "CANCELLED":
		# Shown as "Exited": the record left because an exit condition was met.
		run.error_code = "WF_EXITED"
		run.error_message = f"Exited the workflow: {reason_code}."
	run.save(ignore_permissions=True)
	increment_metric(run.workflow, run.workflow_version, "completed_runs" if status == "COMPLETED" else "cancelled_runs")
	if status == "COMPLETED" and run.started_at:
		increment_metric(run.workflow, run.workflow_version, "total_duration_seconds", max((now - run.started_at).total_seconds(), 0))
	_append_event(run.name, event_type, node_id=token.node_id, payload={"reason_code": reason_code})
	_resolve_subflow_if_any(run)


def _record_emails(value_record) -> list[str]:
	"""Email addresses of a record (Lead, Contact, Customer), normalised for consent lookups."""
	values = [value_record.get("email_id"), value_record.get("email")]
	values += [row.get("email_id") for row in (value_record.get("email_ids") or []) if hasattr(row, "get")]
	return list(dict.fromkeys(str(v).strip().lower() for v in values if v))


def _exit_condition_reason(settings: dict, value_record) -> str | None:
	"""WF-48: leave when the person unsubscribed from a chosen mailing type or left a chosen segment."""
	types = [str(t) for t in (settings.get("exit_on_unsubscribe") or []) if t]
	segments = [str(s) for s in (settings.get("exit_when_leaves_segment") or []) if s]
	if not (types or segments) or "finbyzreach" not in frappe.get_installed_apps():
		return None
	if types:
		emails = _record_emails(value_record)
		if emails and frappe.get_all(
			"Email Subscription Preference",
			filters={"email": ["in", emails], "subscription_topic": ["in", types], "status": "Unsubscribed"},
			pluck="name", limit_page_length=1,
		):
			return "UNSUBSCRIBED_FROM_MAILING_TYPE"
	if segments:
		from finbyzreach.segments import is_segment_member
		record = {"doctype": value_record.get("doctype"), "name": value_record.get("name")}
		if record["name"] and not any(is_segment_member(segment, record) for segment in segments):
			return "LEFT_SEGMENT"
	return None


def _evaluate_run_policy(settings: dict, graph: dict, value_record) -> tuple[str, str]:
	goal = settings.get("goal_condition")
	if goal and evaluate_expression(goal, value_record):
		return "GOAL_MET", "GOAL_CONDITION_TRUE"
	exit_reason = _exit_condition_reason(settings, value_record)
	if exit_reason:
		return "ELIGIBILITY_LOST", exit_reason
	if cint(settings.get("unenroll_when_ineligible")):
		eligibility = settings.get("eligibility_condition") or _trigger_condition(graph)
		if eligibility and not evaluate_expression(eligibility, value_record):
			return "ELIGIBILITY_LOST", "ELIGIBILITY_CONDITION_FALSE"
	return "NO_CHANGE", "POLICY_STILL_SATISFIED"


def _apply_run_policies(run, token, version, graph: dict, value_record) -> bool:
	settings = parse_object(version.settings_json or "{}", "workflow settings")
	outcome, reason_code = _evaluate_run_policy(settings, graph, value_record)
	if outcome == "GOAL_MET":
		_terminate_for_policy(run, token, status="COMPLETED", event_type="RUN_GOAL_MET", reason_code="GOAL_CONDITION_TRUE")
		return True
	if outcome == "ELIGIBILITY_LOST":
		_terminate_for_policy(run, token, status="CANCELLED", event_type="RUN_ELIGIBILITY_LOST", reason_code=reason_code)
		return True
	return False


def _terminate_run_from_record_event(
	run,
	*,
	outcome: str,
	reason_code: str,
	outbox_event: str,
	event_id: str,
	changed_fields: set[str],
) -> None:
	now = now_datetime()
	status = "COMPLETED" if outcome == "GOAL_MET" else "CANCELLED"
	_cancel_open_run_artifacts(
		run.name,
		completed_at=now,
		include_running_tokens=True,
		error_code="WF_POLICY_TERMINATED",
		error_message="Stopped after a relevant record change triggered lifecycle policy evaluation.",
	)
	run.status = status
	run.completed_at = now
	run.error_code = "WF_EXITED" if status == "CANCELLED" else None
	run.error_message = f"Exited the workflow: {reason_code}." if status == "CANCELLED" else None
	run.save(ignore_permissions=True)
	increment_metric(run.workflow, run.workflow_version, "completed_runs" if status == "COMPLETED" else "cancelled_runs")
	if status == "COMPLETED" and run.started_at:
		increment_metric(run.workflow, run.workflow_version, "total_duration_seconds", max((now - run.started_at).total_seconds(), 0))
	_append_event(
		run.name,
		"RUN_GOAL_MET" if outcome == "GOAL_MET" else "RUN_ELIGIBILITY_LOST",
		node_id=run.current_node_id,
		payload={
			"reason_code": reason_code,
			"source": "RECORD_CHANGE",
			"outbox_event": outbox_event,
			"event_id": event_id,
			"changed_fields": sorted(changed_fields),
		},
	)


def _records_with_email(email: str) -> list[tuple[str, str]]:
	records = [("Lead", name) for name in frappe.get_all("Lead", filters={"email_id": email}, pluck="name", limit_page_length=0)]
	records += [
		("Contact", name)
		for name in frappe.get_all("Contact Email", filters={"email_id": email, "parenttype": "Contact"}, pluck="parent", limit_page_length=0)
	]
	if frappe.get_meta("Customer").has_field("email_id"):
		records += [("Customer", name) for name in frappe.get_all("Customer", filters={"email_id": email}, pluck="name", limit_page_length=0)]
	return list(dict.fromkeys(records))


def end_runs_for_unsubscribe(email: str, topic: str) -> int:
	"""WF-48: an unsubscribe ends active runs at once when the workflow exits on that mailing type.

	The exit rule is otherwise only re-checked before the next step, so a run waiting on a
	long delay kept showing "Waiting" although it could never send again.
	"""
	email, topic = str(email or "").strip().lower(), str(topic or "").strip()
	if not email or not topic or not frappe.db.table_exists("Automation Run"):
		return 0
	ended = 0
	for record_doctype, record_name in _records_with_email(email):
		runs = frappe.get_all(
			"Automation Run",
			filters={"record_doctype": record_doctype, "record_name": record_name, "status": ["in", ["QUEUED", "RUNNING", "WAITING"]]},
			fields=["name", "workflow_version"],
			limit_page_length=0,
		)
		for row in runs:
			settings = parse_object(
				frappe.db.get_value("Automation Workflow Version", row.workflow_version, "settings_json") or "{}",
				"workflow settings",
			)
			if topic not in (settings.get("exit_on_unsubscribe") or []):
				continue
			run = frappe.get_doc("Automation Run", row.name, for_update=True)
			if run.status not in {"QUEUED", "RUNNING", "WAITING"}:
				continue
			_terminate_run_from_record_event(
				run,
				outcome="ELIGIBILITY_LOST",
				reason_code="UNSUBSCRIBED_FROM_MAILING_TYPE",
				outbox_event="",
				event_id=f"unsubscribe:{topic}"[:140],
				changed_fields=set(),
			)
			ended += 1
	return ended


def end_runs_for_goal_event(topic: str, record_doctype: str, record_name: str) -> int:
	"""WF-38: a workflow-level goal event (for example the contact calls us) ends active runs at any step."""
	ended = 0
	for candidate in _active_policy_candidates(record_doctype, record_name):
		settings = candidate.get("settings") or {}
		if topic not in (settings.get("goal_events") or []):
			continue
		run = frappe.get_doc("Automation Run", candidate["run"], for_update=True)
		if run.status not in {"QUEUED", "RUNNING", "WAITING"}:
			continue
		_terminate_run_from_record_event(
			run,
			outcome="GOAL_MET",
			reason_code=f"GOAL_EVENT:{topic}"[:140],
			outbox_event="",
			event_id=f"goal:{topic}"[:140],
			changed_fields=set(),
		)
		ended += 1
	return ended


def reevaluate_active_run_policies(
	*,
	outbox_event: str,
	event_id: str,
	record_doctype: str,
	record_name: str,
	changed_fields: set[str],
) -> list[dict]:
	"""Apply current-value policies once per run/outbox event in the event worker transaction."""
	if not changed_fields or not frappe.db.table_exists("Automation Policy Evaluation"):
		return []
	results = []
	for candidate in _active_policy_candidates(record_doctype, record_name):
		dependencies = set(candidate["dependencies"])
		relevant = dependencies.intersection(changed_fields)
		if not relevant:
			continue
		run = frappe.get_doc("Automation Run", candidate["run"], for_update=True)
		existing = frappe.db.get_value(
			"Automation Policy Evaluation",
			{"run": run.name, "event_id": event_id},
			["name", "outcome", "reason_code"],
			as_dict=True,
		)
		if existing:
			results.append(
				{
					"run": run.name,
					"evaluation": existing.name,
					"outcome": existing.outcome,
					"reason_code": existing.reason_code,
					"deduplicated": True,
				}
			)
			continue
		if run.status in RUN_TERMINAL_STATUSES:
			continue
		if frappe.db.get_value("Automation Workflow", run.workflow, "status") != "ACTIVE":
			continue
		if not workflow_runtime_allowed(run.workflow):
			continue
		version = frappe.get_doc("Automation Workflow Version", run.workflow_version)
		if version.name != candidate["version"].name or version.workflow != run.workflow:
			raise AutomationError(_("Pinned workflow version changed during policy evaluation."))
		if not is_valid_execution_user(version.execution_user):
			raise AutomationError(_("Workflow execution user is disabled or missing."))
		if not is_eligible_doctype(run.record_doctype, permission_type="read", user=version.execution_user):
			raise AutomationError(_("Workflow execution user can no longer read the enrolled DocType."))
		settings = parse_object(version.settings_json or "{}", "workflow settings")
		graph = _graph(version)
		with execution_principal(
			version.execution_user,
			{
				"trace_id": run.trace_id,
				"causation_id": event_id,
				"recursion_depth": cint(run.recursion_depth) + 1,
			},
		):
			record = frappe.get_doc(record_doctype, record_name)
			check_execution_permission(record, "read")
			outcome, reason_code = _evaluate_run_policy(settings, graph, record)
		if outcome in {"GOAL_MET", "ELIGIBILITY_LOST"}:
			_terminate_run_from_record_event(
				run,
				outcome=outcome,
				reason_code=reason_code,
				outbox_event=outbox_event,
				event_id=event_id,
				changed_fields=changed_fields,
			)
		evaluation = frappe.get_doc(
			{
				"doctype": "Automation Policy Evaluation",
				"run": run.name,
				"workflow": run.workflow,
				"workflow_version": run.workflow_version,
				"outbox_event": outbox_event,
				"event_id": event_id,
				"record_doctype": record_doctype,
				"record_name": record_name,
				"changed_fields_json": json.dumps(sorted(changed_fields)),
				"outcome": outcome,
				"reason_code": reason_code,
				"evaluated_at": now_datetime(),
			}
		).insert(ignore_permissions=True)
		results.append(
			{
				"run": run.name,
				"evaluation": evaluation.name,
				"outcome": outcome,
				"reason_code": reason_code,
				"relevant_fields": sorted(relevant),
			}
		)
	return results


def _fail_unexecutable_token(run, token, *, error_code: str, message: str) -> None:
	"""Terminally quarantine a token whose pinned runtime dependencies are gone or invalid."""
	completed_at = now_datetime()
	frappe.db.set_value(
		"Automation Run Token",
		token.name,
		{
			"status": "FAILED",
			"lease_owner": None,
			"lease_until": None,
			"error_message": str(message)[:2000],
			"completed_at": completed_at,
		},
		update_modified=False,
	)
	frappe.db.set_value(
		"Automation Run",
		run.name,
		{
			"status": "FAILED",
			"error_code": error_code,
			"error_message": str(message)[:2000],
			"completed_at": completed_at,
		},
		update_modified=False,
	)
	_append_event(
		run.name,
		"RUN_FAILED",
		node_id=token.node_id,
		payload={"error_code": error_code, "error": str(message), "phase": "runtime_preflight"},
	)
	if frappe.db.exists("Automation Workflow", run.workflow):
		record_incident(
			source_type="RUN",
			source_name=run.name,
			workflow=run.workflow,
			run=run.name,
			node_id=token.node_id,
			error_code=error_code,
			message=str(message),
			attempts=cint(token.attempts),
		)


def execute_token(token_name: str) -> None:
	_assert_worker_execution()
	run_name = frappe.db.get_value("Automation Run Token", token_name, "run")
	if not run_name:
		return
	if not frappe.db.exists("Automation Run", run_name):
		frappe.db.set_value(
			"Automation Run Token",
			token_name,
			{
				"status": "CANCELLED",
				"lease_owner": None,
				"lease_until": None,
				"error_message": "Parent automation run no longer exists.",
				"completed_at": now_datetime(),
			},
			update_modified=False,
		)
		return
	run = frappe.get_doc("Automation Run", run_name, for_update=True)
	token = frappe.get_doc("Automation Run Token", token_name, for_update=True)
	if token.status != "READY":
		return
	if run.status in RUN_TERMINAL_STATUSES:
		frappe.db.set_value(
			"Automation Run Token",
			token.name,
			{
				"status": "CANCELLED",
				"lease_owner": None,
				"lease_until": None,
				"error_message": f"Parent run is already {run.status}.",
				"completed_at": now_datetime(),
			},
			update_modified=False,
		)
		return
	if not frappe.db.exists("Automation Workflow", run.workflow):
		_fail_unexecutable_token(
			run,
			token,
			error_code="MISSING_WORKFLOW",
			message=f"Pinned automation workflow {run.workflow} no longer exists.",
		)
		return
	if not workflow_runtime_allowed(run.workflow):
		token.status = "HELD"
		token.lease_owner = None
		token.lease_until = None
		token.save(ignore_permissions=True)
		run.status = "WAITING"
		run.save(ignore_permissions=True)
		return
	workflow = frappe.get_doc("Automation Workflow", run.workflow)
	if workflow.status == "PAUSED":
		token.status = "HELD"
		token.save(ignore_permissions=True)
		run.status = "WAITING"
		run.save(ignore_permissions=True)
		return
	if workflow.status != "ACTIVE":
		cancelled_at = now_datetime()
		token.status = "CANCELLED"
		token.completed_at = cancelled_at
		token.lease_owner = None
		token.lease_until = None
		token.save(ignore_permissions=True)
		_cancel_open_run_artifacts(
			run.name,
			completed_at=cancelled_at,
			error_code="WF_WORKFLOW_INACTIVE",
			error_message=f"Workflow is {workflow.status.lower()}.",
		)
		run.status = "CANCELLED"
		run.completed_at = cancelled_at
		run.save(ignore_permissions=True)
		_append_event(run.name, "RUN_CANCELLED", node_id=token.node_id)
		return
	version_row = frappe.db.get_value(
		"Automation Workflow Version", run.workflow_version, ["name", "workflow"], as_dict=True
	)
	if not version_row or version_row.workflow != run.workflow:
		_fail_unexecutable_token(
			run,
			token,
			error_code="MISSING_WORKFLOW_VERSION",
			message="The run's pinned workflow version is missing or belongs to another workflow.",
		)
		return
	version = frappe.get_doc("Automation Workflow Version", run.workflow_version)
	if not is_valid_execution_user(version.execution_user):
		_fail_unexecutable_token(
			run,
			token,
			error_code="EXECUTION_USER_UNAVAILABLE",
			message="Workflow execution user is disabled or missing.",
		)
		return
	if not is_eligible_doctype(run.record_doctype, permission_type="read", user=version.execution_user):
		_fail_unexecutable_token(
			run,
			token,
			error_code="RECORD_DOCTYPE_UNAVAILABLE",
			message="Workflow execution user can no longer read the enrolled DocType.",
		)
		return
	try:
		graph = _graph(version)
	except Exception as exc:
		_fail_unexecutable_token(
			run,
			token,
			error_code="INVALID_PUBLISHED_GRAPH",
			message=f"Published workflow graph cannot be loaded: {exc}",
		)
		return
	node = _node_map(graph).get(token.node_id)
	if not node:
		_fail_unexecutable_token(
			run,
			token,
			error_code="MISSING_PUBLISHED_NODE",
			message="Published workflow node is missing.",
		)
		return
	try:
		with execution_principal(
			version.execution_user,
			{"trace_id": run.trace_id, "causation_id": run.causation_id or run.trace_id, "recursion_depth": cint(run.recursion_depth) + 1},
		):
			policy_record = frappe.get_doc(run.record_doctype, run.record_name)
			check_execution_permission(policy_record, "read")
			if _apply_run_policies(run, token, version, graph, _read_record(run, policy_record)):
				return
	except frappe.db.InternalError:
		raise
	except Exception as exc:
		_fail_unexecutable_token(
			run,
			token,
			error_code=getattr(exc, "code", "RUNTIME_PREFLIGHT_FAILED"),
			message=f"Workflow runtime preflight failed: {exc}",
		)
		return
	try:
		settings = parse_object(version.settings_json or {}, "workflow settings")
		if _hold_for_execution_window(run, token, node, graph, settings):
			return
	except frappe.db.InternalError:
		raise
	except Exception as exc:
		_fail_unexecutable_token(
			run,
			token,
			error_code=getattr(exc, "code", "EXECUTION_WINDOW_FAILED"),
			message=f"Workflow action-window check failed: {exc}",
		)
		return
	token.status = "RUNNING"
	token.attempts = cint(token.attempts) + 1
	token.lease_owner = getattr(frappe.local, "request_ip", None) or "worker"
	token.lease_until = add_to_date(now_datetime(), minutes=5)
	token.save(ignore_permissions=True)
	if not run.started_at:
		run.started_at = now_datetime()
	run.status = "RUNNING"
	run.current_node_id = token.node_id
	run.save(ignore_permissions=True)
	attempt = frappe.get_doc(
		{
			"doctype": "Automation Action Attempt",
			"run": run.name,
			"token": token.name,
			"node_id": token.node_id,
			"attempt_no": token.attempts,
			"status": "STARTED",
			"effect_key": _effect_key(run.name, token.node_id, token.occurrence),
			"started_at": now_datetime(),
		}
	).insert(ignore_permissions=True)
	_append_event(run.name, "NODE_STARTED", node_id=token.node_id, payload={"attempt": token.attempts})
	frappe.db.savepoint("automation_node")
	try:
		with execution_principal(
			version.execution_user,
			{
				"trace_id": run.trace_id,
				"causation_id": run.causation_id or run.trace_id,
				"recursion_depth": cint(run.recursion_depth) + 1,
			},
		):
			record = frappe.get_doc(run.record_doctype, run.record_name)
			result = _execute_node(run, token, node, record, _read_record(run, record), _completed_outputs(run.name))
	except frappe.db.InternalError:
		raise
	except Exception as exc:
		frappe.db.rollback(save_point="automation_node")
		_handle_failure(run, token, attempt, exc)
		return
	attempt.status = "COMPLETED" if result["status"] == "COMPLETE" else "WAITING"
	attempt.output_json = json.dumps(result.get("output") or {}, default=str)
	attempt.completed_at = now_datetime()
	attempt.save(ignore_permissions=True)
	_finish_or_continue(run, token, graph, result)


def execute_external_effect(ledger_name: str, token_name: str) -> None:
	"""Perform a persisted external effect in its own Frappe-managed job transaction."""
	_assert_worker_execution()

	# Fetch without locks first to avoid holding DB locks during network IO
	ledger = frappe.get_doc("Automation Effect Ledger", ledger_name)
	if ledger.status not in {"PENDING", "STARTED"}:
		return
	token = frappe.get_doc("Automation Run Token", token_name)
	run = frappe.get_doc("Automation Run", token.run)
	if token.status != "WAITING" or run.status in RUN_TERMINAL_STATUSES:
		return

	if not workflow_runtime_allowed(run.workflow):
		# We need locks to modify state
		run = frappe.get_doc("Automation Run", run.name, for_update=True)
		token = frappe.get_doc("Automation Run Token", token_name, for_update=True)
		token.status = "HELD"
		token.save(ignore_permissions=True)
		return

	workflow = frappe.get_doc("Automation Workflow", run.workflow)
	if workflow.status != "ACTIVE":
		run = frappe.get_doc("Automation Run", run.name, for_update=True)
		token = frappe.get_doc("Automation Run Token", token.name, for_update=True)
		if token.status == "WAITING" and run.status not in RUN_TERMINAL_STATUSES:
			token.status = "HELD"
			token.save(ignore_permissions=True)
		return
	version = frappe.get_doc("Automation Workflow Version", run.workflow_version)
	if not is_valid_execution_user(version.execution_user):
		_fail_unexecutable_token(
			run,
			token,
			error_code="EXECUTION_USER_UNAVAILABLE",
			message="Workflow execution user is disabled, missing, or not a System User.",
		)
		return
	graph = _graph(version)
	node = _node_map(graph).get(token.node_id)
	if not node or node.get("type") not in EXTERNAL_ACTION_NODE_TYPES:
		raise AutomationError(_("Persisted external action node is missing or invalid."))

	attempt_name = frappe.db.get_value(
		"Automation Action Attempt",
		{"token": token.name},
		"name",
		order_by="attempt_no desc",
	)
	attempt = frappe.get_doc("Automation Action Attempt", attempt_name) if attempt_name else None
	ledger = _claim_external_effect_delivery(ledger.name, token.name)
	if not ledger:
		return
	if frappe.in_test:
		# Production commits the claim; tests mark the same boundary so a failed
		# finish rolls back exactly what it would roll back in a worker.
		frappe.db.savepoint(EXTERNAL_FINALIZE_SAVEPOINT)

	try:
		from .external import AutomationUnknownCommitError, execute_external

		with execution_principal(
			version.execution_user,
			{
				"trace_id": run.trace_id,
				"causation_id": run.causation_id or run.trace_id,
				"recursion_depth": cint(run.recursion_depth) + 1,
			},
		):
			record = frappe.get_doc(run.record_doctype, run.record_name)
			check_execution_permission(record, "read")
			value_record = _read_record(run, record)

			# EXECUTE NETWORK I/O (No DB locks held here!)
			result = execute_external(
				node["type"],
				run,
				node.get("config") or {},
				record=value_record,
				outputs=_completed_outputs(run.name),
				effect_key=ledger.effect_key,
				workflow_settings=parse_object(version.settings_json or {}, "workflow settings"),
				node_id=str(node.get("id") or token.node_id),
				token_name=token.name,
				claim_send=lambda payload: _claim_send_key(ledger.name, node["type"], payload),
			)
	except Exception as exc:
		from .external import AutomationSendRefusedError, AutomationUnknownCommitError

		# Acquire locks to record failure
		run = frappe.get_doc("Automation Run", run.name, for_update=True)
		token = frappe.get_doc("Automation Run Token", token.name, for_update=True)
		ledger = frappe.get_doc("Automation Effect Ledger", ledger.name, for_update=True)
		if ledger.status != "PROCESSING":
			return

		uncertain_send = (
			_send_key(ledger)
			and node["type"] not in ROLLBACK_SAFE_EXTERNAL_NODE_TYPES
			and not isinstance(exc, (AutomationTransientError, AutomationSendRefusedError))
		)
		if isinstance(exc, AutomationUnknownCommitError) or uncertain_send:
			# Same bookkeeping as the stale sweeper, so the run shows why it waits and an
			# incident and dead letter exist now, not only after 15 minutes.
			_quarantine_unknown_commit(ledger, str(exc))
			return

		ledger.status = "FAILED"
		ledger.result_json = json.dumps({"error": str(exc)}, default=str)
		ledger.completed_at = now_datetime()
		ledger.save(ignore_permissions=True)

		if attempt:
			_handle_failure(run, token, attempt, exc)
		return

	attempt_name = attempt.name if attempt else None
	if node["type"] not in ROLLBACK_SAFE_EXTERNAL_NODE_TYPES:
		# The provider has the request. Keep its answer durable before the run is
		# continued, so a failed finish can be retried instead of becoming UNKNOWN_COMMIT.
		_persist_delivered_result(ledger.name, result)
	try:
		_record_external_success(run.name, token.name, ledger.name, attempt_name, graph, result)
	except Exception as exc:
		# Without this, a lock conflict while continuing the run rolled back the
		# step's own writes and left the effect PROCESSING, so 15 minutes later it
		# surfaced as WF_UNKNOWN_COMMIT with no reason (UAT, 25.11.2026).
		if frappe.in_test:
			frappe.db.rollback(save_point=EXTERNAL_FINALIZE_SAVEPOINT)
		else:
			frappe.db.rollback()
		# Log first and keep the log: recording the failure takes the same row locks
		# that just failed, so it can fail too.
		frappe.log_error(
			title=_("Workflow step could not be finished"),
			reference_doctype="Automation Run",
			reference_name=run.name,
		)
		if not frappe.in_test:
			frappe.db.commit()  # nosemgrep
		if node["type"] not in ROLLBACK_SAFE_EXTERNAL_NODE_TYPES and _retry_delivered_finish(
			run.name, token.name, ledger.name, attempt_name, graph, result
		):
			return
		try:
			_record_external_finalize_failure(ledger.name, token.name, attempt_name, node["type"], exc)
		except Exception:
			if not frappe.in_test:
				frappe.db.rollback()
			# The effect stays PROCESSING; recover_stale_external_effects quarantines it later.
			frappe.log_error(
				title=_("Workflow step failure could not be recorded"),
				reference_doctype="Automation Run",
				reference_name=run.name,
			)
		if not frappe.in_test:
			frappe.db.commit()  # nosemgrep


EXTERNAL_FINALIZE_SAVEPOINT = "automation_external_finalize"


DELIVERED_FINISH_RETRIES = 3


def _persist_delivered_result(ledger_name: str, result: dict) -> None:
	"""Store the provider result on the ledger and make it durable (still PROCESSING)."""
	# The send claim stays on the ledger, so a retry cannot send the same message again.
	key = _send_key(frappe._dict(result_json=frappe.db.get_value("Automation Effect Ledger", ledger_name, "result_json")))
	payload = {"delivered": True, "result": result}
	frappe.db.set_value(
		"Automation Effect Ledger",
		ledger_name,
		"result_json",
		json.dumps({**payload, "_send_key": key} if key else payload, default=str),
	)
	if frappe.in_test:
		# Tests own the wrapping transaction: move the rollback point past the write.
		frappe.db.savepoint(EXTERNAL_FINALIZE_SAVEPOINT)
	else:
		frappe.db.commit()  # nosemgrep


def _retry_delivered_finish(run_name, token_name, ledger_name, attempt_name, graph, result) -> bool:
	"""Finish a run whose provider call is known to have happened. True when it worked."""
	for _attempt in range(DELIVERED_FINISH_RETRIES):
		try:
			_record_external_success(run_name, token_name, ledger_name, attempt_name, graph, result)
		except Exception:
			if frappe.in_test:
				frappe.db.rollback(save_point=EXTERNAL_FINALIZE_SAVEPOINT)
			else:
				frappe.db.rollback()
			frappe.log_error(
				title=_("Workflow step finish retry failed"),
				reference_doctype="Automation Run",
				reference_name=run_name,
			)
			continue
		if not frappe.in_test:
			frappe.db.commit()  # nosemgrep
		return True
	return False


def _delivered_result(ledger) -> dict | None:
	try:
		data = json.loads(ledger.result_json or "{}") or {}
	except (TypeError, ValueError):
		return None
	result = data.get("result") if isinstance(data, dict) and data.get("delivered") else None
	return result if isinstance(result, dict) and result.get("status") else None


def _finish_delivered_effect(ledger) -> bool:
	"""Stale sweeper: the provider answered earlier; finish the run instead of quarantining it."""
	result = _delivered_result(ledger)
	if not result:
		return False
	token_name = frappe.db.get_value(
		"Automation Run Token",
		{
			"run": ledger.run,
			"node_id": ledger.node_id,
			"status": "WAITING",
			"output_json": ["like", f'%"{ledger.name}"%'],
		},
		"name",
		order_by="creation desc",
	)
	run = frappe.db.get_value("Automation Run", ledger.run, ["workflow_version"], as_dict=True)
	if not token_name or not run:
		return False
	graph = _graph(frappe.get_doc("Automation Workflow Version", run.workflow_version))
	attempt_name = frappe.db.get_value(
		"Automation Action Attempt", {"token": token_name}, "name", order_by="attempt_no desc"
	)
	frappe.db.savepoint("automation_delivered_finish")
	try:
		_record_external_success(ledger.run, token_name, ledger.name, attempt_name, graph, result)
	except Exception:
		frappe.db.rollback(save_point="automation_delivered_finish")
		frappe.log_error(
			title=_("Workflow step finish retry failed"),
			reference_doctype="Automation Run",
			reference_name=ledger.run,
		)
		return False
	return True


def _record_external_success(run_name, token_name, ledger_name, attempt_name, graph, result) -> None:
	# Acquire locks to record success
	run = frappe.get_doc("Automation Run", run_name, for_update=True)
	token = frappe.get_doc("Automation Run Token", token_name, for_update=True)
	ledger = frappe.get_doc("Automation Effect Ledger", ledger_name, for_update=True)

	# Verify states haven't changed while we were doing network I/O
	if ledger.status != "PROCESSING" or token.status != "WAITING" or run.status in RUN_TERMINAL_STATUSES:
		return

	ledger.status = "COMPLETED"
	ledger.result_json = _external_result(ledger, result.get("output") or {})
	ledger.completed_at = now_datetime()
	ledger.save(ignore_permissions=True)

	if attempt_name:
		attempt = frappe.get_doc("Automation Action Attempt", attempt_name, for_update=True)
		attempt.status = "COMPLETED" if result["status"] == "COMPLETE" else "WAITING"
		attempt.output_json = json.dumps(result.get("output") or {}, default=str)
		attempt.completed_at = now_datetime()
		attempt.save(ignore_permissions=True)

	_finish_or_continue(run, token, graph, result)


def _record_external_finalize_failure(ledger_name, token_name, attempt_name, node_type, exc) -> None:
	"""Record why an external step could not be finished after its action ran.

	The caller has rolled back everything written since the effect was claimed,
	including what the action itself wrote to the database. Queued email is such
	an action: Frappe only sends Email Queue rows that were committed, so the
	rolled-back email was never delivered and the step takes the ordinary
	failure path (a retry when the error is transient). Other actions reached a
	provider, so their delivery stays unknown until an operator reconciles it,
	but the run now carries the reason.
	"""
	run_name = frappe.db.get_value("Automation Run Token", token_name, "run")
	if not run_name:
		return
	run = frappe.get_doc("Automation Run", run_name, for_update=True)
	token = frappe.get_doc("Automation Run Token", token_name, for_update=True)
	ledger = frappe.get_doc("Automation Effect Ledger", ledger_name, for_update=True)
	if ledger.status != "PROCESSING" or token.status != "WAITING" or run.status in RUN_TERMINAL_STATUSES:
		return
	error = str(exc)[:2000]
	if node_type in ROLLBACK_SAFE_EXTERNAL_NODE_TYPES and attempt_name:
		ledger.status = "FAILED"
		ledger.result_json = json.dumps({"error": error, "rolled_back": True})
		ledger.completed_at = now_datetime()
		ledger.save(ignore_permissions=True)
		attempt = frappe.get_doc("Automation Action Attempt", attempt_name, for_update=True)
		_handle_failure(run, token, attempt, exc)
		return
	else:
		# Without an attempt there is no failure path for the token, so the effect stays
		# PROCESSING and stale recovery quarantines it with this reason instead of the run hanging.
		try:
			kept = json.loads(ledger.result_json or "{}")
		except (TypeError, ValueError):
			kept = {}
		kept = kept if isinstance(kept, dict) else {}
		# Keep a stored provider result so the sweeper can still finish the run.
		ledger.result_json = json.dumps({**kept, "finalize_error": error}, default=str)
		ledger.save(ignore_permissions=True)
	token.error_message = error
	token.save(ignore_permissions=True)
	_append_event(
		run.name,
		"EXTERNAL_EFFECT_FINALIZE_FAILED",
		node_id=token.node_id,
		payload={"effect": ledger.name, "error": error},
	)


def _quarantine_unknown_commit(ledger, message: str, extra: dict | None = None) -> None:
	"""Mark an effect UNKNOWN_COMMIT and leave the operator the reason, run state and an incident."""
	ledger.status = "UNKNOWN_COMMIT"
	ledger.result_json = _external_result(ledger, {"error": message, **(extra or {})})
	ledger.save(ignore_permissions=True)
	token_name = frappe.db.get_value(
		"Automation Run Token",
		{
			"run": ledger.run,
			"node_id": ledger.node_id,
			"status": "WAITING",
			"output_json": ["like", f'%"{ledger.name}"%'],
		},
		"name",
		order_by="creation desc",
	)
	attempts = 0
	if token_name:
		token = frappe.get_doc("Automation Run Token", token_name, for_update=True)
		token.error_message = message
		token.save(ignore_permissions=True)
		attempt_name = frappe.db.get_value(
			"Automation Action Attempt", {"token": token.name}, "name", order_by="attempt_no desc"
		)
		if attempt_name:
			attempt = frappe.get_doc("Automation Action Attempt", attempt_name, for_update=True)
			attempt.status = "UNKNOWN_COMMIT"
			attempt.error_message = message
			attempt.completed_at = now_datetime()
			attempt.save(ignore_permissions=True)
			attempts = cint(attempt.attempt_no)
	workflow_name = None
	run_name = None
	if frappe.db.exists("Automation Run", ledger.run):
		run = frappe.get_doc("Automation Run", ledger.run, for_update=True)
		run_name = run.name
		workflow_name = run.workflow if frappe.db.exists("Automation Workflow", run.workflow) else None
		if run.status not in RUN_TERMINAL_STATUSES:
			frappe.db.set_value(
				"Automation Run",
				run.name,
				{
					"status": "WAITING",
					"error_code": "WF_UNKNOWN_COMMIT",
					"error_message": message,
				},
				update_modified=False,
			)
			_append_event(
				run.name,
				"EXTERNAL_EFFECT_REQUIRES_RECONCILIATION",
				node_id=ledger.node_id,
				payload={"effect": ledger.name},
			)
	record_incident(
		source_type="EXTERNAL",
		source_name=ledger.name,
		error_code="WF_UNKNOWN_COMMIT",
		message=message,
		workflow=workflow_name,
		run=run_name,
		node_id=ledger.node_id,
		attempts=attempts,
	)


def recover_stale_external_effects() -> int:
	"""Quarantine external effects whose worker outcome can no longer be proven.

	A stale PENDING row has never been claimed and is safe to enqueue again. A
	stale PROCESSING row may have reached the provider, so it becomes
	UNKNOWN_COMMIT and requires operator reconciliation. STARTED remains the
	conservative interpretation for rows created before the state split existed.
	"""
	if not automation_enabled() or not frappe.db.table_exists("Automation Effect Ledger"):
		return 0
	stale_after_minutes = min(max(int_setting("alert_queue_age_minutes", 15), 1), 24 * 60)
	cutoff = add_to_date(now_datetime(), minutes=-stale_after_minutes)
	limit = min(max(int_setting("token_batch_size", 100), 1), 500)
	recovered = 0
	pending_rows = frappe.get_all(
		"Automation Effect Ledger",
		filters={"status": "PENDING", "modified": ["<=", cutoff]},
		fields=["name"],
		order_by="modified asc",
		limit=limit,
	)
	for row in pending_rows:
		ledger = frappe.get_doc("Automation Effect Ledger", row.name, for_update=True)
		if ledger.status != "PENDING" or not ledger.modified or ledger.modified > cutoff:
			continue
		token_name = frappe.db.get_value(
			"Automation Run Token",
			{
				"run": ledger.run,
				"node_id": ledger.node_id,
				"status": "WAITING",
				"output_json": ["like", f'%"{ledger.name}"%'],
			},
			"name",
			order_by="creation desc",
		)
		if not token_name:
			continue
		frappe.enqueue(
			"finbyzai.workflow_builder.engine.execute_external_effect",
			ledger_name=ledger.name,
			token_name=token_name,
			queue="default",
			enqueue_after_commit=True,
			job_id=f"automation-external-{ledger.name}",
			deduplicate=True,
		)
		frappe.db.set_value(
			"Automation Effect Ledger", ledger.name, "modified", now_datetime(), update_modified=False
		)
		recovered += 1

	rows = frappe.get_all(
		"Automation Effect Ledger",
		filters={"status": ["in", ["PROCESSING", "STARTED"]], "modified": ["<=", cutoff]},
		fields=["name"],
		order_by="modified asc",
		limit=limit,
	)
	for row in rows:
		ledger = frappe.get_doc("Automation Effect Ledger", row.name, for_update=True)
		if ledger.status not in {"PROCESSING", "STARTED"} or not ledger.modified or ledger.modified > cutoff:
			continue
		message = _(
			"External action remained in progress beyond {0} minutes. Its delivery state is unknown; reconcile it as delivered or not delivered before continuing."
		).format(stale_after_minutes)
		try:
			last_error = (json.loads(ledger.result_json or "{}") or {}).get("finalize_error")
		except (TypeError, ValueError, AttributeError):
			last_error = None
		if last_error:
			message = f"{message} {_('Last error: {0}').format(last_error)}"
		if ledger.status == "PROCESSING" and _finish_delivered_effect(ledger):
			recovered += 1
			continue
		_quarantine_unknown_commit(ledger, message, {"recovered_stale_effect": True})
		recovered += 1
	return recovered


def _lock_due_timers(names: list[str]) -> list:
	"""Lock only the timer rows. A join would make MariaDB lock the Run and Workflow rows too,
	and enroll() locks those FOR UPDATE."""
	if not names:
		return []
	timer = frappe.qb.DocType("Automation Timer")
	return (
		frappe.qb.from_(timer)
		.select(timer.name)
		.where(timer.name.isin(names))
		.where(timer.status == "ACTIVE")
		.where(timer.due_at <= now_datetime())
		.orderby(timer.due_at)
		.for_update(skip_locked=True)
		.run(as_dict=True)
	)


def release_due_timers() -> int:
	if not automation_enabled() or not frappe.db.table_exists("Automation Timer"):
		return 0
	batch_size = min(max(int_setting("timer_batch_size", 100), 1), 500)
	# Timers of a paused workflow are left out of the batch itself. Otherwise
	# `batch_size` of them would be picked first on every tick and no later timer,
	# of any workflow, would ever be released.
	timer, run_table, workflow_table = (
		frappe.qb.DocType("Automation Timer"),
		frappe.qb.DocType("Automation Run"),
		frappe.qb.DocType("Automation Workflow"),
	)
	due_names = (
		frappe.qb.from_(timer)
		.join(run_table)
		.on(run_table.name == timer.run)
		.join(workflow_table)
		.on(workflow_table.name == run_table.workflow)
		.select(timer.name)
		.where(timer.status == "ACTIVE")
		.where(timer.due_at <= now_datetime())
		.where(workflow_table.status != "PAUSED")
		.orderby(timer.due_at)
		.limit(batch_size)
		.run(pluck="name")
	)
	rows = _lock_due_timers(due_names)
	released = 0
	for row in rows:
		timer = frappe.get_doc("Automation Timer", row.name, for_update=True)
		if timer.status != "ACTIVE":
			continue
		token = frappe.get_doc("Automation Run Token", timer.token, for_update=True)
		run = frappe.get_doc("Automation Run", timer.run)
		workflow = frappe.get_doc("Automation Workflow", run.workflow)
		if not workflow_runtime_allowed(workflow.name):
			continue
		if workflow.status == "PAUSED":
			continue
		if workflow.status != "ACTIVE" or run.status in RUN_TERMINAL_STATUSES:
			timer.status = "CANCELLED"
			timer.save(ignore_permissions=True)
			continue
		timer.status = "RELEASED"
		timer.released_at = now_datetime()
		timer.save(ignore_permissions=True)
		token.status = "READY"
		token.available_at = now_datetime()
		if timer.timer_type in {"DELAY", "TIMEOUT"}:
			payload = json.loads(token.output_json or "{}")
			payload["released"] = True
			if timer.timer_type == "TIMEOUT":
				payload.update({"event_payload": None, "timed_out": True, "matched_handle": "timeout"})
			token.output_json = json.dumps(payload)
		token.lease_owner = None
		token.lease_until = None
		token.save(ignore_permissions=True)
		run.status = "QUEUED"
		run.save(ignore_permissions=True)
		_append_event(run.name, "TIMER_RELEASED", node_id=token.node_id)
		_queue_token(token.name)
		released += 1
	return released


def release_event_waiters(
	event_topic: str,
	payload: dict | None = None,
	*,
	record_doctype: str | None = None,
	record_name: str | None = None,
	source_doctype: str | None = None,
	source_name: str | None = None,
	limit: int = 500,
) -> int:
	"""Release durable event waits. Call this after the source transaction commits."""
	event_topic = str(event_topic or "").strip()
	if not event_topic:
		raise AutomationError(_("Event topic is required."))
	if payload is not None and not isinstance(payload, dict):
		raise AutomationError(_("Event payload must be a JSON object."))
	if event_topic == "channel.reply" and not (record_doctype and record_name):
		raise AutomationError(_("A channel reply must identify its enrolled record."))
	row_limit = min(max(cint(limit), 1), 500)
	timer_names: list[str] = []

	def add_candidates(filters: dict) -> None:
		for name in frappe.get_all(
			"Automation Timer",
			filters={
				"status": "ACTIVE",
				"timer_type": ["in", ["TIMEOUT", "EVENT_WAIT"]],
				"event_topic": event_topic,
				**filters,
			},
			pluck="name",
			order_by="creation asc",
			limit=row_limit,
		):
			if name not in timer_names:
				timer_names.append(name)

	if record_doctype and record_name:
		add_candidates(
			{
				"record_doctype": record_doctype,
				"record_name": record_name,
				"source_type": "ENROLLED_RECORD",
			}
		)
	if source_doctype and source_name:
		add_candidates(
			{
				"source_doctype": source_doctype,
				"source_name": source_name,
				"source_type": ["in", ["ACTION_EMAIL", "ACTION_RECORD"]],
			}
		)
	if not (record_doctype and record_name) and not (source_doctype and source_name):
		# Backward-compatible integration boundary: callers that can only provide
		# an event payload still scan the indexed topic, never an unrelated global
		# timer window. Source IDs in token state remain authoritative below.
		add_candidates({})
	# Active timers created before source indexing was introduced remain
	# releasable until the migration backfill has visited them.
	add_candidates({"record_doctype": ["is", "not set"]})
	released = 0
	for timer_name in timer_names:
		timer = frappe.get_doc("Automation Timer", timer_name, for_update=True)
		if timer.status != "ACTIVE" or timer.timer_type not in {"TIMEOUT", "EVENT_WAIT"}:
			continue
		run = frappe.get_doc("Automation Run", timer.run)
		if record_doctype and run.record_doctype != record_doctype:
			continue
		if record_name and run.record_name != record_name:
			continue
		if run.status in RUN_TERMINAL_STATUSES or not workflow_runtime_allowed(run.workflow):
			continue
		version = frappe.get_doc("Automation Workflow Version", run.workflow_version)
		node = _node_map(_graph(version)).get(timer.node_id)
		if not node or node.get("type") != "delay.until_event":
			continue
		if str((node.get("config") or {}).get("event_topic") or "").strip() != event_topic:
			continue
		if not event_filter_matches((node.get("config") or {}).get("event_filter"), payload):
			continue
		token = frappe.get_doc("Automation Run Token", timer.token, for_update=True)
		if token.status != "WAITING":
			continue
		waiting_state = json.loads(token.output_json or "{}")
		expected_source = waiting_state.get("event_source_id")
		if expected_source and waiting_state.get("event_source_type") != "ENROLLED_RECORD":
			payload_source = source_name or (payload or {}).get("email_queue") or (payload or {}).get("email_id") or (payload or {}).get("message_id")
			if str(payload_source or "") != str(expected_source):
				continue
		outcome_time = now_datetime()
		if (payload or {}).get("occurred_at"):
			try:
				occurred_at = frappe.utils.get_datetime((payload or {}).get("occurred_at"))
				timer_created_at = frappe.utils.get_datetime(timer.creation)
				if timer_created_at <= occurred_at <= outcome_time:
					outcome_time = occurred_at
			except (TypeError, ValueError):
				pass
		timed_out = bool(
			timer.timer_type == "TIMEOUT"
			and timer.due_at
			and frappe.utils.get_datetime(timer.due_at) <= outcome_time
		)
		timer.status = "RELEASED"
		timer.released_at = now_datetime()
		timer.save(ignore_permissions=True)
		token.status = "READY"
		token.available_at = now_datetime()
		token.lease_owner = None
		token.lease_until = None
		token.output_json = json.dumps({
			**waiting_state,
			"released": True,
			"event_payload": None if timed_out else payload or {},
			"timed_out": timed_out,
			"matched_handle": "timeout" if timed_out else "event",
		})
		token.save(ignore_permissions=True)
		run.status = "QUEUED"
		run.save(ignore_permissions=True)
		_append_event(
			run.name,
			"TIMER_RELEASED" if timed_out else "EVENT_WAIT_RELEASED",
			node_id=token.node_id,
			payload={"event_topic": event_topic, "outcome": "timeout" if timed_out else "event"},
		)
		_queue_token(token.name)
		released += 1
	return released


def recover_orphaned_active_runs() -> int:
	"""Terminally quarantine active runs whose immutable workflow contract is gone."""
	if not automation_enabled() or not frappe.db.table_exists("Automation Run"):
		return 0
	limit = min(max(int_setting("token_batch_size", 100), 1), 500)
	rows = frappe.get_all(
		"Automation Run",
		filters={"status": ["in", ["QUEUED", "RUNNING"]]},
		fields=["name"],
		order_by="modified asc",
		limit=limit,
	)
	recovered = 0
	for row in rows:
		run = frappe.get_doc("Automation Run", row.name, for_update=True)
		if run.status not in {"QUEUED", "RUNNING"}:
			continue
		workflow_exists = frappe.db.exists("Automation Workflow", run.workflow)
		version_exists = frappe.db.exists(
			"Automation Workflow Version", {"name": run.workflow_version, "workflow": run.workflow}
		)
		if workflow_exists and version_exists:
			continue
		error_code = "MISSING_WORKFLOW" if not workflow_exists else "MISSING_WORKFLOW_VERSION"
		message = (
			_("Pinned automation workflow no longer exists.")
			if not workflow_exists
			else _("Pinned automation workflow version no longer exists or belongs to another workflow.")
		)
		completed_at = now_datetime()
		_cancel_open_run_artifacts(
			run.name,
			completed_at=completed_at,
			include_running_tokens=True,
			error_code=error_code,
			error_message=message,
		)
		frappe.db.set_value(
			"Automation Run",
			run.name,
			{
				"status": "FAILED",
				"completed_at": completed_at,
				"error_code": error_code,
				"error_message": message,
			},
			update_modified=False,
		)
		_append_event(run.name, "RUN_QUARANTINED", payload={"error_code": error_code})
		record_incident(
			source_type="RUN",
			source_name=run.name,
			error_code=error_code,
			message=message,
			workflow=run.workflow if workflow_exists else None,
			run=run.name,
		)
		recovered += 1
	return recovered


def dispatch_ready_tokens(token_names: list[str] | None = None) -> int:
	"""Recover expired leases and wake ready tokens after worker/Redis crashes."""
	if not automation_enabled() or not frappe.db.table_exists("Automation Run Token"):
		return 0
	batch_size = min(max(int_setting("token_batch_size", 100), 1), 500)
	running_filters = {"status": "RUNNING", "lease_until": ["<=", now_datetime()]}
	if token_names is not None:
		if not token_names:
			return 0
		running_filters["name"] = ["in", token_names]
	for row in frappe.get_list(
		"Automation Run Token",
		filters=running_filters,
		fields=["name", "run"],
		ignore_permissions=True,
		limit=batch_size,
	):
		token = frappe.get_doc("Automation Run Token", row.name, for_update=True)
		if token.status != "RUNNING" or not token.lease_until or token.lease_until > now_datetime():
			continue
		token.status = "READY"
		token.available_at = now_datetime()
		token.lease_owner = None
		token.lease_until = None
		token.save(ignore_permissions=True)
		frappe.db.set_value("Automation Run", token.run, "status", "QUEUED", update_modified=False)

	ready_filters = {"status": "READY", "available_at": ["<=", now_datetime()]}
	if token_names is not None:
		ready_filters["name"] = ["in", token_names]
	ready = frappe.get_list(
		"Automation Run Token",
		filters=ready_filters,
		pluck="name",
		ignore_permissions=True,
		limit=batch_size,
	)
	for token_name in ready:
		_queue_token(token_name)
	return len(ready)


def open_run_count(workflow_name: str) -> int:
	"""Records currently inside the workflow (WF-06): they are paused while it is a draft."""
	return frappe.db.count("Automation Run", {"workflow": workflow_name, "status": ["not in", list(RUN_TERMINAL_STATUSES)]})


def move_runs_to_version(workflow_name: str, new_version: str) -> dict:
	"""WF-07: records paused during an edit continue on the NEW version.

	A run moves when every open step still exists in the new graph with the same node type. Otherwise it
	is ended as failed (shown in the enrollment history) and the record is enrolled again from the
	start when it still qualifies; the new version's own eligibility rules decide that.
	"""
	version = frappe.get_doc("Automation Workflow Version", new_version)
	new_nodes = _node_map(_graph(version))
	result = {"moved": 0, "failed": 0, "re_enrolled": 0}
	runs = frappe.get_all(
		"Automation Run",
		filters={"workflow": workflow_name, "status": ["not in", list(RUN_TERMINAL_STATUSES)], "workflow_version": ["!=", new_version]},
		fields=["name", "workflow_version", "record_doctype", "record_name"], limit_page_length=0, order_by="creation asc",
	)
	old_graphs = {}
	for run in runs:
		old_nodes = old_graphs.get(run.workflow_version)
		if old_nodes is None:
			old_nodes = old_graphs[run.workflow_version] = _node_map(_graph(frappe.get_doc("Automation Workflow Version", run.workflow_version)))
		open_nodes = set(frappe.get_all(
			"Automation Run Token", filters={"run": run.name, "status": ["not in", ["COMPLETED", "FAILED", "CANCELLED"]]},
			pluck="node_id", limit_page_length=0,
		))
		compatible = all(
			node_id in new_nodes and node_id in old_nodes and new_nodes[node_id].get("type") == old_nodes[node_id].get("type")
			for node_id in open_nodes
		)
		if compatible:
			frappe.db.set_value("Automation Run", run.name, "workflow_version", new_version, update_modified=False)
			_append_event(run.name, "RUN_MOVED_TO_VERSION", payload={"from": run.workflow_version, "to": new_version})
			result["moved"] += 1
			continue
		now = now_datetime()
		_cancel_open_run_artifacts(run.name, completed_at=now, error_code="WF_VERSION_CHANGED",
			error_message="The workflow was republished and this run's current step no longer exists in the new version.")
		frappe.db.set_value("Automation Run", run.name, {"status": "FAILED", "completed_at": now, "error_code": "WF_VERSION_CHANGED",
			"error_message": "Republished: the current step no longer exists. The record is enrolled again when it qualifies."}, update_modified=False)
		_append_event(run.name, "RUN_VERSION_MISMATCH", payload={"to": new_version})
		result["failed"] += 1
		if enroll(workflow_name, run.record_doctype, run.record_name, source="REPUBLISH",
				occurrence_key=f"republish:{run.name}:{new_version}"[:140], workflow_version=new_version):
			result["re_enrolled"] += 1
	return result


def resume_held_tokens(workflow_name: str) -> int:
	if not workflow_runtime_allowed(workflow_name):
		return 0
	run_names = frappe.get_list(
		"Automation Run", filters={"workflow": workflow_name}, pluck="name", ignore_permissions=True, limit=0
	)
	if not run_names:
		return 0
	rows = frappe.get_list(
		"Automation Run Token",
		filters={
			"status": "HELD",
			"run": ["in", run_names],
		},
		pluck="name",
		ignore_permissions=True,
		limit=0,
	)
	for token_name in rows:
		frappe.db.set_value("Automation Run Token", token_name, "status", "READY", update_modified=False)
		_queue_token(token_name)
	return len(rows)


def cancel_run_record(run_name: str) -> dict:
	run = frappe.get_doc("Automation Run", run_name, for_update=True)
	check_doc_permission(run, "read")
	require_operate(run.workflow)
	if run.status in RUN_TERMINAL_STATUSES:
		return {"run_id": run.name, "status": run.status}
	cancelled_at = now_datetime()
	run.status = "CANCELLED"
	run.completed_at = cancelled_at
	run.save(ignore_permissions=True)
	increment_metric(run.workflow, run.workflow_version, "cancelled_runs")
	_cancel_open_run_artifacts(
		run.name,
		completed_at=cancelled_at,
		error_code="WF_OPERATOR_CANCELLED",
		error_message="Workflow run was cancelled by an operator.",
	)
	_append_event(run.name, "RUN_CANCELLED")
	_resolve_subflow_if_any(run)
	return {"run_id": run.name, "status": run.status}


def apply_response_policy(record_doctype: str, record_name: str, payload: dict | None = None) -> int:
	"""Unenroll active runs whose pinned communication policy stops on reply."""
	rows = frappe.get_all(
		"Automation Run",
		filters={
			"record_doctype": record_doctype,
			"record_name": record_name,
			"status": ["not in", list(RUN_TERMINAL_STATUSES)],
		},
		fields=["name", "workflow", "workflow_version"],
		limit=0,
	)
	stopped = 0
	mark_read = False
	for row in rows:
		version = frappe.get_doc("Automation Workflow Version", row.workflow_version)
		communication = parse_object(version.settings_json or {}, "workflow settings").get("communication") or {}
		mark_read = mark_read or bool(cint(communication.get("mark_responses_read")))
		if not cint(communication.get("stop_on_response")):
			continue
		run = frappe.get_doc("Automation Run", row.name, for_update=True)
		if run.status in RUN_TERMINAL_STATUSES:
			continue
		cancelled_at = now_datetime()
		_cancel_open_run_artifacts(
			run.name,
			completed_at=cancelled_at,
			error_code="RESPONSE_RECEIVED",
			error_message="Workflow stopped because the enrolled record responded.",
		)
		run.status = "CANCELLED"
		run.completed_at = cancelled_at
		run.error_code = "RESPONSE_RECEIVED"
		run.error_message = _("Workflow stopped because the enrolled record responded.")
		run.save(ignore_permissions=True)
		_append_event(run.name, "RUN_STOPPED_ON_RESPONSE", payload=payload or {})
		increment_metric(run.workflow, run.workflow_version, "cancelled_runs")
		_resolve_subflow_if_any(run)
		stopped += 1
	communication_name = str((payload or {}).get("communication") or "")
	if mark_read and communication_name and frappe.db.exists("Communication", communication_name):
		frappe.db.set_value(
			"Communication",
			communication_name,
			{"seen": 1, "unread_notification_sent": 1},
			update_modified=False,
		)
	return stopped


def retry_run_record(run_name: str) -> dict:
	run = frappe.get_doc("Automation Run", run_name, for_update=True)
	check_doc_permission(run, "read")
	require_operate(run.workflow)
	if run.status != "FAILED":
		raise AutomationError(_("Only failed runs can be retried."))
	token_name = frappe.db.get_value("Automation Run Token", {"run": run.name, "status": "FAILED"}, "name")
	if not token_name:
		raise AutomationError(_("Failed run has no retryable token."))
	frappe.db.set_value("Automation Run Token", token_name, {"status": "READY", "error_message": None}, update_modified=False)
	run.status = "QUEUED"
	run.error_code = None
	run.error_message = None
	run.completed_at = None
	run.save(ignore_permissions=True)
	_append_event(run.name, "RUN_RETRY_REQUESTED")
	_queue_token(token_name)
	return {"run_id": run.name, "status": run.status}


def reconcile_external_effect(ledger_name: str, resolution: str) -> dict:
	ledger = frappe.get_doc("Automation Effect Ledger", ledger_name, for_update=True)
	require_operate(frappe.db.get_value("Automation Run", ledger.run, "workflow"))
	if ledger.status != "UNKNOWN_COMMIT":
		raise AutomationError(_("Only effects with unknown delivery state can be reconciled."))
	resolution = str(resolution or "").upper()
	if resolution not in {"DELIVERED", "NOT_DELIVERED"}:
		raise AutomationError(_("Resolution must be delivered or not delivered."))
	run = frappe.get_doc("Automation Run", ledger.run, for_update=True)
	token_name = frappe.db.get_value("Automation Run Token", {"run": run.name, "node_id": ledger.node_id}, "name")
	if not token_name:
		raise AutomationError(_("External effect token is missing."))
	token = frappe.get_doc("Automation Run Token", token_name, for_update=True)
	if resolution == "DELIVERED":
		result = {"operator_reconciled": True, "resolution": "DELIVERED"}
		ledger.status = "COMPLETED"
		ledger.result_json = _external_result(ledger, result)
		ledger.completed_at = now_datetime()
		ledger.save(ignore_permissions=True)
		token.status = "READY"
		token.output_json = json.dumps({"external_completed": True, "result": result})
	else:
		ledger.status = "PENDING"
		ledger.result_json = None
		ledger.completed_at = None
		ledger.save(ignore_permissions=True)
		token.status = "WAITING"
	token.error_message = None
	token.save(ignore_permissions=True)
	run.status = "QUEUED" if resolution == "DELIVERED" else "WAITING"
	run.error_code = None
	run.error_message = None
	run.save(ignore_permissions=True)
	_append_event(run.name, "EXTERNAL_EFFECT_RECONCILED", node_id=ledger.node_id, payload={"effect": ledger.name, "resolution": resolution})
	if resolution == "DELIVERED":
		_queue_token(token.name)
	else:
		frappe.enqueue(
			"finbyzai.workflow_builder.engine.execute_external_effect",
			ledger_name=ledger.name,
			token_name=token.name,
			queue="default",
			enqueue_after_commit=True,
			job_id=f"automation-external-{ledger.name}-reconciled",
			deduplicate=True,
		)
	return {"effect_id": ledger.name, "resolution": resolution, "run_id": run.name}


def list_run_records(
	workflow_name: str,
	start: int = 0,
	page_length: int = 50,
	record_name: str | None = None,
) -> dict:
	workflow = frappe.get_doc("Automation Workflow", workflow_name)
	check_doc_permission(workflow, "read")
	filters = {"workflow": workflow_name}
	needle = str(record_name or "").strip()
	if needle:
		filters["record_name"] = ["like", f"%{needle}%"]
	limit = min(max(cint(page_length), 1), 100)
	rows = frappe.get_list(
		"Automation Run",
		filters=filters,
		fields=["name", "workflow_version", "record_doctype", "record_name", "source", "status", "started_at", "completed_at", "error_code", "modified"],
		order_by="creation desc",
		start=max(cint(start), 0),
		limit=limit + 1,
	)
	count_rows = frappe.get_list(
		"Automation Run",
		filters=filters,
		fields=[{"COUNT": "name", "as": "count"}],
		limit=1,
	)
	return {
		"rows": rows[:limit],
		"has_more": len(rows) > limit,
		"total_count": cint(count_rows[0].get("count")) if count_rows and hasattr(count_rows[0], "get") else 0,
		"workflow": {
			"name": workflow.name,
			"title": workflow.title,
			"primary_doctype": workflow.primary_doctype,
			"status": workflow.status,
			"active_version": workflow.active_version,
			"trigger_type": published_trigger_type(workflow.active_version),
			"runtime_allowed": workflow_runtime_allowed(workflow.name),
		},
	}


def _add_wait_reasons(run, graph: dict, tokens: list) -> None:
	"""WF-49: tell the user in plain words why a step is waiting and until when."""
	waiting = [token for token in tokens if token.status in {"WAITING", "READY", "QUEUED"}]
	if not waiting:
		return
	nodes = _node_map(graph)
	timers = {
		row.token: row
		for row in frappe.get_all(
			"Automation Timer",
			filters={"run": run.name, "status": "ACTIVE"},
			fields=["token", "timer_type", "due_at", "event_topic"],
			order_by="due_at asc",
			limit_page_length=0,
		)
	}
	workflow_status = frappe.db.get_value("Automation Workflow", run.workflow, "status")
	approvals = {
		row.node_id: row.reviewer
		for row in frappe.get_all("Automation Human Approval", filters={"run": run.name, "status": "PENDING"}, fields=["node_id", "reviewer"])
	} if frappe.db.table_exists("Automation Human Approval") else {}
	from .registry import BUSINESS_EVENT_CATALOG

	labels = {event["topic"]: event["label"] for event in BUSINESS_EVENT_CATALOG if isinstance(event, dict) and event.get("topic")}
	zone = get_system_timezone()
	for token in waiting:
		node_type = (nodes.get(token.node_id) or {}).get("type", "")
		timer = timers.get(token.name)
		due = f"{frappe.utils.format_datetime(timer.due_at, 'dd.MM.yyyy HH:mm')} ({zone})" if timer and timer.due_at else ""
		output = json.loads(token.output_json or "{}") if token.output_json else {}
		if workflow_status in {"PAUSED", "DRAFT"}:
			reason = _("Paused: the workflow is paused or being edited. It continues after it is published or resumed.")
		elif token.node_id in approvals:
			reason = _("Waiting for approval by {0}.").format(approvals[token.node_id])
		elif timer and timer.timer_type == "EVENT_WAIT":
			event = labels.get(timer.event_topic) or timer.event_topic or _("the event")
			reason = _("Waiting for: {0}. Gives up at {1}.").format(event, due) if due else _("Waiting for: {0}.").format(event)
		elif timer and timer.timer_type == "RETRY":
			reason = _("The last attempt failed. Next try at {0}.").format(due)
		elif timer and output.get("execution_window"):
			reason = _("Outside the allowed sending hours. Continues at {0}.").format(due)
		elif timer and node_type == "delay.drip":
			reason = _("Waiting for its drip batch. Released at {0}.").format(due)
		elif timer and node_type == "delay.business_hours":
			reason = _("Waiting for business hours. Continues at {0}.").format(due)
		elif timer:
			reason = _("Waiting until {0}.").format(due)
		elif token.status in {"READY", "QUEUED"}:
			reason = _("Ready. The background worker picks it up within a few minutes.")
		else:
			reason = None
		token["wait_reason"] = reason


def get_run_record(run_name: str) -> dict:
	run = frappe.get_doc("Automation Run", run_name)
	check_doc_permission(run, "read")
	version = frappe.get_doc("Automation Workflow Version", run.workflow_version)
	tokens = frappe.get_list("Automation Run Token", filters={"run": run.name}, fields=["name", "node_id", "occurrence", "status", "attempts", "output_json", "error_message"], order_by="creation asc")
	trace = {section: get_run_trace(run.name, section, 0, 100) for section in _RUN_TRACE_SECTIONS}
	graph = _graph(version)
	_add_wait_reasons(run, graph, tokens)
	return {
		"run": run.as_dict(no_nulls=True), "graph": graph,
		"version_settings": parse_object(version.settings_json or "{}", "workflow settings"),
		"tokens": tokens,
		**{section: page["rows"] for section, page in trace.items()},
		"trace_has_more": {section: page["has_more"] for section, page in trace.items()},
	}


_RUN_TRACE_SECTIONS = {
	"events": (
		"Automation Run Event",
		["name", "sequence_no", "event_type", "node_id", "payload_json", "occurred_at"],
		"sequence_no asc",
	),
	"attempts": (
		"Automation Action Attempt",
		["name", "token", "node_id", "attempt_no", "status", "effect_key", "error_code", "error_message", "output_json", "started_at", "completed_at"],
		"creation asc",
	),
	"ai_attempts": (
		"Automation AI Attempt",
		["name", "node_id", "status", "profile_version", "mode", "provider", "model", "confidence", "citations_json", "usage_json", "input_tokens", "output_tokens", "estimated_cost", "latency_ms", "output_hash", "error_code", "error_message", "started_at", "completed_at"],
		"creation asc",
	),
	"approvals": (
		"Automation Human Approval",
		["name", "node_id", "reviewer", "status", "title", "draft_text", "final_text", "decision_comment", "created_at", "expires_at", "reviewed_at", "reviewed_by"],
		"creation asc",
	),
	"enrollment_decisions": (
		"Automation Enrollment Decision",
		["name", "decision", "reason_code", "evidence_json", "source", "trace_id", "decided_at"],
		"creation asc",
	),
	"policy_evaluations": (
		"Automation Policy Evaluation",
		["name", "outbox_event", "event_id", "changed_fields_json", "outcome", "reason_code", "evaluated_at"],
		"creation asc",
	),
}


def get_run_trace(run_name: str, section: str, start: int = 0, page_length: int = 100) -> dict:
	run = frappe.get_doc("Automation Run", run_name)
	check_doc_permission(run, "read")
	section = str(section or "").strip()
	if section not in _RUN_TRACE_SECTIONS:
		raise AutomationError(_("Unsupported run trace section."))
	doctype, fields, order_by = _RUN_TRACE_SECTIONS[section]
	if not frappe.db.table_exists(doctype):
		return {"rows": [], "has_more": False}
	limit = min(max(cint(page_length), 1), 200)
	rows = frappe.get_list(
		doctype,
		filters={"run": run.name},
		fields=fields,
		order_by=order_by,
		start=max(cint(start), 0),
		limit=limit + 1,
	)
	return {"rows": rows[:limit], "has_more": len(rows) > limit}


def simulate_graph(graph: dict, record, *, start_node_id: str | None = None, execution_user: str | None = None) -> dict:
	nodes = _node_map(graph)
	current = start_node_id or graph.get("start_node_id")
	path = []
	outputs: dict[str, Any] = {}
	visited = 0
	while current and current in nodes and visited <= len(nodes):
		visited += 1
		node = nodes[current]
		config = node.get("config") or {}
		entry = {
			"node_id": current,
			"type": node["type"],
			"status": "EVALUATED",
			"confidence": "observed",
			"output": {},
		}
		handle = None
		if node["type"] == "condition.if_else":
			if cint(node.get("type_version") or 1) >= 2:
				handle = "none"
				branch_name = "None"
				for branch in config.get("branches") or []:
					if isinstance(branch, dict) and evaluate_expression(branch.get("condition"), record, outputs):
						handle = str(branch.get("handle") or "")
						branch_name = str(branch.get("name") or handle)
						break
				entry["output"] = {"matched": handle != "none", "selected_handle": handle, "branch_name": branch_name}
			else:
				matched = evaluate_expression(config.get("condition"), record, outputs)
				handle = "true" if matched else "false"
				entry["output"] = {"matched": matched, "selected_handle": handle, "branch_name": "Yes" if matched else "No"}
		elif node["type"] == "condition.random_split":
			branches = [branch for branch in config.get("branches") or [] if isinstance(branch, dict)]
			# Simulations are intentionally stable for the same record and node.
			seed = f"simulation\0{record.doctype}\0{record.name}\0{current}".encode()
			bucket = int.from_bytes(hashlib.sha256(seed).digest()[:8], "big") / 2**64 * 100
			cumulative = 0.0
			selected = branches[-1] if branches else {}
			for branch in branches:
				cumulative += float(branch.get("percentage") or 0)
				if bucket < cumulative:
					selected = branch
					break
			handle = str(selected.get("handle") or "")
			entry["output"] = {"selected_handle": handle, "branch_name": str(selected.get("name") or handle), "bucket": round(bucket, 6)}
		elif node["type"] == "condition.switch":
			field = str(config.get("field") or "")
			raw_value = record.get(field)
			value = "" if raw_value is None else str(raw_value)
			handle = "default"
			for case in config.get("cases") or []:
				if str(case.get("value") or "") == value:
					handle = str(case.get("handle") or case.get("value") or "")
					break
			entry["output"] = {"value": value, "matched_handle": handle}
		elif node["type"] == "condition.deduplicate":
			duplicate, matched_fields = _find_duplicate(node, record)
			handle = "duplicate" if duplicate else "unique"
			entry["output"] = {"duplicate_name": duplicate, "is_duplicate": bool(duplicate), "matched_fields": matched_fields, "selected_handle": handle}
		elif node["type"] == "delay.fixed":
			entry["status"] = "PREDICTED"
			entry["confidence"] = "predicted"
			entry["output"] = {"delay_seconds": cint(config.get("seconds")), "due_at": str(_fixed_delay_due_at(config)), "released": False}
		elif node["type"] == "delay.drip":
			entry["status"] = "PREDICTED"
			entry["confidence"] = "predicted"
			entry["output"] = {"batch_size": cint(config.get("batch_size")), "interval_seconds": cint(config.get("interval_seconds")), "released": False}
		elif node["type"] == "delay.until_date":
			mode = str(config.get("mode") or ("literal" if config.get("datetime") else "field"))
			if mode == "literal":
				due_value = config.get("datetime")
				source = {"mode": "literal"}
			else:
				fieldname = str(config.get("field") or "")
				due_value = record.get(fieldname)
				source = {"mode": "field", "field": fieldname}
				if due_value in (None, ""):
					entry["status"] = "FAILED"
					entry["note"] = _("Wait-until field {0} has no date value.").format(fieldname)
					outputs[current] = entry["output"]
					path.append(entry)
					return {"path": path, "mutated": False, "completed": False}
			due_at = frappe.utils.get_datetime(due_value)
			entry["output"] = {**source, "due_at": str(due_at), "released": due_at <= now_datetime()}
		elif node["type"] == "delay.until_event":
			entry["status"] = "PREDICTED"
			entry["confidence"] = "predicted"
			event_source = config.get("event_source")
			data_source = event_wait_data_source(config)
			if data_source == "action_output":
				source_id = resolve_value(event_source, record=record, outputs=outputs) if event_source else None
				source_doctype = resolve_value(config.get("event_source_doctype"), record=record, outputs=outputs) if config.get("event_source_doctype") else None
				if not source_doctype and isinstance(event_source, dict) and event_source.get("path") == "email_queue":
					source_doctype = "Email Queue"
				source_type = "ACTION_EMAIL" if source_doctype == "Email Queue" else "ACTION_RECORD"
			else:
				source_id = record.name
				source_doctype = record.doctype
				source_type = "ENROLLED_RECORD"
			wait_indefinitely = event_wait_timeout_mode(config) == "indefinite"
			entry["output"] = {
				"event_payload": {},
				"timed_out": False,
				"released": False,
				"matched_handle": None,
				"event_source_id": source_id,
				"event_source_doctype": source_doctype,
				"event_source_type": source_type,
				"wait_indefinitely": wait_indefinitely,
				"due_at": None if wait_indefinitely else str(add_to_date(now_datetime(), seconds=cint(config.get("timeout_seconds") or 86400))),
			}
		elif node["type"] == "delay.business_hours":
			entry["output"] = _business_hours_state(config)
			entry["status"] = "OBSERVED" if entry["output"]["released"] else "PREDICTED"
			entry["confidence"] = "observed" if entry["output"]["released"] else "predicted"
		elif node["type"] == "transform.value":
			values = [resolve_value(value, record=record, outputs=outputs) for value in (config.get("values") or [])]
			value = _transform_output(config, values, seed=f"simulation\0{record.doctype}\0{record.name}\0{current}")
			entry["output"] = {"value": value}
		elif node["type"] == "transform.associated_record":
			reference_field = str(config.get("reference_field") or "")
			fetch_field = str(config.get("fetch_field") or "")
			linked_name = record.get(reference_field)
			field = frappe.get_meta(record.doctype).get_field(reference_field)
			target_doctype = field.options if field and field.fieldtype == "Link" else record.get(field.options) if field and field.fieldtype == "Dynamic Link" else None
			if target_doctype and linked_name:
				linked_record = frappe.get_doc(target_doctype, linked_name)
				if not frappe.has_permission(target_doctype, ptype="read", doc=linked_record, user=execution_user or frappe.session.user):
					raise frappe.PermissionError
				value = linked_record.get(fetch_field)
			else:
				value = None
			entry["output"] = {"value": value, "linked_name": linked_name}
		elif node["type"] == "transform.child_records":
			child_table_field = str(config.get("child_table_field") or "")
			fetch_field = str(config.get("fetch_field") or "")
			field = frappe.get_meta(record.doctype).get_field(child_table_field)
			children = record.get(child_table_field) or []
			if field and field.fieldtype == "Table MultiSelect":
				definition = _table_multiselect_definition(record.doctype, child_table_field)
				link_field = definition[1].fieldname if definition else None
				values = _multiselect_names(record.doctype, child_table_field, children) if fetch_field == link_field else [child.get(fetch_field) for child in children]
			else:
				values = [child.get(fetch_field) for child in children]
			entry["output"] = {"values": values, "count": len(values)}
		elif node["type"] == "action.manage_association":
			entry["status"] = "PREDICTED"
			entry["confidence"] = "predicted"
			entry["output"] = {"doctype": record.doctype, "name": record.name, "operation": config.get("operation") or "link", "target_name": config.get("target_name")}
		elif node["type"] == "action.numeric_adjust":
			entry["status"] = "PREDICTED"
			entry["confidence"] = "predicted"
			fieldname = str(config.get("field") or "")
			previous = frappe.utils.flt(record.get(fieldname))
			new_value = _calculate_numeric_adjustment(previous, str(config.get("operation") or "add"), frappe.utils.flt(config.get("amount") or 0))
			entry["output"] = {"doctype": record.doctype, "name": record.name, "field": fieldname, "previous": previous, "new_value": new_value}
		elif node["type"] == "action.round_robin":
			entry["status"] = "PREDICTED"
			entry["confidence"] = "predicted"
			entry["note"] = _("The assignment cursor is not advanced during simulation.")
			entry["output"] = {"doctype": record.doctype, "name": record.name, "assigned_to": "__simulated__", "group": config.get("group") or "", "assignment_version": cint(node.get("type_version") or 1)}
		elif node["type"] == "action.call_subflow":
			entry["status"] = "PREDICTED"
			entry["confidence"] = "predicted"
			entry["output"] = {"run_id": "ARUN-00000", "status": "WAITING" if cint(config.get("wait_for_completion", 1)) else "QUEUED"}
		elif node["type"] in {"action.update_record", "action.create_record"}:
			entry["status"] = "PREDICTED"
			entry["confidence"] = "predicted"
			assignments = _update_assignments(config, value_record=record, live_record=record, outputs=outputs) if node["type"] == "action.update_record" else _assignments(config, record=record, outputs=outputs)
			entry["output"] = {
				"doctype": record.doctype if node["type"] == "action.update_record" else config.get("target_doctype"),
				"name": "__simulated__",
				"values": assignments,
				**({"updated_fields": sorted(assignments)} if node["type"] == "action.update_record" else {}),
			}
		elif node["type"] == "action.create_todo":
			entry["status"] = "PREDICTED"
			entry["confidence"] = "predicted"
			entry["output"] = {"doctype": "ToDo", "name": "__simulated__", "allocated_to": config.get("allocated_to")}
		elif node["type"] == "action.add_comment":
			entry["status"] = "PREDICTED"
			entry["confidence"] = "predicted"
			entry["output"] = {"comment": "__simulated__"}
		elif node["type"] == "action.create_note":
			entry["status"] = "PREDICTED"
			entry["confidence"] = "predicted"
			entry["output"] = {"note": "__simulated__"}
		elif node["type"] == "action.copy_record":
			entry["status"] = "PREDICTED"
			entry["confidence"] = "predicted"
			entry["output"] = {"doctype": record.doctype, "name": "__simulated__"}
		elif node["type"] == "action.merge_contact":
			entry["status"] = "PREDICTED"
			entry["confidence"] = "predicted"
			entry["note"] = _("The exact canonical Contact is resolved safely at runtime.")
			entry["output"] = {"canonical_contact": "__runtime_match__", "merged_contact": record.name, "matched_fields": config.get("match_fields") or [], "deleted": True, "terminate_path": True}
		elif node["type"] == "action.unassign_record":
			entry["status"] = "PREDICTED"
			entry["confidence"] = "predicted"
			entry["output"] = {"closed_assignments": frappe.db.count("ToDo", {"reference_type": record.doctype, "reference_name": record.name, "status": "Open"})}
		elif node["type"] == "action.verify_email":
			entry["status"] = "OBSERVED"
			entry["confidence"] = "observed"
			email = str(resolve_value(config.get("email"), record=record, outputs=outputs) or "").strip()
			# never probe mail servers from a simulation: port 25 probes can hold a web worker ~16 s
			entry["output"] = _email_verification(email, False)
			if cint(config.get("check_mailbox")):
				entry["output"]["mailbox"] = "not_checked"
		elif node["type"] == "action.mark_communications_read":
			entry["status"] = "PREDICTED"
			entry["confidence"] = "predicted"
			entry["output"] = {"updated": frappe.db.count("Communication", {"reference_doctype": record.doctype, "reference_name": record.name, "sent_or_received": "Received", "seen": 0})}
		elif node["type"] == "action.remove_from_workflow":
			entry["status"] = "PREDICTED"
			entry["confidence"] = "predicted"
			target_workflow = str(config.get("target_workflow") or "current")
			entry["output"] = {"cancelled_runs": None, "target_workflow": target_workflow, "terminate_path": target_workflow == "current"}
		elif node["type"] == "action.complete_goal":
			entry["status"] = "PREDICTED"
			entry["confidence"] = "predicted"
			entry["output"] = {"goal": str(config.get("goal") or "Goal reached")[:140], "terminate_path": True}
		elif node["type"] == "action.go_to":
			entry["status"] = "PREDICTED"
			entry["confidence"] = "predicted"
			entry["output"] = {"target_node_id": str(config.get("target_node_id") or "")}
		elif node["type"] == "action.notify_user":
			entry["status"] = "PREDICTED"
			entry["confidence"] = "predicted"
			audience = str(config.get("audience") or "specific")
			if audience == "assigned":
				recipients = frappe.get_all("ToDo", filters={"reference_type": record.doctype, "reference_name": record.name, "status": "Open"}, pluck="allocated_to", limit=500)
			elif audience == "all":
				recipients = frappe.get_all("User", filters={"enabled": 1, "user_type": "System User"}, pluck="name", limit=500)
			else:
				recipients = [config.get("for_user")]
			recipients = _enabled_user_names(recipients)
			entry["output"] = {"for_user": recipients[0] if len(recipients) == 1 else None, "recipients": recipients, "recipient_count": len(recipients)}
		elif node["type"] == "action.mcp_tool":
			entry["status"] = "REQUIRES_LIVE_TEST"
			entry["note"] = _("Outside MCP servers are not called during simulation.")
			entry["output"] = {"status": "not_executed"}
			outputs[current] = entry["output"]
		elif node["type"] in {"action.ai_generate", "action.ai_support_agent", "action.flow_agent", "action.ai_function", "action.ai_choice"}:
			entry["status"] = "REQUIRES_AI_TEST"
			entry["confidence"] = "unknown"
			entry["note"] = _("AI outcomes are not guessed during deterministic simulation. Use Test AI on this step to run an explicitly confirmed billable test.")
			entry["output"] = {"requires_ai_test": True, "billable": False, "status": "not_executed"}
			outputs[current] = entry["output"]
			path.append(entry)
			return {"path": path, "mutated": False, "completed": False, "requires_ai_test": True}
		elif node["type"] == "action.human_approval":
			entry["status"] = "REQUIRES_HUMAN_APPROVAL"
			entry["confidence"] = "unknown"
			entry["note"] = _("The run pauses here until the assigned reviewer approves, edits, or rejects the draft.")
			entry["output"] = {
				"approval_id": "__pending__",
				"status": "PENDING",
				"draft_text": resolve_value(config.get("draft_text"), record=record, outputs=outputs),
			}
			outputs[current] = entry["output"]
			path.append(entry)
			return {"path": path, "mutated": False, "completed": False, "requires_human_approval": True}
		elif node["type"] == "action.send_email":
			entry["status"] = "SKIPPED_EXTERNAL"
			entry["confidence"] = "skipped"
			entry["note"] = _("External delivery is never performed during simulation.")
			entry["output"] = {
				"recipient": resolve_value(config.get("recipient"), record=record, outputs=outputs),
				"email_queue": "__simulated__",
				"sender": config.get("sender_email") or None,
				"reply_to": config.get("reply_to") or None,
				"email_template": config.get("email_template") or None,
				"content_hash": "__simulated__" if config.get("email_template") else None,
				"subscription_topic": config.get("subscription_topic") or None,
				"suppressed": None,
				"suppression_reason": None,
			}
		elif node["type"] == "action.send_sms":
			entry["status"] = "SKIPPED_EXTERNAL"
			entry["confidence"] = "skipped"
			entry["note"] = _("External delivery is never performed during simulation.")
			entry["output"] = {"recipient": resolve_value(config.get("recipient"), record=record, outputs=outputs), "status": "WOULD_SEND", "status_code": None, "consent_check": True}
		elif node["type"] == "action.webhook":
			entry["status"] = "SKIPPED_EXTERNAL"
			entry["confidence"] = "skipped"
			entry["note"] = _("External delivery is never performed during simulation.")
			entry["output"] = {"status_code": 200, "response_hash": "__simulated__"}
		elif node["type"] == "action.instagram_message":
			entry["status"] = "SKIPPED_EXTERNAL"
			entry["confidence"] = "skipped"
			entry["note"] = _("Instagram delivery is never performed during simulation.")
			entry["output"] = {"recipient_id": resolve_value(config.get("recipient_id"), record=record, outputs=outputs), "status_code": 200, "response_hash": "__simulated__"}
		elif node["type"] == "action.asana":
			entry["status"] = "SKIPPED_EXTERNAL"
			entry["confidence"] = "skipped"
			entry["note"] = _("Asana mutations are never performed during simulation.")
			entry["output"] = {"gid": "__simulated__", "name": None, "permalink_url": None, "operation": config.get("operation")}
		elif node["type"] == "action.delete_record":
			entry["status"] = "PREDICTED"
			entry["confidence"] = "predicted"
			entry["output"] = {"doctype": record.doctype, "name": record.name, "deleted": True}
		else:
			from .registry import get_node_definition
			definition = get_node_definition(node["type"])
			if definition and definition.get("executor"):
				entry["output"] = {"simulated_plugin": True}
		outputs[current] = entry["output"]
		path.append(entry)
		terminal_prediction = node["type"] in {"action.delete_record", "action.merge_contact", "action.complete_goal"} or (node["type"] == "action.remove_from_workflow" and config.get("target_workflow", "current") == "current")
		next_nodes = [] if terminal_prediction else ([str(config.get("target_node_id"))] if node["type"] == "action.go_to" else _next_nodes(graph, current, handle))
		current = next_nodes[0] if next_nodes else None
	return {"path": path, "mutated": False, "completed": not current}
