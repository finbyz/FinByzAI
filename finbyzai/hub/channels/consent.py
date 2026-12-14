"""One consent check for every proactive send: `can_send(contact, channel, purpose)`.

Rules: STOP blocks everything. Marketing needs an opt-in. Utility needs none.
Records live in Automation Consent Record; `channel` and `purpose` "ALL" cover everything.
A send made by a workflow is also stopped by that workflow's Automation Suppression Rules.
"""

from __future__ import annotations

from dataclasses import dataclass

import frappe
from frappe.utils import now_datetime

RECORD = "Automation Consent Record"
SUPPRESSION = "Automation Suppression Rule"
ALL = "ALL"
MARKETING = "marketing"
UTILITY = "utility"
STOP_WORDS = {"STOP", "STOPALL", "UNSUBSCRIBE", "CANCEL", "END", "QUIT"}
START_WORDS = {"START", "UNSTOP", "SUBSCRIBE"}
BLOCKING = ("DENIED", "REVOKED")


@dataclass
class Decision:
	allowed: bool
	reason: str = ""
	code: str = ""  # stop / opted_out / no_grant / suppressed

	def __bool__(self) -> bool:
		return self.allowed


def keyword(text: str | None) -> str | None:
	"""'stop' or 'start' when the whole message is a consent keyword, else None."""
	word = (text or "").strip().strip(".!").upper()
	if word in STOP_WORDS:
		return "stop"
	if word in START_WORDS:
		return "start"
	return None


def can_send(
	contact,
	channel: str,
	purpose: str = UTILITY,
	*,
	recipient: str | None = None,
	workflow: str | None = None,
	record=None,
	require_grant: bool = False,
) -> Decision:
	"""May we send `purpose` to `contact` on `channel`?

	`contact` is a (doctype, name) pair, or a list of them (the person and the conversation).
	`recipient` narrows the consent rows to that address (rows without one still count).
	`workflow` and `record`: the workflow's Suppression Rules are checked against the record.
	`require_grant`: any purpose needs a current opt-in, not only marketing.
	"""
	rule = suppression_rule(workflow, record) if workflow and record is not None else None
	if rule:
		return Decision(False, f"Suppressed by the rule {rule.title or rule.name}.", "suppressed")
	pairs = _pairs(contact)
	channel, purpose = (channel or "").upper(), (purpose or UTILITY).lower()
	rows = _rows(pairs, channel, purpose, recipient)

	def latest(row_channel: str, row_purpose: str):
		return next((r for r in rows if r.channel == row_channel and r.purpose.lower() == row_purpose.lower()), None)

	everything = latest(ALL, ALL)
	if everything and everything.status in BLOCKING:
		return Decision(False, "The contact sent STOP.", "stop")
	specific = latest(channel, purpose) or latest(channel, ALL) or latest(ALL, purpose)
	if specific and specific.status in BLOCKING:
		return Decision(False, "The contact is opted out of this purpose.", "opted_out")
	if purpose != MARKETING and not require_grant:
		return Decision(True)
	for row in (specific, everything):
		if row and row.status == "GRANTED" and not (row.expires_at and row.expires_at <= now_datetime()):
			return Decision(True)
	if purpose == MARKETING:
		return Decision(False, "Marketing needs an opt-in and there is none.", "no_grant")
	return Decision(False, "No current consent grant exists for this send.", "no_grant")


def suppression_rule(workflow: str | None, record):
	"""The first enabled, current Automation Suppression Rule of `workflow` whose condition
	matches `record`, or None."""
	if not workflow or not frappe.db.table_exists(SUPPRESSION):
		return None
	from finbyzai.workflow_builder.schema import evaluate_expression, parse_object

	now = now_datetime()
	rows = frappe.get_all(
		SUPPRESSION,
		filters={"workflow": workflow, "enabled": 1},
		fields=["name", "title", "reason", "condition_json", "valid_from", "valid_until"],
		order_by="priority asc, creation asc",
	)
	for row in rows:
		if row.valid_from and row.valid_from > now:
			continue
		if row.valid_until and row.valid_until < now:
			continue
		if evaluate_expression(parse_object(row.condition_json, "suppression condition"), record):
			return row
	return None


def record(contact, channel: str, purpose: str, status: str, evidence: str = "") -> str:
	"""Write one consent record for the first (doctype, name) pair in `contact`."""
	doctype, name = _pairs(contact)[0]
	doc = frappe.get_doc(
		{
			"doctype": RECORD,
			"record_doctype": doctype,
			"record_name": name,
			"channel": (channel or ALL).upper(),
			"purpose": (purpose or ALL).lower() if purpose != ALL else ALL,
			"status": status,
			"effective_at": now_datetime(),
			"evidence": evidence,
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def _pairs(contact) -> list[tuple[str, str]]:
	if isinstance(contact, tuple) and len(contact) == 2 and all(isinstance(x, str) for x in contact):
		return [contact]
	return [(d, n) for d, n in contact if d and n]


def _rows(pairs, channel: str, purpose: str, recipient: str | None = None):
	if not pairs:
		return []
	rows = []
	for doctype, name in pairs:
		filters = {
			"record_doctype": doctype,
			"record_name": name,
			"channel": ("in", [channel, ALL]),
			"purpose": ("in", [purpose, ALL, purpose.upper()]),
			"effective_at": ("<=", now_datetime()),
		}
		rows += [
			row
			for row in frappe.get_all(
				RECORD,
				filters=filters,
				fields=["channel", "purpose", "recipient", "status", "expires_at", "effective_at", "creation"],
				ignore_permissions=True,
			)
			# a row for another address of the same person does not speak for this one
			if not recipient or not row.recipient or row.recipient == recipient
		]
	return sorted(rows, key=lambda r: (r.effective_at, r.creation), reverse=True)
