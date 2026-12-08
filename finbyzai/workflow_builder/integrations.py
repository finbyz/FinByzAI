from __future__ import annotations

import json
import re

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, now_datetime, validate_email_address

from .configuration import automation_enabled
from .errors import AutomationError
from .events import signal_business_event
from .schema import ABANDONED_CART_DEFAULT_HOURS, abandoned_cart_threshold_hours, event_trigger_entries
from .commerce import order_values


AIRCALL_LINK_DOCTYPES = {"Contact", "Lead", "Opportunity", "Customer"}
TERMINAL_CALL_STATUSES = {"Completed", "Failed", "Busy", "No Answer", "Cancelled"}
EMAIL_DELIVERY_TOPICS = {
	"Bounced": "email.hard_bounced",
	"Soft-Bounced": "email.soft_bounced",
	"Marked As Spam": "email.complained",
	"Clicked": "email.clicked",
	"Opened": "email.opened",
	"Recipient Unsubscribed": "email.unsubscribed",
}
TRACKING_EVENT_TOPICS = {
	"Opened": "email.opened",
	"Clicked": "email.clicked",
	"Bounced": "email.hard_bounced",
	"Soft-Bounced": "email.soft_bounced",
	"Marked As Spam": "email.complained",
	"Unsubscribed": "email.unsubscribed",
}

_DELIVERY_REPORT_SENDERS = ("mailer-daemon", "postmaster")
_HARD_BOUNCE_SUBJECTS = (
	"delivery status notification (failure)",
	"delivery failure",
	"mail delivery failed",
	"returned mail",
	"undeliverable",
)
_SOFT_BOUNCE_SUBJECTS = (
	"delivery status notification (delay)",
	"delivery delayed",
	"delayed delivery",
	"still trying to deliver",
)


def _runtime_ready() -> bool:
	try:
		return bool(
			automation_enabled()
			and frappe.db.table_exists("Automation Workflow")
			and frappe.db.table_exists("Automation Timer")
		)
	except Exception:
		return False


def _signal(topic: str, record_doctype: str, record_name: str, payload: dict, occurrence: str) -> None:
	try:
		if not record_doctype or not record_name or not _runtime_ready():
			return
		signal_business_event(
			topic,
			payload,
			record_doctype=record_doctype,
			record_name=record_name,
			idempotency_key=occurrence,
		)
	except Exception:
		# A CRM call, login, list subscription, or order must remain successful
		# even if automation is temporarily unavailable.
		frappe.log_error(
			title=f"Workflow business event failed: {topic}",
			message=frappe.get_traceback(),
		)


def capture_aircall_inbound_call(doc, method=None) -> None:
	"""Emit one event when an inbound Aircall Call Log becomes terminal."""
	if doc.doctype != "Call Log" or doc.get("medium") != "Aircall" or doc.get("type") != "Incoming":
		return
	if doc.get("status") not in TERMINAL_CALL_STATUSES:
		return
	previous = doc.get_doc_before_save()
	if previous and previous.get("status") in TERMINAL_CALL_STATUSES:
		return

	payload = {
		"event_id": f"aircall:{doc.get('id') or doc.name}:inbound",
		"aircall_call_id": doc.get("id"),
		"call_log": doc.name,
		"phone_number": doc.get("from"),
		"outcome": doc.get("status"),
		"duration": doc.get("duration"),
	}
	links = {
		(row.get("link_doctype"), row.get("link_name"))
		for row in (doc.get("links") or [])
		if row.get("link_doctype") in AIRCALL_LINK_DOCTYPES and row.get("link_name")
	}
	if doc.get("customer"):
		links.add(("Customer", doc.get("customer")))
	try:
		from aircall_integration.aircall_integration.call_context import get_contacts_matching_number

		for contact in get_contacts_matching_number(doc.get("from")):
			links.add(("Contact", contact))
	except ImportError:
		pass
	except Exception:
		frappe.log_error(title="Aircall Contact workflow matching failed", message=frappe.get_traceback())
	for doctype, name in sorted(links):
		_signal("crm.call.inbound", doctype, name, payload, payload["event_id"])


