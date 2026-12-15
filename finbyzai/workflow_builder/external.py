from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import re
import socket
import ssl
from collections.abc import Callable
from email import policy
from email.parser import Parser
from typing import Any
from urllib.parse import urlsplit

import certifi
import frappe
import requests
import urllib3
from frappe import _
from frappe.utils import add_to_date, cint, flt, get_datetime, getdate, now_datetime, validate_email_address

from finbyzai.hub.channels import consent, outbox

from .configuration import external_actions_enabled
from .emailing import resolve_email_content
from .errors import AutomationError, AutomationTransientError
from .schema import resolve_value
from .tracking import decorate_workflow_email_links, ensure_workflow_open_tracking


MAX_WEBHOOK_RESPONSE_BYTES = 1024 * 1024
SendClaim = Callable[[dict[str, Any]], str]


def _outbox_key(effect_key: str | None, channel: str, recipient: str) -> str:
	"""One Channel Outbox row per workflow step and recipient, so a retried step finds its
	row again. Without an effect key (a test send) every call is its own send."""
	if not effect_key:
		return frappe.generate_hash(length=32)
	return hashlib.sha256(f"workflow:{effect_key}:{channel}:{recipient}".encode()).hexdigest()


def _outbox_status(exc: Exception) -> str:
	if isinstance(exc, AutomationUnknownCommitError):
		return "Ambiguous"
	if isinstance(exc, AutomationTransientError):
		return "Retry"
	return "Failed"


def _outbox_send(run, *, channel: str, recipient: str, effect_key: str | None, record, transmit, test_send: bool):
	"""Send through the hub outbox. A test send goes to the tester, so the record's consent
	rows and the workflow's Suppression Rules do not apply to it."""
	try:
		return outbox.deliver(
			_outbox_key(effect_key, channel, recipient),
			transmit,
			channel=channel,
			contacts=[] if test_send else [(run.record_doctype, run.record_name)],
			purpose="workflow",
			recipient=recipient,
			reference=(run.record_doctype, run.record_name),
			source=("Automation Run", run.name) if getattr(run, "name", None) else None,
			workflow=None if test_send else getattr(run, "workflow", None),
			record=record,
			classify=_outbox_status,
		)
	except outbox.OutboxRefused as refused:
		if refused.status == "Ambiguous":
			raise AutomationUnknownCommitError(refused.reason) from None
		raise


class AutomationUnknownCommitError(AutomationError):
	code = "WF_UNKNOWN_COMMIT"
	http_status_code = 409


class AutomationSendRefusedError(AutomationError):
	"""The transport explicitly refused this request."""


def transport_readiness() -> dict:
	"""Report configuration readiness without sending or exposing credentials.

	A configured provider is not claimed as live-verified. Delivery verification
	must run through a controlled UAT workflow so consent, queueing, idempotency,
	provider responses, and observability are exercised together.
	"""
	outgoing_accounts = frappe.get_all(
		"Email Account",
		filters={"enable_outgoing": 1},
		fields=["name", "default_outgoing"],
		limit_page_length=0,
	)
	email_configured = bool(outgoing_accounts)
	sms_hook = bool(frappe.get_hooks("send_sms"))
	sms_settings = frappe.get_single("SMS Settings")
	sms_configured = sms_hook or bool(
		sms_settings.sms_gateway_url and sms_settings.message_parameter and sms_settings.receiver_parameter
	)
	webhook_secrets = frappe.get_all(
		"Automation Integration Secret",
		filters={"enabled": 1, "allowed_hosts": ["is", "set"]},
		fields=["name"],
		limit_page_length=0,
	)
	webhook_configured = bool(webhook_secrets)
	return {
		"email": {
			"configured": email_configured,
			"provider_count": len(outgoing_accounts),
			"live_verified": False,
			"message": _("Outgoing email is configured; verify one queued delivery in UAT.")
			if email_configured
			else _("Configure an enabled outgoing Email Account."),
		},
		"sms": {
			"configured": sms_configured,
			"provider_count": 1 if sms_configured else 0,
			"live_verified": False,
			"message": _("An SMS provider is configured; verify one accepted submission in UAT.")
			if sms_configured
			else _("Configure Frappe SMS Settings or a send_sms hook."),
		},
		"webhook": {
			"configured": webhook_configured,
			"provider_count": len(webhook_secrets),
			"live_verified": False,
			"message": _("An enabled allowlisted webhook secret exists; verify one controlled 2xx request in UAT.")
			if webhook_configured
			else _("Create an enabled integration secret with at least one exact allowed hostname."),
		},
	}


def _resolve_tree(value: Any, *, record, outputs: dict[str, Any]) -> Any:
	if isinstance(value, dict) and value.get("kind") in {"literal", "record_field", "node_output"}:
		return resolve_value(value, record=record, outputs=outputs)
	if isinstance(value, dict):
		return {str(key): _resolve_tree(item, record=record, outputs=outputs) for key, item in value.items()}
	if isinstance(value, list):
		return [_resolve_tree(item, record=record, outputs=outputs) for item in value]
	return value


