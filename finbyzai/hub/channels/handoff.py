"""Hand a conversation to a person, relay what each side says, release it back to the AI.

Nothing here raises to the caller: a failed hand-off is logged and the conversation stays
with the AI, and the staff reply relay never sends the same comment twice (its send key
is the comment's name).
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import strip_html

from finbyzai.hub.channels import outbox


def hand_off(conversation, reason: str = "") -> tuple[str, str] | None:
	"""Create the hand-off record for the gateway's target and mark the conversation Handed off."""
	try:
		gateway = frappe.get_doc("Channel Gateway", conversation.gateway)
		doctype, name = _create(gateway, conversation, reason)
		conversation.db_set({"status": "Handed off", "handoff_doctype": doctype, "handoff_name": name})
		return doctype, name
	except Exception:
		frappe.log_error(title="Channel hand-off failed")
		return None


def _create(gateway, conversation, reason: str) -> tuple[str, str]:
	summary = _("Channel {0}: a person is needed. {1}").format(conversation.name, reason).strip()
	if gateway.handoff_target == "Issue":
		doc = frappe.get_doc({"doctype": "Issue", "subject": summary[:140], "description": reason or summary})
	elif gateway.handoff_target == "Lead":
		doc = frappe.get_doc({"doctype": "Lead", "first_name": f"Channel {conversation.room}"[:140]})
	else:
		doc = frappe.get_doc(
			{
				"doctype": "ToDo",
				"description": summary,
				"allocated_to": gateway.handoff_user,
				"reference_type": "Channel Conversation",
				"reference_name": conversation.name,
			}
		)
	doc.insert(ignore_permissions=True)
	if gateway.handoff_target == "Lead" and reason:
		doc.add_comment("Comment", reason)
	return doc.doctype, doc.name


def comment_customer_message(conversation, text: str) -> None:
	"""A customer's message while handed off goes to the hand-off record, with no AI."""
	if conversation.handoff_doctype and conversation.handoff_name:
		_comment(conversation, _("Customer: {0}").format(text))


def _comment(conversation, text: str) -> None:
	frappe.flags.finbyzai_channel_inbound = True
	try:
		frappe.get_doc(conversation.handoff_doctype, conversation.handoff_name).add_comment("Comment", text)
	finally:
		frappe.flags.finbyzai_channel_inbound = False


def relay_staff_comment(doc, method=None) -> None:
	"""doc_events Comment after_insert: a real staff user's comment on a hand-off record goes out."""
	try:
		if frappe.flags.finbyzai_channel_inbound or doc.comment_type != "Comment":
			return
		if not (doc.reference_doctype and doc.reference_name):
			return
		conversation = frappe.db.get_value(
			"Channel Conversation",
			{"handoff_doctype": doc.reference_doctype, "handoff_name": doc.reference_name, "status": "Handed off"},
			["name", "gateway"],
			as_dict=True,
		)
		if not conversation:
			return
		if not _is_staff(doc.comment_email or doc.owner, conversation.gateway):
			return
		text = strip_html(doc.content or "").strip()
		if text:
			outbox.enqueue(conversation.name, text, send_key=f"comment:{doc.name}")
	except Exception:
		frappe.log_error(title="Channel staff reply relay failed")


def _is_staff(user: str | None, gateway: str) -> bool:
	if not user or user == "Guest":
		return False
	if user == frappe.db.get_value("Channel Gateway", gateway, "run_as"):
		return False
	return user == "Administrator" or frappe.db.get_value("User", user, "user_type") == "System User"


def release(conversation) -> None:
	"""Return the conversation to the AI. The hand-off record is kept."""
	if conversation.status != "Handed off":
		frappe.throw(_("This conversation is not handed off."))
	conversation.db_set("status", "AI")
	if conversation.handoff_doctype and conversation.handoff_name:
		_comment(conversation, _("Released to AI by {0}.").format(frappe.session.user))