def capture_lead_qualified(doc, method=None) -> None:
	if doc.doctype != "Lead" or doc.get("qualification_status") != "Qualified":
		return
	previous = doc.get_doc_before_save()
	if previous and previous.get("qualification_status") == "Qualified":
		return
	payload = {
		"event_id": f"lead:{doc.name}:qualified:{doc.get('modified')}",
		"qualification_status": "Qualified",
	}
	_signal("crm.lead.qualified", "Lead", doc.name, payload, payload["event_id"])


def capture_email_group_membership(doc, method=None) -> None:
	"""Resolve Email Group membership to the supported enrolled CRM records."""
	if doc.doctype != "Email Group Member" or cint(doc.get("unsubscribed")):
		return
	previous = doc.get_doc_before_save()
	if previous and not cint(previous.get("unsubscribed")):
		return
	email = str(doc.get("email") or "").strip()
	if not email:
		return
	payload = {
		"event_id": f"email-group:{doc.name}:{doc.get('modified')}",
		"list_name": doc.get("email_group"),
		"email": email,
	}
	try:
		for doctype in ("Contact", "Lead"):
			for name in frappe.get_all(doctype, filters={"email_id": email}, pluck="name", limit=100):
				_signal("crm.contact.list.joined", doctype, name, payload, payload["event_id"])
	except Exception:
		frappe.log_error(title="Email Group workflow matching failed", message=frappe.get_traceback())


def capture_sales_order_created(doc, method=None) -> None:
	if doc.doctype != "Sales Order" or not doc.get("customer"):
		return
	quotation_names = sorted(
		{row.get("prevdoc_docname") for row in (doc.get("items") or []) if row.get("prevdoc_docname")}
	)
	try:
		portal_order = bool(
			quotation_names
			and frappe.db.exists(
				"Quotation",
				{
					"name": ["in", quotation_names],
					"quotation_to": "Customer",
					"order_type": "Shopping Cart",
				},
			)
		)
	except Exception:
		portal_order = False
		frappe.log_error(title="Sales Order workflow source lookup failed", message=frappe.get_traceback())
	payload = {
		"event_id": f"sales-order:{doc.name}:created",
		**order_values(doc),
		"sales_order": doc.name,
		"order_type": doc.get("order_type"),
		"source": "Customer Portal" if portal_order else "ERPNext",
		"quotation": quotation_names[0] if len(quotation_names) == 1 else None,
	}
	_signal("commerce.order.created", "Customer", doc.get("customer"), payload, payload["event_id"])


# An out-of-office message is not a person's reply and must not end a workflow (WF-38, EM-33).
# The Communication keeps no headers, so it is recognised by the subject prefix mail programs add.
_AUTO_REPLY_SUBJECT = re.compile(
	r"^\s*(?:(?:re|aw|wg|tr|fwd?)\s*:\s*)*(?:out of (?:the )?office|automatic reply|auto[- ]?reply|autoreply|"
	r"automatische antwort|abwesenheit(?:snotiz)?|r[ée]ponse automatique|absence du bureau|"
	r"risposta automatica|fuori sede)",
	re.IGNORECASE,
)


def _is_auto_reply(subject) -> bool:
	return bool(_AUTO_REPLY_SUBJECT.match(str(subject or "")))