def _require_consent(run, *, channel: str, purpose: str, recipient: str | None, required: bool) -> None:
	"""Stop the step when the hub's one consent check says no (STOP, an opt-out or, when
	`required`, no current grant). Email and SMS are checked again, with the workflow's
	Suppression Rules, by the outbox right before the send."""
	if not frappe.db.table_exists("Automation Consent Record"):
		if required:
			raise AutomationError(_("Consent storage is unavailable."))
		return
	decision = consent.can_send(
		[(run.record_doctype, run.record_name)],
		channel,
		purpose,
		recipient=recipient or None,
		require_grant=required,
	)
	if decision.allowed:
		return
	if decision.code == "no_grant":
		raise AutomationError(_("No current consent grant exists for this external action."))
	raise AutomationError(_("The recipient is suppressed for this channel and purpose."))


def _native_email_recipient_exclusion(run, recipient: str) -> str | None:
	"""Apply Frappe and CRM-wide opt-outs before an email is queued.

	This check deliberately lives in FinbyzAI.  Finbyz Reach owns campaign-topic
	preferences, while global/reference Email Unsubscribe rows and the standard
	Lead/Contact opt-out fields remain authoritative for every workflow email.
	"""
	email = str(recipient or "").strip().lower()
	if frappe.db.exists("Email Unsubscribe", {"email": email, "global_unsubscribe": 1}):
		return str(_("Globally unsubscribed"))
	if frappe.db.exists(
		"Email Unsubscribe",
		{
			"email": email,
			"reference_doctype": run.record_doctype,
			"reference_name": run.record_name,
		},
	):
		return str(_("Unsubscribed from this record"))

	leads = frappe.get_all(
		"Lead",
		filters={"email_id": email},
		fields=["disabled", "unsubscribed", "status"],
		limit_page_length=0,
	) if frappe.db.table_exists("Lead") else []
	if any(cint(row.disabled) for row in leads):
		return str(_("Lead disabled"))
	if any(cint(row.unsubscribed) for row in leads):
		return str(_("Lead unsubscribed"))
	if any(row.status == "Do Not Contact" for row in leads):
		return str(_("Do Not Contact"))

	contact_names = frappe.get_all(
		"Contact Email",
		filters={"email_id": email},
		pluck="parent",
		limit_page_length=0,
	) if frappe.db.table_exists("Contact Email") else []
	if contact_names and frappe.db.exists(
		"Contact", {"name": ["in", list(set(contact_names))], "unsubscribed": 1}
	):
		return str(_("Contact unsubscribed"))
	return None


def _reach_recipient_exclusion(recipient: str, subscription_topic: str | None = None, *, require_confirmed: bool = False) -> str | None:
	"""Normal sends need real consent; explicit previews retain the reviewer exemption."""
	if "finbyzreach" not in frappe.get_installed_apps():
		return None
	if require_confirmed:
		from finbyzreach.consent import consent_exclusion
		reason = consent_exclusion(recipient, subscription_topic)
		if reason:
			return str(reason)
	# Also enforce address/record opt-outs, including for reviewer previews.
	checker = frappe.get_attr("finbyzreach.email_marketing.test_recipient_exclusion")
	return checker(recipient, subscription_topic or None)


def _create_outbound_communication(
	run,
	*,
	sender: str,
	recipient: str,
	subject: str,
	message: str,
	email_template: str | None,
) -> str:
	"""Create the standard Frappe timeline record for a workflow email.

	Email Queue references alone are not rendered by either Frappe's native
	timeline or the installed CRM activity workspace. Frappe's own Notification
	implementation creates an Automated Message Communication first and passes
	its name into ``sendmail``; workflow email must preserve the same invariant.
	"""
	from frappe.core.doctype.communication.email import _make as make_communication

	result = make_communication(
		doctype=run.record_doctype,
		name=run.record_name,
		content=message,
		subject=subject,
		sender=sender or None,
		recipients=[recipient],
		communication_medium="Email",
		send_email=False,
		email_template=email_template or None,
		communication_type="Automated Message",
		add_signature=False,
	)
	communication_name = str((result or {}).get("name") or "")
	if not communication_name:
		raise AutomationError(_("Frappe did not create an outbound Communication record."))

	# Store the same outgoing account resolution Frappe uses for manually sent
	# and Notification emails. Delivery status is then maintained by Email Queue.
	frappe.get_doc("Communication", communication_name).get_outgoing_email_account()
	return communication_name


def repair_email_queue_communication(queue_name: str) -> str | None:
	"""Attach a missing Communication to one legacy workflow Email Queue row.

	The exact sent MIME body is used, so this is a historical data repair rather
	than a newly rendered template or a second email delivery. Existing valid
	Communication links are returned unchanged, making the operation idempotent.
	"""
	if not queue_name or not frappe.db.exists("Email Queue", queue_name):
		return None
	queue = frappe.get_doc("Email Queue", queue_name)
	if queue.communication and frappe.db.exists("Communication", queue.communication):
		return str(queue.communication)
	if not queue.reference_doctype or not queue.reference_name:
		return None
	if not frappe.db.exists(queue.reference_doctype, queue.reference_name):
		return None

	mail = Parser(policy=policy.default).parsestr(str(queue.message or ""))
	body = mail.get_body(preferencelist=("html", "plain")) if mail.is_multipart() else mail
	content = str(body.get_content() if body else "") or str(queue.message or "")
	subject = str(mail.get("Subject") or _("Workflow email"))
	recipients = [str(row.recipient or "").strip() for row in queue.recipients if row.recipient]
	if not recipients:
		return None

	communication_name = _create_outbound_communication(
		frappe._dict(record_doctype=queue.reference_doctype, record_name=queue.reference_name),
		sender=str(queue.sender or ""),
		recipient=recipients[0],
		subject=subject,
		message=content,
		email_template=None,
	)
	delivery_status = {
		"Not Sent": "Sending",
		"Sending": "Sending",
		"Sent": "Sent",
		"Partially Sent": "Sent",
		"Error": "Error",
	}.get(str(queue.status or ""), "")
	frappe.db.set_value(
		"Communication",
		communication_name,
		{
			"communication_date": queue.creation,
			"creation": queue.creation,
			"owner": queue.owner,
			"message_id": queue.message_id,
			"email_account": queue.email_account,
			"delivery_status": delivery_status,
		},
		update_modified=False,
	)
	frappe.db.set_value(
		"Email Queue",
		queue.name,
		"communication",
		communication_name,
		update_modified=False,
	)
	return communication_name


