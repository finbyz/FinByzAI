"""Channel Outbox: every message that leaves through a gateway, a workflow email or a
workflow SMS.

A row holds references (the conversation and a Channel Message, or the record and the
workflow run), not a copy of a phone number or the text. Consent is checked again when
the row is sent. Retry classes are honest:

- transient: the provider did not take it, retry later with a growing delay (a scheduled
  job picks it up, nothing sleeps in a worker)
- ambiguous: it may have been delivered. It is never sent again, and a person looks.
- permanent / blocked: it stops.
"""

from __future__ import annotations

import hashlib

import frappe
from frappe import _
from frappe.utils import add_to_date, now_datetime

from finbyzai.hub import channels
from finbyzai.hub.channels import consent

OUTBOX = "Channel Outbox"
MAX_ATTEMPTS = 6
BACKOFF_SECONDS = 30
BACKOFF_CAP = 3600
SENDING_STALE_MINUTES = 10
OPEN = ("Queued", "Retry")


def enqueue(
	conversation: str,
	text: str,
	*,
	purpose: str = consent.UTILITY,
	send_key: str | None = None,
	flow_run: str | None = None,
	reference: tuple[str, str] | None = None,
	dispatch: bool = True,
) -> str:
	"""Queue `text` to the conversation's room and return the Channel Outbox name.
	The same `send_key` again returns the same row and sends nothing new."""
	send_key = send_key or frappe.generate_hash(length=20)
	existing = frappe.db.get_value(OUTBOX, {"send_key": send_key}, "name")
	if existing:
		return existing
	message = frappe.get_doc(
		{
			"doctype": "Channel Message",
			"message_key": hashlib.sha256(f"out:{conversation}:{send_key}".encode()).hexdigest(),
			"conversation": conversation,
			"direction": "Out",
			"status": "Queued",
			"sent_at": now_datetime(),
			"text": text,
		}
	).insert(ignore_permissions=True)
	row = frappe.get_doc(
		{
			"doctype": OUTBOX,
			"send_key": send_key,
			"conversation": conversation,
			"message": message.name,
			"purpose": purpose,
			"status": "Queued",
			"flow_run": flow_run,
			"reference_doctype": reference[0] if reference else None,
			"reference_name": reference[1] if reference else None,
		}
	).insert(ignore_permissions=True)
	if dispatch:
		frappe.enqueue(
			"finbyzai.hub.channels.outbox.send", name=row.name, queue="short", enqueue_after_commit=True
		)
	return row.name


def send(name: str) -> str:
	"""Send one row if it is due. Returns its status. A row is sent at most once: only
	Queued and Retry rows are picked up, and the row is marked Sending before the call."""
	row = _lock(name)
	if not row or row.status not in OPEN:
		return row.status if row else "Missing"
	if not row.conversation:
		return row.status  # a workflow send: its run retries it through deliver()
	if row.status == "Retry" and row.next_try and row.next_try > now_datetime():
		return row.status
	conversation = frappe.get_doc("Channel Conversation", row.conversation)
	gateway = frappe.get_doc("Channel Gateway", conversation.gateway)
	decision = consent.can_send(conversation_contacts(conversation), gateway.adapter, row.purpose)
	if not decision.allowed:
		return _finish(row, "Blocked", error=decision.reason)
	if not gateway.enabled:
		return _finish(row, "Blocked", error=_("The gateway is switched off."))
	row.db_set({"status": "Sending", "attempts": (row.attempts or 0) + 1}, update_modified=False)
	_commit()  # a crash after this leaves Sending, which recover() turns into Ambiguous
	message = frappe.get_doc("Channel Message", row.message)
	try:
		result = channels.get_adapter(gateway.adapter).send(conversation, message)
	except Exception:
		# the call may have reached the provider before it failed: do not send again
		frappe.log_error(title=f"Channel send raised ({gateway.adapter})")
		return _finish(row, "Ambiguous", error=_("The adapter raised an error during the send."))
	return _apply(row, message, result)


def _apply(row, message, result) -> str:
	if result.status == channels.SENT:
		frappe.db.set_value("Channel Message", message.name, "status", "Sent")
		return _finish(row, "Sent", provider_id=result.provider_id)
	if result.status == channels.TRANSIENT:
		attempts = row.attempts or 1  # db_set above already counted this try
		if attempts >= MAX_ATTEMPTS:
			return _finish(row, "Failed", error=result.error or _("Too many attempts."))
		delay = result.retry_after or min(BACKOFF_SECONDS * 2 ** (attempts - 1), BACKOFF_CAP)
		return _finish(row, "Retry", error=result.error, next_try=add_to_date(now_datetime(), seconds=delay))
	if result.status == channels.AMBIGUOUS:
		return _finish(row, "Ambiguous", error=result.error or _("It may have been delivered."))
	if result.status == channels.BLOCKED:
		return _finish(row, "Blocked", error=result.error)
	return _finish(row, "Failed", error=result.error)


class OutboxRefused(Exception):
	"""deliver() did not call the transport. `status` says why: Blocked (consent) or
	Ambiguous (this send may already have gone out, so it is never sent again)."""

	def __init__(self, status: str, reason: str):
		super().__init__(reason)
		self.status = status
		self.reason = reason


RESENDABLE = ("Queued", "Retry", "Failed", "Blocked")