def capture_customer_portal_login(login_manager=None) -> None:
	"""Emit a Customer event once Frappe has created a website-user session."""
	if not login_manager or getattr(login_manager, "user_type", None) != "Website User":
		return
	# A sign-in without a Customer (a Contact or Lead only) still starts Contact and Lead workflows.
	customer = None
	try:
		from customer_portal.utils.portal import get_current_customer_name

		customer = get_current_customer_name()
	except (ImportError, frappe.PermissionError, frappe.DoesNotExistError):
		customer = None
	except Exception:
		# Only a missing portal, permission or Customer may fall through to the Contact
		# and Lead events. An unexpected failure is logged and stops here.
		frappe.log_error(title="Customer Portal workflow login event failed", message=frappe.get_traceback())
		return
	session_id = str(getattr(frappe.session, "sid", "") or frappe.generate_hash(length=20))
	payload = {
		"event_id": f"customer-portal:{session_id}",
		"portal": "Customer Portal",
	}
	if customer:
		_signal("commerce.store.login", "Customer", customer, payload, payload["event_id"])
	# Contact and Lead workflows react to the same sign-in (matched by user or e-mail).
	user = str(getattr(login_manager, "user", "") or frappe.session.user or "")
	if not user or user in {"Guest", "Administrator"}:
		return
	contact = frappe.db.get_value("Contact", {"user": user}, "name") or frappe.db.get_value(
		"Contact Email", {"email_id": user, "parenttype": "Contact"}, "parent"
	)
	if contact:
		_signal("commerce.store.login", "Contact", contact, payload, f"{payload['event_id']}:contact")
	lead = frappe.db.get_value("Lead", {"email_id": user}, "name")
	if lead:
		_signal("commerce.store.login", "Lead", lead, payload, f"{payload['event_id']}:lead")


def capture_web_form_submission(doc, method=None) -> None:
	"""Emit after the authoritative Web Form save created or updated its target."""
	if not getattr(frappe.flags, "in_web_form", False):
		return
	form_name = str(getattr(frappe.form_dict, "web_form", "") or "").strip()
	if not form_name or frappe.get_cached_value("Web Form", form_name, "doc_type") != doc.doctype:
		return
	# Web Form.accept can save the target again while attaching files. Keep one
	# occurrence for that target throughout this request, including both hooks.
	occurrences = getattr(frappe.flags, "workflow_web_form_occurrences", None)
	if occurrences is None:
		occurrences = frappe.flags.workflow_web_form_occurrences = {}
	key = (form_name, doc.doctype, doc.name)
	if key in occurrences:
		return
	occurrences[key] = frappe.generate_hash(length=20)
	payload = {
		"event_id": f"web-form:{form_name}:{doc.doctype}:{doc.name}:{occurrences[key]}",
		"form_source": "Frappe Web Form",
		"web_form": form_name,
		"form_name": form_name,  # Compatibility for published legacy filters.
		"operation": "Update" if doc.get_doc_before_save() else "Create",
	}
	_signal("crm.form.submitted", doc.doctype, doc.name, payload, payload["event_id"])


def capture_fp_form_submission(
	form: str | None = None,
	submission: str | None = None,
	route: str | None = None,
	operation: str | None = None,
	target_doctype: str | None = None,
	target_name: str | None = None,
	metadata: dict | None = None,
) -> None:
	"""Enroll a Forms Pro submission through the record the form wrote.

	Subscribed to Forms Pro's ``fp_form_submitted`` hook, which fires once the
	target record is persisted and linked back onto the submission.

	The enrolled record is the form's own target, so a Customer form reaches
	Customer workflows and a Lead form reaches Lead workflows with no further
	configuration: the engine already selects event workflows by
	``primary_doctype``. A "Collect Submission Only" form writes no target, so
	the submission itself is the record and a workflow on FP Form Submission
	picks it up.

	The submission name is carried in the payload so later steps can read the
	raw answers and tracking data off the row, including answers the form never
	mapped onto the target record.
	"""
	if not submission:
		return
	record_doctype = str(target_doctype or "").strip()
	record_name = str(target_name or "").strip()
	if not (record_doctype and record_name):
		record_doctype, record_name = "FP Form Submission", str(submission)
	tracking = metadata if isinstance(metadata, dict) else {}
	payload = {
		# One submission is one occurrence. A retried dispatch of the same
		# submission must not enroll the record twice.
		"event_id": f"fp-form:{submission}",
		"form_source": "Forms Pro",
		"form": str(form or ""),
		"submission": str(submission),
		"route": str(route or ""),
		"operation": str(operation or ""),
		"utm_source": str(tracking.get("utm_source") or ""),
		"utm_medium": str(tracking.get("utm_medium") or ""),
		"utm_campaign": str(tracking.get("utm_campaign") or ""),
		"gclid": str(tracking.get("gclid") or ""),
	}
	_signal("crm.form.submitted", record_doctype, record_name, payload, payload["event_id"])