def _email_link_language(content: dict, record) -> str:
	"""Language for the unsubscribe and preference-center links of one workflow email."""
	template = content.get("email_template")
	if template and frappe.db.has_column("Email Template", "custom_language"):
		language = frappe.db.get_value("Email Template", template, "custom_language")
		if language:
			return language
	return record.get("language") or "de"


def _sender_address(sender_name: str, sender_email: str) -> str:
	"""The From address of a workflow email. A sender name without an address is shown on the
	default outgoing Email Account's address instead of being dropped (WF-30)."""
	if sender_name and not sender_email:
		from frappe.email.doctype.email_account.email_account import EmailAccount

		account = EmailAccount.find_outgoing()
		sender_email = str(account.email_id or "").strip() if account else ""
	return f"{sender_name} <{sender_email}>" if sender_email and sender_name else sender_email


def queue_email(run, config: dict, *, record, outputs: dict[str, Any], workflow_settings: dict | None = None, test_recipient: str | None = None, claim_send: SendClaim | None = None, effect_key: str | None = None) -> dict:
	"""Queue one workflow email. With test_recipient (WF-08) the message goes to that address only,
	the subject starts with [TEST], and no Communication is written to the record's timeline.
	The recipient checks still run, so a suppressed test address is not mailed."""
	if not external_actions_enabled():
		raise AutomationError(_("External workflow actions are disabled in Automation Settings."))
	recipient = str(test_recipient or _resolve_tree(config.get("recipient"), record=record, outputs=outputs) or "").strip()
	if not validate_email_address(recipient, throw=False):
		raise AutomationError(_("Email action resolved to an invalid recipient."))
	content = resolve_email_content(
		config, record=record, outputs=outputs, primary_doctype=run.record_doctype
	)
	subject = content["subject"]
	message = content["message"]
	if not subject or not message:
		raise AutomationError(_("Email subject and message are required."))
	if test_recipient:
		subject = f"[TEST] {subject}"
	communication = (workflow_settings or {}).get("communication") or {}
	# WF-30: the sender belongs to the email. What the email sets wins; the step and then the workflow
	# defaults only fill what the email leaves empty, and Frappe's default outgoing account is the last resort.
	own = content.get("sender") or {}
	sender_email = str(own.get("email") or config.get("sender_email") or communication.get("default_sender_email") or "").strip()
	sender_name = str(own.get("name") or config.get("sender_name") or communication.get("default_sender_name") or "").strip()
	if sender_email and not frappe.db.exists(
		"Email Account", {"email_id": sender_email, "enable_outgoing": 1}
	):
		raise AutomationError(_("Choose the address of an enabled outgoing Email Account."))
	sender = _sender_address(sender_name, sender_email)
	reply_to = str(own.get("reply_to") or config.get("reply_to") or "").strip()
	if reply_to and not validate_email_address(reply_to, throw=False):
		raise AutomationError(_("Email Reply-To address is invalid."))
	# Resolve one email type from the reusable template (or the inline send step).
	# Keep the pre-migration path until the shared policy schema is installed.
	reach_installed = "finbyzreach" in frappe.get_installed_apps()
	policy_enabled = False
	policy = None
	if reach_installed:
		from finbyzreach.consent import policy_ready, email_policy
		policy_enabled = policy_ready()
	if policy_enabled:
		template_type = str(content.get("email_type") or "").strip()
		configured_type = str(config.get("subscription_topic") or "").strip()
		if template_type and configured_type and template_type != configured_type:
			raise AutomationError(_("This email is of type {0}, but the step sends it as {1}. Choose {0} as the email type of the step, or pick another email.").format(template_type, configured_type))
		subscription_topic = template_type or configured_type
		policy = email_policy(subscription_topic)
		suppression_reason = _reach_recipient_exclusion(
			recipient, subscription_topic, require_confirmed=not bool(test_recipient)
		)
		if not suppression_reason and subscription_topic != "Transactional":
			suppression_reason = _native_email_recipient_exclusion(run, recipient)
	else:
		subscription_topic = str(config.get("subscription_topic") or "").strip() if run.record_doctype == "Lead" else ""
		if subscription_topic:
			if not reach_installed:
				raise AutomationError(_("Finbyz Reach is required for topic-based email preferences."))
			if not frappe.db.exists("Subscription Topic", {"name": subscription_topic, "disabled": 0}):
				raise AutomationError(_("Choose an enabled Subscription Topic."))
		suppression_reason = _native_email_recipient_exclusion(run, recipient)
		if not suppression_reason and subscription_topic:
			suppression_reason = _reach_recipient_exclusion(recipient, subscription_topic)
	if suppression_reason:
		return {
			"email_queue": None,
			"communication": None,
			"recipient": recipient,
			"sender": sender or None,
			"reply_to": reply_to or None,
			"email_template": content.get("email_template"),
			"content_hash": content.get("content_hash"),
			"subscription_topic": subscription_topic or None,
			"suppressed": True,
			"suppression_reason": str(suppression_reason),
		}
	consent_urls = None
	if policy_enabled:
		from finbyzreach.subscription_preferences import address_urls
		from finbyzreach.consent import UNSUBSCRIBE_MISSING
		# CS-05: the unsubscribe and preference-center links open in the language of the email,
		# not of the person. A quick email has no language of its own, so the person's is used.
		language = _email_link_language(content, record)
		consent_urls = address_urls(recipient, subscription_topic, language=language)
		if content.get("content_mode") == "template":
			# EM-11: render the template again with this recipient's links. Rendered
			# without them, its own Unsubscribe block pointed nowhere ("#").
			content = resolve_email_content(
				config,
				record=record,
				outputs=outputs,
				primary_doctype=run.record_doctype,
				extra_context=consent_urls,
			)
			message = content["message"]
		# EM-11: the system adds no links of its own. A marketing email without its own
		# Unsubscribe link is not sent, as in the Email Campaign Studio.
		# The template may HTML-escape the link ("&" as "&amp;"), so look for both spellings.
		unsubscribe_url = str(consent_urls.get("unsubscribe_url") or "")
		has_own_link = bool(unsubscribe_url) and (
			unsubscribe_url in message or frappe.utils.escape_html(unsubscribe_url) in message
		)
		if subscription_topic != "Transactional" and not has_own_link:
			# Not sent, but the run goes on: failing it here turned every already
			# published workflow with such an email into a FAILED run. The skip is
			# visible in the step output and as an incident for the operator.
			reason = str(_(UNSUBSCRIBE_MISSING))
			from .observability import record_incident

			record_incident(
				source_type="RUN", source_name=run.name, workflow=run.workflow, run=run.name,
				error_code="UNSUBSCRIBE_MISSING", message=reason,
			)
			return {
				"email_queue": None,
				"communication": None,
				"recipient": recipient,
				"sender": sender or None,
				"reply_to": reply_to or None,
				"email_template": content.get("email_template"),
				"content_hash": content.get("content_hash"),
				"subscription_topic": subscription_topic or None,
				"suppressed": True,
				"suppression_reason": reason,
			}
	def transmit():
		# Keep Communication and Email Queue atomic. Without the Communication link,
		# a successfully delivered workflow email disappears from the record activity
		# timeline; without the savepoint, a queueing failure could leave a false
		# timeline entry behind.
		if claim_send:
			claim_send({
				"recipient": recipient, "sender": sender, "reply_to": reply_to,
				"subject": subject, "message": message, "raw_html": bool(content["raw_html"]),
				"subscription_topic": subscription_topic,
			})
		savepoint = "automation_workflow_email"
		frappe.db.savepoint(savepoint)
		try:
			if test_recipient:
				communication_name, delivery_message = None, message
			else:
				communication_name = _create_outbound_communication(
					run,
					sender=sender,
					recipient=recipient,
					subject=subject,
					message=message,
					email_template=content.get("email_template"),
				)
				delivery_message, tracked_link_count = decorate_workflow_email_links(
					message,
					communication_name,
				)
				if bool(content["raw_html"]):
					delivery_message = ensure_workflow_open_tracking(delivery_message)
			if communication_name and delivery_message != message:
				frappe.db.set_value(
					"Communication",
					communication_name,
					"content",
					delivery_message,
					update_modified=False,
				)
			sendmail_options = {
				"recipients": [recipient],
				"sender": sender,
				"reply_to": reply_to or None,
				"subject": subject,
				"content": delivery_message,
				"delayed": True,
				"reference_doctype": run.record_doctype,
				"reference_name": run.record_name,
				"communication": communication_name,
				"add_unsubscribe_link": 1,
				"unsubscribe_message": _("Unsubscribe"),
				"raw_html": bool(content["raw_html"]),
				"add_css": not bool(content["raw_html"]),
			}
			if consent_urls:
				sendmail_options.update(add_unsubscribe_link=0,
					unsubscribe_method="/api/method/finbyzreach.subscription_preferences.unsubscribe_address",
					unsubscribe_params={"email_type": subscription_topic, "is_test": bool(test_recipient)})
			elif run.record_doctype != "Lead":
				sendmail_options["unsubscribe_method"] = (
					"/api/method/finbyzai.workflow_builder.integrations.unsubscribe_workflow_email"
				)
			queue = frappe.sendmail(
				**sendmail_options,
			)
			if consent_urls and subscription_topic != "Transactional" and queue:
				from finbyzreach.consent import add_list_headers
				add_list_headers(queue, consent_urls["unsubscribe_url"])
			if not queue or not getattr(queue, "name", None):
				raise AutomationError(_("Frappe did not create an Email Queue record."))
		except Exception:
			frappe.db.rollback(save_point=savepoint)
			raise
		else:
			frappe.db.release_savepoint(savepoint)
		return queue, communication_name

	try:
		queue, communication_name = _outbox_send(
			run, channel="EMAIL", recipient=recipient, effect_key=effect_key, record=record,
			transmit=transmit, test_send=bool(test_recipient),
		)
	except outbox.OutboxRefused as refused:
		return {
			"email_queue": None,
			"communication": None,
			"recipient": recipient,
			"sender": sender or None,
			"reply_to": reply_to or None,
			"email_template": content.get("email_template"),
			"content_hash": content.get("content_hash"),
			"subscription_topic": subscription_topic or None,
			"suppressed": True,
			"suppression_reason": str(refused.reason),
		}
	return {
		"email_queue": queue.name,
		"communication": communication_name,
		"recipient": recipient,
		"sender": sender or None,
		"reply_to": reply_to or None,
		"email_template": content.get("email_template"),
		"content_hash": content.get("content_hash"),
		"subscription_topic": subscription_topic or None,
		"suppressed": False,
		"suppression_reason": None,
	}