def deliver(
	send_key: str,
	transmit,
	*,
	channel: str,
	contacts: list[tuple[str, str]],
	purpose: str = consent.UTILITY,
	recipient: str | None = None,
	reference: tuple[str, str] | None = None,
	source: tuple[str, str] | None = None,
	workflow: str | None = None,
	record=None,
	classify=None,
):
	"""Send one message that belongs to no conversation (a workflow email or SMS) through
	the outbox, now, in this job, and return what `transmit()` returned.

	The row is written before the send and keyed by `send_key`, so a second call for the
	same send is refused while the first may have gone out (Sending, Sent, Ambiguous).
	Consent and the workflow's Suppression Rules are checked right before the send; a
	refusal raises OutboxRefused and nothing is sent. `classify(exc)` maps a transport
	error to Retry, Ambiguous, Failed or Blocked (default Failed); the error is re-raised,
	so the caller keeps its own retry handling.
	"""
	name = frappe.db.get_value(OUTBOX, {"send_key": send_key}, "name")
	if name:
		frappe.db.get_value(OUTBOX, name, "status", for_update=True)
		status = frappe.db.get_value(OUTBOX, name, "status")
		if status not in RESENDABLE:
			raise OutboxRefused("Ambiguous", _("This message may already have been sent ({0}).").format(status))
	else:
		name = (
			frappe.get_doc(
				{
					"doctype": OUTBOX,
					"send_key": send_key,
					"channel": (channel or "").upper(),
					"purpose": consent.MARKETING if purpose == consent.MARKETING else consent.UTILITY,
					"status": "Queued",
					"reference_doctype": reference[0] if reference else None,
					"reference_name": reference[1] if reference else None,
					"source_doctype": source[0] if source else None,
					"source_name": source[1] if source else None,
				}
			)
			.insert(ignore_permissions=True, ignore_links=True)
			.name
		)
	decision = consent.can_send(
		contacts, channel, purpose, recipient=recipient, workflow=workflow, record=record
	)
	if not decision.allowed:
		_update(name, status="Blocked", last_error=decision.reason[:500])
		raise OutboxRefused("Blocked", decision.reason)
	attempts = frappe.db.get_value(OUTBOX, name, "attempts") or 0
	_update(name, status="Sending", attempts=attempts + 1, next_try=None)
	try:
		result = transmit()
	except Exception as exc:
		status = (classify(exc) if classify else None) or "Failed"
		_update(name, status=status, last_error=str(exc)[:500])
		raise
	_update(name, status="Sent", last_error="", provider_id=str(_provider_id(result) or "")[:140])
	return result


def _provider_id(result):
	"""The provider's id for what transmit() returned: an Email Queue, a status code."""
	if isinstance(result, tuple):
		result = result[0] if result else None
	if isinstance(result, dict):
		return result.get("email_queue") or result.get("provider_id") or result.get("status_code")
	return getattr(result, "name", None) or (result if isinstance(result, str | int) else None)


def _update(name: str, **values) -> None:
	# a plain UPDATE: no document hooks, and the caller's open savepoints are not touched
	table = frappe.qb.DocType(OUTBOX)
	query = frappe.qb.update(table).set(table.modified, now_datetime())
	for field, value in values.items():
		query = query.set(table[field], value)
	query.where(table.name == name).run()


def _finish(row, status: str, *, error: str | None = None, provider_id: str | None = None, next_try=None) -> str:
	values = {"status": status, "last_error": (error or "")[:500], "next_try": next_try}
	if provider_id:
		values["provider_id"] = provider_id
	row.db_set(values, update_modified=False)
	return status


def conversation_contacts(conversation) -> list[tuple[str, str]]:
	"""The (doctype, name) pairs consent is looked up under: the person and the conversation."""
	pairs = [("Channel Conversation", conversation.name)]
	if conversation.contact_doctype and conversation.contact:
		pairs.insert(0, (conversation.contact_doctype, conversation.contact))
	return pairs


def withdraw_for_run(flow_run: str) -> int:
	"""Cancel the unsent rows queued by a run that was cancelled, failed or denied."""
	names = frappe.get_all(OUTBOX, filters={"flow_run": flow_run, "status": ("in", OPEN)}, pluck="name")
	for name in names:
		frappe.db.set_value(OUTBOX, name, {"status": "Cancelled", "last_error": _("The run did not finish.")})
	return len(names)


def on_flow_run_update(doc, method=None) -> None:
	"""doc_events Flow Run: a run that failed or was denied takes its queued rows back."""
	if doc.status in ("Failed", "Denied"):
		withdraw_for_run(doc.name)


def process_due() -> None:
	"""Scheduler, every minute: send due Retry rows and Queued rows whose job was lost,
	and mark rows stuck in Sending as Ambiguous."""
	recover()
	due = frappe.get_all(
		OUTBOX,
		filters=[
			["status", "in", list(OPEN)],
			["conversation", "is", "set"],
			["modified", "<", add_to_date(now_datetime(), minutes=-1)],
		],
		or_filters=[
			["next_try", "in", (None, "")],
			["next_try", "<=", now_datetime()],
		],
		pluck="name",
		limit=100,
	)
	for name in due:
		frappe.enqueue(
			"finbyzai.hub.channels.outbox.send",
			name=name,
			queue="short",
			job_id=f"finbyzai_outbox::{name}",
			deduplicate=True,
		)


def recover() -> int:
	stale = add_to_date(now_datetime(), minutes=-SENDING_STALE_MINUTES)
	names = frappe.get_all(OUTBOX, filters={"status": "Sending", "modified": ("<", stale)}, pluck="name")
	for name in names:
		frappe.db.set_value(
			OUTBOX, name, {"status": "Ambiguous", "last_error": _("The worker stopped during the send.")}
		)
	return len(names)


def _lock(name: str):
	if not frappe.db.exists(OUTBOX, name):
		return None
	frappe.db.get_value(OUTBOX, name, "status", for_update=True)
	return frappe.get_doc(OUTBOX, name)


def _commit() -> None:
	if not frappe.flags.in_test:
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- mark Sending before the provider call