def guard_form_deletion(doc, method=None) -> None:
	"""Refuse to delete a Forms Pro form an active workflow still triggers on.

	An event filter lives inside the published graph, not in a Link field, so
	Frappe's own link integrity cannot see it. Without this guard, deleting a
	form leaves every workflow pinned to it ACTIVE and enrolling nobody, with
	nothing in the UI to say why. Refusing the delete keeps that breakage in
	front of the person causing it.
	"""
	if doc.doctype != "Form":
		return
	try:
		blocking = sorted(_workflows_filtering_on_form(doc.name))
	except Exception:
		# A fault in this guard must not make forms undeletable.
		frappe.log_error(title="Workflow form-deletion guard failed", message=frappe.get_traceback())
		return
	if not blocking:
		return
	frappe.throw(
		_("{0} still triggers on this form: {1}. Remove the form filter from each workflow first.").format(
			_("A published workflow") if len(blocking) == 1 else _("Published workflows"),
			", ".join(blocking),
		),
		title=_("Form is in use by automation"),
	)


def guard_form_target_change(doc, method=None) -> None:
	"""Keep a pinned form pointing at the DocType its workflows expect.

	Repointing a form is the same silent breakage as deleting it: the workflow
	keeps running, the form keeps collecting, and the two stop meeting. Blocking
	the change is kinder than letting it publish and fail quietly.
	"""
	if doc.doctype != "Form":
		return
	previous = doc.get_doc_before_save()
	if not previous:
		return
	def emitted_doctype(form):
		return (
			"FP Form Submission"
			if form.get("record_strategy") == "Collect Submission Only"
			else form.get("target_doctype")
		)
	if emitted_doctype(previous) == emitted_doctype(doc):
		return
	try:
		blocking = sorted(_workflows_filtering_on_form(doc.name))
	except Exception:
		frappe.log_error(title="Workflow form-target guard failed", message=frappe.get_traceback())
		return
	if not blocking:
		return
	frappe.throw(
		_(
			"This form is used by active workflows: {0}. Remove their form filters before changing its target DocType or record strategy."
		).format(", ".join(blocking)),
		title=_("Form is in use by automation"),
	)


def _workflows_filtering_on_form(form_name: str) -> set[str]:
	"""Titles of active workflows whose published graph pins this exact form."""
	versions = frappe.get_all(
		"Automation Workflow Version",
		filters={
			"name": ("in", frappe.get_all("Automation Workflow", filters={"status": "ACTIVE"}, pluck="active_version")),
			"graph_json": ("like", f"%{form_name}%"),
		},
		fields=["name", "workflow", "graph_json"],
	)
	matched = set()
	for version in versions:
		# The LIKE only narrows the scan. A hash-like form id can appear
		# anywhere in the payload, so confirm it is really a form filter.
		if not _graph_pins_form(frappe.parse_json(version.graph_json or "{}"), form_name):
			continue
		matched.add(frappe.db.get_value("Automation Workflow", version.workflow, "title") or version.workflow)
	return matched


def _graph_pins_form(graph: dict, form_name: str) -> bool:
	from .schema import condition_predicates, event_trigger_entries

	for node in graph.get("nodes") or []:
		if not isinstance(node, dict):
			continue
		config = node.get("config")
		if not isinstance(config, dict):
			continue
		filters = [config.get("event_filter")]
		try:
			filters.extend(entry.get("event_filter") for entry in event_trigger_entries(config, node.get("type_version") or 1))
		except Exception:
			pass
		for entry in config.get("triggers") or []:
			if isinstance(entry, dict) and isinstance(entry.get("config"), dict):
				filters.append(entry["config"].get("event_filter"))
		for expression in filters:
			for predicate in condition_predicates(expression):
				if str(predicate.get("field")) != "form":
					continue
				operator, value = predicate.get("operator"), predicate.get("value")
				if (operator == "eq" and value == form_name) or (
					operator == "in" and isinstance(value, list) and form_name in value
				):
					return True
	return False