def _safe_webhook_url(url: str, allowed_hosts: set[str]) -> tuple[str, str, tuple[str, ...]]:
	parts = urlsplit(str(url or "").strip())
	if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
		raise AutomationError(_("Webhook URL must be an HTTPS URL without embedded credentials."))
	host = parts.hostname.rstrip(".").lower()
	try:
		ipaddress.ip_address(host)
	except ValueError:
		pass
	else:
		raise AutomationError(_("Webhook URL must use an allowlisted DNS hostname, not an IP literal."))
	if host not in allowed_hosts:
		raise AutomationError(_("Webhook hostname is not allowed by the selected integration secret."))
	try:
		addresses = {item[4][0] for item in socket.getaddrinfo(host, parts.port or 443, type=socket.SOCK_STREAM)}
	except OSError as exc:
		raise AutomationTransientError(_("Webhook hostname could not be resolved.")) from exc
	if not addresses:
		raise AutomationTransientError(_("Webhook hostname did not resolve to an address."))
	for address in addresses:
		ip = ipaddress.ip_address(address)
		if not ip.is_global:
			raise AutomationError(_("Webhook hostname resolves to a non-public network address."))
	return parts.geturl(), host, tuple(sorted(addresses))


def _post_pinned(url: str, host: str, addresses: tuple[str, ...], body: bytes, headers: dict[str, str]):
	"""Connect only to a DNS answer already checked as public, while verifying TLS for the hostname."""
	parts = urlsplit(url)
	port = parts.port or 443
	path = parts.path or "/"
	if parts.query:
		path = f"{path}?{parts.query}"
	headers = {**headers, "Host": host if port == 443 else f"{host}:{port}"}
	last_error = None
	for address in addresses:
		pool = urllib3.HTTPSConnectionPool(
			address,
			port=port,
			timeout=urllib3.Timeout(connect=5, read=20),
			retries=False,
			cert_reqs=ssl.CERT_REQUIRED,
			ca_certs=certifi.where(),
			assert_hostname=host,
			server_hostname=host,
			maxsize=1,
			block=True,
		)
		response = None
		try:
			response = pool.request("POST", path, body=body, headers=headers, redirect=False, preload_content=False)
			data = response.read(MAX_WEBHOOK_RESPONSE_BYTES + 1, cache_content=False)
			if len(data) > MAX_WEBHOOK_RESPONSE_BYTES:
				raise AutomationUnknownCommitError(_("Webhook response exceeded the 1 MiB safety limit; verify delivery before retrying."))
			return response.status, data
		except (urllib3.exceptions.ConnectTimeoutError, urllib3.exceptions.NewConnectionError) as exc:
			last_error = exc
			continue
		finally:
			if response is not None:
				response.release_conn()
			pool.close()
	if last_error:
		raise AutomationTransientError(_("Webhook connection failed before a response was received.")) from last_error
	raise AutomationTransientError(_("Webhook endpoint has no usable public address."))


