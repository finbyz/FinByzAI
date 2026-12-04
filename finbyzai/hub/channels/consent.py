"""One consent check for every proactive send: `can_send(contact, channel, purpose)`.

Rules: STOP blocks everything. Marketing needs an opt-in. Utility needs none.
Records live in Automation Consent Record; `channel` and `purpose` "ALL" cover everything.
"""

from __future__ import annotations

from dataclasses import dataclass

import frappe
from frappe.utils import now_datetime

RECORD = "Automation Consent Record"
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


def can_send(contact, channel: str, purpose: str = UTILITY) -> Decision:
	"""May we send `purpose` to `contact` on `channel`?

	`contact` is a (doctype, name) pair, or a list of them (the person and the conversation).
	"""
	pairs = _pairs(contact)
	channel, purpose = (channel or "").upper(), (purpose or UTILITY).lower()
	rows = _rows(pairs, channel, purpose)

	def latest(row_channel: str, row_purpose: str):
		return next((r for r in rows if r.channel == row_channel and r.purpose.lower() == row_purpose.lower()), None)

	everything = latest(ALL, ALL)
	if everything and everything.status in BLOCKING:
		return Decision(False, "The contact sent STOP.")
	specific = latest(channel, purpose) or latest(channel, ALL) or latest(ALL, purpose)
	if specific and specific.status in BLOCKING:
		return Decision(False, "The contact is opted out of this purpose.")
	if purpose != MARKETING:
		return Decision(True)
	for row in (specific, everything):
		if row and row.status == "GRANTED" and not (row.expires_at and row.expires_at <= now_datetime()):
			return Decision(True)
	return Decision(False, "Marketing needs an opt-in and there is none.")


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


def _rows(pairs, channel: str, purpose: str):
	if not pairs:
		return []
	rows = []
	for doctype, name in pairs:
		rows += frappe.get_all(
			RECORD,
			filters={
				"record_doctype": doctype,
				"record_name": name,
				"channel": ("in", [channel, ALL]),
				"purpose": ("in", [purpose, ALL, purpose.upper()]),
				"effective_at": ("<=", now_datetime()),
			},
			fields=["channel", "purpose", "status", "expires_at", "effective_at"],
			ignore_permissions=True,
		)
	return sorted(rows, key=lambda r: r.effective_at, reverse=True)