def capture_communication_event(doc, method=None) -> None:
	"""Normalize inbound replies and provider-updated email delivery statuses."""
	if method == "after_insert":
		_prepare_outbound_communication_tracking(doc)
	if doc.doctype != "Communication":
		return
	if doc.get("sent_or_received") == "Received" and _capture_delivery_report(doc):
		return
	if not doc.get("reference_doctype") or not doc.get("reference_name"):
		return
	previous = doc.get_doc_before_save()
	if (
		doc.get("sent_or_received") == "Received"
		and not (previous and previous.get("sent_or_received") == "Received")
		and not _is_auto_reply(doc.get("subject"))
	):
		payload = {
			"event_id": f"communication:{doc.name}:received",
			"communication": doc.name,
			"communication_medium": doc.get("communication_medium"),
			"sender": doc.get("sender"),
		}
		_signal("communication.responded", doc.get("reference_doctype"), doc.get("reference_name"), payload, payload["event_id"])
	delivery_status = str(doc.get("delivery_status") or "")
	topic = EMAIL_DELIVERY_TOPICS.get(delivery_status)
	if not topic:
		return
	if previous and previous.get("delivery_status") == delivery_status:
		return
	email_queue = frappe.db.get_value("Email Queue", {"communication": doc.name}, "name")
	payload = {
		"event_id": f"communication:{doc.name}:delivery:{delivery_status}",
		"communication": doc.name,
		"email_queue": email_queue,
		"email_template": doc.get("email_template"),
		"email_id": doc.get("message_id") or doc.name,
		"email_type": doc.get("subject"),
		"sender": doc.get("sender"),
	}
	_signal(topic, doc.get("reference_doctype"), doc.get("reference_name"), payload, payload["event_id"])


def _delivery_report_status(doc) -> str | None:
	"""Classify provider-generated delivery reports without treating them as replies."""
	sender = str(doc.get("sender") or "").strip().lower()
	subject = str(doc.get("subject") or "").strip().lower()
	if not any(marker in sender for marker in _DELIVERY_REPORT_SENDERS):
		return None
	if any(marker in subject for marker in _SOFT_BOUNCE_SUBJECTS):
		return "Soft-Bounced"
	if any(marker in subject for marker in _HARD_BOUNCE_SUBJECTS):
		return "Bounced"
	return None


def _capture_delivery_report(doc) -> bool:
	"""Apply an inbound DSN to its exact outbound Communication and emit once.

	Frappe imports Gmail/SMTP delivery reports as received Communications. On
	this site their ``in_reply_to`` value is the original Communication name.
	Only that exact correlation (or an exact Message-ID fallback) is accepted;
	the enrolled record is never guessed from an email address.
	"""
	delivery_status = _delivery_report_status(doc)
	if not delivery_status:
		return False
	correlation = str(doc.get("in_reply_to") or "").strip().strip("<>")
	if not correlation:
		return True
	fields = [
		"name",
		"sent_or_received",
		"reference_doctype",
		"reference_name",
		"delivery_status",
		"message_id",
		"subject",
		"sender",
		"email_template",
	]
	outbound = frappe.db.get_value("Communication", correlation, fields, as_dict=True)
	if not outbound:
		outbound = frappe.db.get_value(
			"Communication",
			{"message_id": ["in", [correlation, f"<{correlation}>"]]},
			fields,
			as_dict=True,
		)
	if not outbound or outbound.sent_or_received != "Sent":
		return True
	if outbound.delivery_status == delivery_status:
		return True

	# db_set, not frappe.db.set_value: it runs on_change, where other apps keep
	# bounce counts and suppressions in step with the delivery status.
	frappe.get_doc("Communication", outbound.name).db_set(
		"delivery_status", delivery_status, update_modified=False
	)
	email_queue = frappe.db.get_value("Email Queue", {"communication": outbound.name}, "name")
	payload = {
		"event_id": f"communication:{outbound.name}:delivery:{delivery_status}",
		"communication": outbound.name,
		"delivery_report": doc.name,
		"email_queue": email_queue,
		"email_template": outbound.email_template,
		"email_id": outbound.message_id or outbound.name,
		"email_type": outbound.subject,
		"sender": outbound.sender,
	}
	_signal(
		EMAIL_DELIVERY_TOPICS[delivery_status],
		outbound.reference_doctype,
		outbound.reference_name,
		payload,
		payload["event_id"],
	)
	return True