def _consume_rate_limit(secret_name: str, limit: int) -> None:
	limit = min(max(cint(limit), 1), 10000)
	key = frappe.cache.make_key(f"automation:webhook-rate:{secret_name}")
	try:
		value = cint(
			frappe.cache.eval(
				"""
				local value = redis.call('INCR', KEYS[1])
				if value == 1 then
					redis.call('EXPIRE', KEYS[1], ARGV[1])
				end
				return value
				""",
				1,
				key,
				60,
			)
		)
	except Exception as exc:
		raise AutomationTransientError(_("Webhook rate-limit storage is unavailable.")) from exc
	if value > limit:
		raise AutomationTransientError(_("Webhook provider rate limit reached."))


def send_webhook(run, config: dict, *, record, outputs: dict[str, Any], effect_key: str, claim_send: SendClaim | None = None) -> dict:
	if not external_actions_enabled():
		raise AutomationError(_("External workflow actions are disabled in Automation Settings."))
	secret_name = str(config.get("integration_secret") or "")
	secret = frappe.get_doc("Automation Integration Secret", secret_name)
	if not secret.enabled:
		raise AutomationError(_("The selected integration secret is disabled."))
	allowed_hosts = {line.strip().lower() for line in (secret.allowed_hosts or "").splitlines() if line.strip()}
	url, host, addresses = _safe_webhook_url(str(config.get("url") or ""), allowed_hosts)
	_consented_recipient = str(config.get("consent_recipient") or "")
	_require_consent(
		run,
		channel=str(config.get("_consent_channel") or "WEBHOOK"),
		purpose=str(config.get("purpose") or "workflow")[:140],
		recipient=_consented_recipient,
		required=bool(cint(config.get("require_consent", 0))),
	)
	_consume_rate_limit(secret.name, secret.requests_per_minute or 60)
	payload = _resolve_tree(config.get("payload") or {}, record=record, outputs=outputs)
	body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False, default=str).encode()
	headers = {
		"Content-Type": "application/json",
		"Accept": "application/json",
		"Idempotency-Key": effect_key,
		"User-Agent": "Frappe-Automation/1.0",
	}
	secret_value = secret.get_password("secret_value", raise_exception=False) or ""
	if secret.auth_type == "Bearer":
		headers["Authorization"] = f"Bearer {secret_value}"
	elif secret.auth_type == "API Key":
		headers[str(secret.header_name)] = secret_value
	elif secret.auth_type == "HMAC SHA256":
		headers[str(secret.header_name or "X-Automation-Signature")] = hmac.new(secret_value.encode(), body, hashlib.sha256).hexdigest()
	if claim_send:
		headers["Idempotency-Key"] = claim_send({"url": url, "body": body.decode()})
	try:
		status, response_data = _post_pinned(url, host, addresses, body, headers)
	except (urllib3.exceptions.ReadTimeoutError, urllib3.exceptions.ProtocolError) as exc:
		raise AutomationUnknownCommitError(_("Webhook timed out after transmission; delivery state is unknown.")) from exc
	if status == 408 or status >= 500:
		raise AutomationUnknownCommitError(_("Webhook provider returned HTTP {0}; delivery state is unknown.").format(status))
	if status == 429:
		raise AutomationTransientError(_("Webhook provider returned HTTP {0}.").format(status))
	if not 200 <= status < 300:
		raise AutomationSendRefusedError(_("Webhook provider rejected the request with HTTP {0}.").format(status))
	return {"status_code": status, "response_hash": hashlib.sha256(response_data).hexdigest()}