def _prepare_outbound_communication_tracking(doc) -> None:
	"""Track links in ordinary Frappe emails as well as workflow email actions.

	Frappe creates and inserts the Communication before ``Communication.send_email``
	builds its Email Queue row. Updating both this in-memory document and the stored
	content here therefore makes the signed links authoritative for the actual MIME
	body without overriding Frappe's email API or guessing a related CRM record.
	"""
	if (
		doc.doctype != "Communication"
		or doc.get("communication_medium") != "Email"
		or doc.get("sent_or_received") != "Sent"
		or not doc.get("reference_doctype")
		or not doc.get("reference_name")
	):
		return
	from .tracking import decorate_workflow_email_links, ensure_workflow_open_tracking

	original = str(doc.get("content") or "")
	content, _tracked = decorate_workflow_email_links(original, doc.name)
	# A visual Email Template is sent with raw_html=True. Frappe intentionally
	# skips its standard footer in that mode, so the Communication hook must put
	# the recipient-specific pixel placeholder into manually composed visual
	# emails as well as the workflow action path.
	if doc.get("email_template") and bool(
		frappe.get_cached_value("Email Template", doc.get("email_template"), "use_html")
	):
		content = ensure_workflow_open_tracking(content)
	if content == original:
		return
	doc.content = content
	frappe.db.set_value("Communication", doc.name, "content", content, update_modified=False)


def capture_email_tracking_event(doc, method=None) -> None:
	"""Bridge installed Reach/outreach tracking rows into workflow events."""
	if doc.doctype != "Email Tracking Event":
		return
	topic = TRACKING_EVENT_TOPICS.get(str(doc.get("event_type") or ""))
	if not topic:
		return
	# The signed FinbyzReach preference adapter emits the authoritative
	# topic-aware event after it has compared the saved preferences. The generic
	# tracking row is evidence for campaign history, not a second workflow event.
	if topic == "email.unsubscribed" and doc.get("marketing_campaign_recipient"):
		return
	communication_name = str(doc.get("communication") or "").strip()
	communication = (
		frappe.db.get_value(
			"Communication",
			communication_name,
			[
				"reference_doctype",
				"reference_name",
				"subject",
				"sender",
				"message_id",
				"email_template",
			],
			as_dict=True,
		)
		if communication_name
		else None
	)
	record_doctype = communication.reference_doctype if communication else None
	record_name = communication.reference_name if communication else None
	if not record_name and doc.get("lead"):
		record_doctype, record_name = "Lead", doc.get("lead")
	if not record_name and doc.get("contact"):
		record_doctype, record_name = "Contact", doc.get("contact")
	if not record_doctype or not record_name:
		return
	email_queue = (
		frappe.db.get_value("Email Queue", {"communication": communication_name}, "name")
		if communication_name
		else None
	)
	event_label = str(doc.get("event_type") or "")
	payload = {
		"event_id": f"communication:{communication_name}:delivery:{event_label}"
		if communication_name
		else f"email-tracking:{doc.name}",
		"tracking_event": doc.name,
		"communication": communication_name or None,
		"email_queue": email_queue,
		"email_template": communication.get("email_template") if communication else None,
		"email_id": communication.message_id if communication else doc.name,
		"email_type": communication.subject if communication else None,
		"sender": communication.sender if communication else None,
		"link_url": doc.get("url"),
	}
	_signal(topic, record_doctype, record_name, payload, payload["event_id"])


def capture_email_unsubscribe(doc, method=None) -> None:
	if doc.doctype != "Email Unsubscribe" or not doc.get("reference_doctype") or not doc.get("reference_name"):
		return
	payload = {
		"event_id": f"email-unsubscribe:{doc.name}",
		"email_id": doc.get("email"),
		"email_type": "global" if cint(doc.get("global_unsubscribe")) else "record",
	}
	_signal("email.unsubscribed", doc.get("reference_doctype"), doc.get("reference_name"), payload, payload["event_id"])


def capture_subscription_unsubscribe(doc, method=None) -> None:
	"""WF-48: a mailing-type unsubscribe ends runs whose workflow exits on that type, right away."""
	if doc.get("status") != "Unsubscribed" or not doc.get("email") or not doc.get("subscription_topic"):
		return
	before = doc.get_doc_before_save()
	if before and before.get("status") == "Unsubscribed":
		return
	frappe.enqueue(
		"finbyzai.workflow_builder.engine.end_runs_for_unsubscribe",
		email=doc.email,
		topic=doc.subscription_topic,
		queue="short",
		enqueue_after_commit=True,
	)


@frappe.whitelist(allow_guest=True, methods=["GET"])
def unsubscribe_workflow_email(doctype: str, name: str, email: str) -> None:
	"""Globally opt out a non-Lead workflow recipient and retain exact record identity.

	Frappe's signed unsubscribe URL supplies the originating DocType, record and
	recipient. Keeping that reference on the global Email Unsubscribe row lets the
	doc_event hook emit one exact workflow event without guessing relationships
	from an email address.
	"""
	from frappe.utils.verified_command import verify_request

	if not frappe.in_test and not verify_request():
		return
	record_doctype = str(doctype or "").strip()
	record_name = str(name or "").strip()
	recipient = str(email or "").strip().lower()
	if record_doctype == "Lead":
		frappe.throw(_("Lead workflow emails use Lead-specific unsubscribe handling."), frappe.ValidationError)
	if not record_doctype or not record_name or not frappe.db.exists(record_doctype, record_name):
		frappe.throw(_("The email reference is no longer available."), frappe.DoesNotExistError)
	if not validate_email_address(recipient, throw=False):
		frappe.throw(_("The unsubscribe email address is invalid."), frappe.ValidationError)

	try:
		frappe.get_doc(
			{
				"doctype": "Email Unsubscribe",
				"email": recipient,
				"reference_doctype": record_doctype,
				"reference_name": record_name,
				"global_unsubscribe": 1,
			}
		).insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		frappe.db.rollback()
	else:
		frappe.db.commit()

	frappe.respond_as_web_page(
		_("Unsubscribed"),
		_("Global email unsubscribe saved for {0}.").format(recipient),
		indicator_color="green",
	)


def _reach_unsubscribe_topic_rows(lead_name: str | None) -> dict[str, str]:
	"""Return topic -> child-row identity without depending on Reach internals."""
	if not lead_name or not frappe.db.table_exists("Unsubscribe Topic Multi Select"):
		return {}
	return {
		str(row.subscription_topic): str(row.name)
		for row in frappe.get_all(
			"Unsubscribe Topic Multi Select",
			filters={
				"parent": lead_name,
				"parenttype": "Lead",
				"parentfield": "custom_unsubscribe_topics",
			},
			fields=["name", "subscription_topic"],
			limit_page_length=0,
		)
		if row.subscription_topic
	}


@frappe.whitelist(allow_guest=True, methods=["POST"])
def update_reach_subscription_preferences(*args, **kwargs):
	"""Keep Reach authoritative and emit only newly saved topic opt-outs."""
	try:
		from finbyzreach.email_marketing import update_subscription_preferences
	except ImportError:
		frappe.throw("Finbyz Reach is not installed.", frappe.ValidationError)

	campaign_recipient = kwargs.get("campaign_recipient") or (args[0] if args else None)
	email = kwargs.get("email") or (args[1] if len(args) > 1 else None)
	lead_name = (
		frappe.db.get_value("Email Campaign", campaign_recipient, "recipient")
		if campaign_recipient
		else None
	)
	before = _reach_unsubscribe_topic_rows(lead_name)
	result = update_subscription_preferences(*args, **kwargs)
	after = _reach_unsubscribe_topic_rows(lead_name)
	for topic in sorted(set(after) - set(before)):
		row_name = after[topic]
		payload = {
			"event_id": f"reach-topic-unsubscribe:{row_name}",
			"email_id": email,
			"email_type": "topic",
			"subscription_topic": topic,
		}
		_signal("email.unsubscribed", "Lead", lead_name, payload, payload["event_id"])
	return result