def send_instagram_message(run, config: dict, *, record, outputs: dict[str, Any], effect_key: str, claim_send: SendClaim | None = None) -> dict:
	recipient_id = str(_resolve_tree(config.get("recipient_id"), record=record, outputs=outputs) or "").strip()
	message = str(_resolve_tree(config.get("message"), record=record, outputs=outputs) or "").strip()
	if not recipient_id or len(recipient_id) > 140 or not message or len(message) > 2000:
		raise AutomationError(_("Instagram recipient and a message up to 2,000 characters are required."))
	# Meta only allows a DM within 24 hours of the contact's last message to us.
	# Contacts outside that window are skipped and logged, not failed.
	if cint(config.get("enforce_24h_window", 1)):
		last_inbound = _resolve_tree(config.get("last_inbound_at"), record=record, outputs=outputs)
		try:
			recent = bool(last_inbound) and get_datetime(last_inbound) >= add_to_date(now_datetime(), hours=-24)
		except Exception:
			recent = False
		if not recent:
			return {
				"skipped": True,
				"reason": "OUTSIDE_24H_WINDOW",
				"recipient_id": recipient_id,
				"message": _("Not sent: the contact did not write to us on Instagram in the last 24 hours."),
			}
	result = send_webhook(
		run,
		{
			**config,
			"_consent_channel": "INSTAGRAM",
			"consent_recipient": recipient_id,
			"payload": {"recipient": {"id": recipient_id}, "message": {"text": message}},
		},
		record=record,
		outputs=outputs,
		effect_key=effect_key,
		**({"claim_send": claim_send} if claim_send else {}),
	)
	return {**result, "recipient_id": recipient_id}


ASANA_MAPPED_KEYS = ("project_gid", "task_name", "notes", "due_on", "assignee", "custom_fields", "add_record_link")


def _asana_value(spec, *, record, outputs):
	value = resolve_value(spec, record=record, outputs=outputs) if isinstance(spec, dict) else spec
	return value.strip() if isinstance(value, str) else value


def _asana_custom_field_value(field: dict | None, value):
	"""Convert a CRM value to what Asana expects for this custom field type."""
	if field is None:
		return value
	kind = field.get("resource_subtype") or field.get("type")
	if kind in {"enum", "multi_enum"}:
		options = {str(option.get("name") or "").strip().casefold(): option.get("gid") for option in field.get("enum_options") or [] if option.get("enabled", True)}
		values = value if isinstance(value, list) else [part for part in str(value).split(",")] if kind == "multi_enum" else [value]
		gids = [options.get(str(item).strip().casefold()) or (str(item) if str(item).isdigit() else None) for item in values]
		gids = [gid for gid in gids if gid]
		if not gids:
			raise AutomationError(_("Asana field {0} has no option {1}.").format(field.get("name"), value))
		return gids if kind == "multi_enum" else gids[0]
	if kind == "number":
		return flt(value)
	return str(value)


def _asana_mapped_fields(config: dict, operation: str, *, record, outputs) -> dict:
	payload: dict = {}
	project = str(config.get("project_gid") or "").strip()
	if project and operation == "create_task":
		payload["projects"] = [project]
	for key, target in (("task_name", "name"), ("notes", "notes"), ("assignee", "assignee")):
		value = _asana_value(config.get(key), record=record, outputs=outputs)
		if value not in (None, ""):
			payload[target] = str(value)
	due = _asana_value(config.get("due_on"), record=record, outputs=outputs)
	if due not in (None, ""):
		payload["due_on"] = str(getdate(due))
	if cint(config.get("add_record_link")) and record is not None:
		link = frappe.utils.get_url_to_form(record.doctype, record.name)
		label = record.get("title") or record.get("lead_name") or record.get("full_name") or record.name
		payload["notes"] = f"{payload.get('notes', '').rstrip()}\n\n{record.doctype} {label}: {link}".strip()
	rows = [row for row in config.get("custom_fields") or [] if isinstance(row, dict) and str(row.get("gid") or "").strip()]
	if rows:
		fields = {}
		if project:
			from asana_integration import client as asana_client

			try:
				response = asana_client.list_project_custom_fields(project)
			except Exception as exc:
				# A rate limit or outage here must retry like the task call itself.
				raise _asana_failure(exc, "list_project_custom_fields") from exc
			fields = {str(field.get("gid")): field for field in (response or {}).get("data") or []}
		custom = {}
		for row in rows:
			value = _asana_value(row.get("value"), record=record, outputs=outputs)
			if value in (None, "", []):
				continue
			custom[str(row["gid"])] = _asana_custom_field_value(fields.get(str(row["gid"])), value)
		if custom:
			payload["custom_fields"] = custom
	return payload


def _asana_failure(exc: Exception, operation: str) -> Exception:
	"""Map an Asana client error to a retryable or a final workflow error."""
	status = cint(getattr(exc, "status", 0) or getattr(getattr(exc, "response", None), "status_code", 0))
	if status == 429 or status >= 500:
		return AutomationTransientError(_("Asana temporarily rejected the request."))
	if status == 404 and operation in {"update_task", "create_subtask"}:
		# Asana can answer 404 for a task a few seconds after creating it; retry before failing.
		return AutomationTransientError(_("Asana does not know this task yet; retrying."))
	return AutomationError(_("Asana rejected the request: {0}").format(str(exc)[:500]))


def execute_asana(config: dict, *, record, outputs: dict[str, Any], name_prefix: str = "") -> dict:
	if "asana_integration" not in frappe.get_installed_apps():
		raise AutomationError(_("The Asana Integration app is not installed."))
	settings = frappe.get_cached_doc("Asana Settings")
	if not settings.enabled or not settings.workspace_gid:
		raise AutomationError(_("Asana Settings are disabled or incomplete."))
	operation = str(config.get("operation") or "")
	payload = _resolve_tree(config.get("payload") or {}, record=record, outputs=outputs)
	if not isinstance(payload, dict):
		payload = {}
	# WF-44/45: fields mapped in the editor win over the advanced JSON payload.
	payload.update(_asana_mapped_fields(config, operation, record=record, outputs=outputs))
	if name_prefix and payload.get("name"):
		# Applied after the mapped fields, so a test run's prefix is never overwritten.
		payload["name"] = f"{name_prefix}{payload['name']}"
	if not payload or len(json.dumps(payload, default=str)) > 128 * 1024:
		raise AutomationError(_("Enter at least a task name, or Asana fields no larger than 128 KiB."))
	target_gid = str(_resolve_tree(config.get("target_gid"), record=record, outputs=outputs) or "").strip()
	try:
		from asana_integration import client as asana_client

		if operation == "create_task":
			payload.setdefault("workspace", settings.workspace_gid)
			response = asana_client.create_task(payload)
		elif operation == "update_task":
			if not target_gid:
				raise AutomationError(_("Asana task GID is required for update."))
			response = asana_client.update_task(target_gid, payload)
		elif operation == "create_subtask":
			if not target_gid:
				raise AutomationError(_("Parent Asana task GID is required for a subtask."))
			payload["parent"] = target_gid
			response = asana_client.create_task(payload)
		elif operation == "create_project":
			import asana

			payload.setdefault("workspace", settings.workspace_gid)
			api = asana.ProjectsApi(asana_client.get_api_client())
			response = api.create_project({"data": payload}, {"opt_fields": "gid,name,permalink_url"})
			if hasattr(response, "to_dict"):
				response = response.to_dict()
			if isinstance(response, dict) and isinstance(response.get("data"), dict):
				response = response["data"]
		else:
			raise AutomationError(_("Unsupported Asana operation."))
	except AutomationError:
		raise
	except Exception as exc:
		raise _asana_failure(exc, operation) from exc
	if not isinstance(response, dict):
		response = {"value": str(response)}
	return {
		"gid": response.get("gid"),
		"name": response.get("name"),
		"permalink_url": response.get("permalink_url"),
		"operation": operation,
	}


def _normalise_sms_recipient(value: Any) -> str:
	recipient = str(value or "").strip()
	for character in (" ", "-", "(", ")"):
		recipient = recipient.replace(character, "")
	if not re.fullmatch(r"\+?[0-9]{3,20}", recipient):
		raise AutomationError(_("SMS action resolved to an invalid recipient."))
	return recipient