def _active_abandoned_cart_thresholds() -> list[int]:
	"""Return every published idle threshold while retaining the legacy default."""
	thresholds = {ABANDONED_CART_DEFAULT_HOURS}
	rows = frappe.get_all(
		"Automation Trigger Subscription",
		filters={"primary_doctype": "Customer", "event_type": "EVENT", "active": 1},
		fields=["config_json"],
		limit_page_length=0,
	)
	for row in rows:
		try:
			config = json.loads(row.config_json or "{}")
		except (TypeError, ValueError):
			continue
		if not isinstance(config, dict):
			continue
		entries = event_trigger_entries(config, 2 if isinstance(config.get("events"), list) else 1)
		for entry in entries:
			if str(entry.get("event_topic") or "") != "commerce.order.abandoned":
				continue
			try:
				thresholds.add(abandoned_cart_threshold_hours(entry))
			except AutomationError:
				# Published validation prevents this for new versions. Ignore malformed
				# legacy rows here so one bad subscription cannot stop the scheduler.
				continue
	return sorted(thresholds)


def capture_abandoned_shopping_carts() -> int:
	"""Emit Customer Portal carts at each active workflow's configured idle threshold."""
	if not _runtime_ready() or not frappe.db.table_exists("Quotation"):
		return 0
	emitted = 0
	page_size = 500
	for threshold_hours in _active_abandoned_cart_thresholds():
		cutoff = add_to_date(now_datetime(), hours=-threshold_hours)
		window_start = add_to_date(cutoff, hours=-24)
		start = 0
		while True:
			rows = frappe.get_all(
				"Quotation",
				# Keep a bounded recovery window so a short scheduler outage does not
				# lose the transition, while old historical carts are never replayed.
				filters={
					"docstatus": 0,
					"order_type": "Shopping Cart",
					"quotation_to": "Customer",
					"modified": ["between", [window_start, cutoff]],
				},
				fields=["name", "quotation_to", "party_name", "contact_person", "modified", "grand_total", "currency", "total_qty"],
				order_by="modified desc, name desc",
				start=start,
				limit=page_size,
			)
			cart_names = [row.name for row in rows if row.quotation_to == "Customer" and row.party_name]
			items_by_cart = {}
			if cart_names:
				for item in frappe.get_all("Quotation Item", filters={"parent": ["in", cart_names], "parenttype": "Quotation", "parentfield": "items"}, fields=["parent", "item_code", "qty"], limit_page_length=0):
					items_by_cart.setdefault(item.get("parent"), []).append(item)
			for row in rows:
				if frappe.db.exists("Sales Order Item", {"prevdoc_docname": row.name}):
					continue
				legacy_default = threshold_hours == ABANDONED_CART_DEFAULT_HOURS
				payload = {
					"event_id": f"shopping-cart:{row.name}:abandoned" if legacy_default else f"shopping-cart:{row.name}:abandoned:{threshold_hours}h",
					**order_values(frappe._dict(row, items=items_by_cart.get(row.name, []))),
					"store_id": "ERPNext Shopping Cart",
					"cart_id": row.name,
					"abandoned_after_hours": threshold_hours,
				}
				# The installed Customer Portal resolves carts through a Customer.
				# Never guess a Lead/Contact relationship from an ERP quotation.
				if row.quotation_to == "Customer" and row.party_name:
					_signal("commerce.order.abandoned", "Customer", row.party_name, payload, payload["event_id"])
					emitted += 1
			if len(rows) < page_size:
				break
			start += page_size
	return emitted