def _send_sms_via_frappe_gateway(recipient: str, message: str, *, claim_send: SendClaim | None = None) -> int:
	"""Send one SMS with bounded I/O and an observable delivery result."""
	from frappe.core.doctype.sms_settings.sms_settings import create_sms_log, get_headers

	settings = frappe.get_doc("SMS Settings", "SMS Settings")
	if not settings.sms_gateway_url or not settings.message_parameter or not settings.receiver_parameter:
		raise AutomationError(_("SMS Settings are incomplete. Configure the gateway URL and parameter names."))

	headers = get_headers(settings)
	use_json = headers.get("Content-Type") == "application/json"
	params = {settings.message_parameter: message, settings.receiver_parameter: recipient}
	for parameter in settings.get("parameters"):
		if not parameter.header:
			params[parameter.parameter] = parameter.value

	request_kwargs: dict[str, Any] = {"headers": headers, "timeout": (5, 20)}
	if use_json:
		request_kwargs["json"] = params
	elif settings.use_post:
		request_kwargs["data"] = params
	else:
		request_kwargs["params"] = params

	if claim_send:
		claim_send({"url": settings.sms_gateway_url, "recipient": recipient, "message": message})
	try:
		response = requests.request("POST" if settings.use_post else "GET", settings.sms_gateway_url, **request_kwargs)
	except requests.ConnectTimeout as exc:
		raise AutomationTransientError(_("SMS gateway connection timed out before transmission.")) from exc
	except requests.ReadTimeout as exc:
		raise AutomationUnknownCommitError(_("SMS gateway timed out after transmission; delivery state is unknown.")) from exc
	except requests.ConnectionError as exc:
		# A connection can be dropped after the provider accepted the request. Retrying
		# automatically could send the same text twice, so require reconciliation.
		raise AutomationUnknownCommitError(_("SMS gateway connection was lost; delivery state is unknown.")) from exc

	if response.status_code == 408 or response.status_code >= 500:
		raise AutomationUnknownCommitError(_("SMS gateway returned HTTP {0}; delivery state is unknown.").format(response.status_code))
	if response.status_code == 429:
		raise AutomationTransientError(_("SMS gateway returned HTTP {0}.").format(response.status_code))
	if not 200 <= response.status_code < 300:
		raise AutomationSendRefusedError(_("SMS gateway rejected the request with HTTP {0}.").format(response.status_code))

	try:
		create_sms_log(
			{"receiver_list": [recipient], "message": message.encode("utf-8"), "success_msg": False},
			[recipient],
		)
	except Exception as exc:
		raise AutomationUnknownCommitError(_("The SMS gateway accepted the request, but recording the result failed.")) from exc
	return response.status_code


def send_frappe_sms(run, config: dict, *, record, outputs: dict[str, Any], workflow_settings: dict | None = None, claim_send: SendClaim | None = None, effect_key: str | None = None, test_send: bool = False) -> dict:
	if not external_actions_enabled():
		raise AutomationError(_("External workflow actions are disabled in Automation Settings."))

	recipient = _normalise_sms_recipient(resolve_value(config.get("recipient"), record=record, outputs=outputs))
	message = str(resolve_value(config.get("message"), record=record, outputs=outputs) or "")
	if not message.strip():
		raise AutomationError(_("Recipient and message are required for sending SMS."))

	_require_consent(
		run,
		channel="SMS",
		purpose=str(config.get("purpose") or "workflow")[:140],
		recipient=recipient,
		required=bool(cint(config.get("require_consent", 1))),
	)

	hook_methods = frappe.get_hooks("send_sms")
	sender_name = str(config.get("sender_name") or ((workflow_settings or {}).get("communication") or {}).get("default_sms_sender") or "")

	def transmit():
		if hook_methods:
			# Preserve Frappe's documented extension point. A successful return means the
			# custom provider accepted responsibility for delivery.
			send_sms = frappe.get_attr(hook_methods[-1])
			if claim_send:
				claim_send({"provider": hook_methods[-1], "recipient": recipient, "message": message, "sender": sender_name})
			try:
				send_sms([recipient], message, sender_name, False)
			except Exception as exc:
				raise AutomationUnknownCommitError(_("The custom SMS provider failed without confirming delivery.")) from exc
			return None
		return _send_sms_via_frappe_gateway(recipient, message, **({"claim_send": claim_send} if claim_send else {}))

	try:
		status_code = _outbox_send(
			run, channel="SMS", recipient=recipient, effect_key=effect_key, record=record,
			transmit=transmit, test_send=test_send,
		)
	except outbox.OutboxRefused as refused:
		raise AutomationError(_("Not sent: {0}").format(refused.reason)) from None

	result = {"recipient": recipient, "status": "SENT", "status_code": status_code, "consent_check": True}
	if sender_name:
		result["sender"] = sender_name
	return result


def execute_external(
	node_type: str,
	run,
	config: dict,
	*,
	record,
	outputs: dict[str, Any],
	effect_key: str,
	workflow_settings: dict | None = None,
	node_id: str | None = None,
	token_name: str | None = None,
	claim_send: SendClaim | None = None,
) -> dict:
	if node_type in {"action.ai_generate", "action.ai_support_agent"}:
		if not node_id or not token_name:
			raise AutomationError(_("Persisted AI action context is incomplete."))
		from .ai_support import execute_ai_action

		return execute_ai_action(
			node_type,
			run,
			config,
			record=record,
			effect_key=effect_key,
			node_id=node_id,
			token_name=token_name,
			outputs=outputs,
		)
	send_options = {"claim_send": claim_send} if claim_send else {}
	if node_type == "action.send_email":
		output = queue_email(run, config, record=record, outputs=outputs, workflow_settings=workflow_settings, effect_key=effect_key, **send_options)
	elif node_type == "action.webhook":
		output = send_webhook(run, config, record=record, outputs=outputs, effect_key=effect_key, **send_options)
	elif node_type == "action.instagram_message":
		output = send_instagram_message(run, config, record=record, outputs=outputs, effect_key=effect_key, **send_options)
	elif node_type == "action.asana":
		output = execute_asana(config, record=record, outputs=outputs)
	elif node_type == "action.send_sms":
		output = send_frappe_sms(run, config, record=record, outputs=outputs, workflow_settings=workflow_settings, effect_key=effect_key, **send_options)
	else:
		raise AutomationError(_("Unsupported external action."))
	return {"status": "COMPLETE", "output": output}
