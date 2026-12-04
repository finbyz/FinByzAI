"""Who a provider id is: a Contact, Lead, Customer, Employee or User.

A customer link is Verified by a manager. A staff link needs two proofs: the signed link
opened by the logged-in user, then CONFIRM sent from that provider id in the channel.
A Pending link never resolves.
"""

from __future__ import annotations

import hashlib

import frappe
from frappe import _
from frappe.utils import add_to_date, now_datetime

LINK = "Channel Identity Link"
TOKEN_HOURS = 24
CONFIRM_WORD = "CONFIRM"


def resolve(gateway: str, provider_id: str) -> tuple[str, str] | None:
	"""(doctype, name) of the Verified link for `provider_id`, else None."""
	row = frappe.db.get_value(
		LINK,
		{"gateway": gateway, "provider_id": provider_id, "status": "Verified"},
		["link_doctype", "link_name"],
		as_dict=True,
	)
	return (row.link_doctype, row.link_name) if row else None


def start_staff_link(gateway: str, provider_id: str, user: str) -> str:
	"""Create a Pending staff link and return the token for the signed link. Only the hash is stored."""
	token = frappe.generate_hash(length=32)
	frappe.get_doc(
		{
			"doctype": LINK,
			"gateway": gateway,
			"provider_id": provider_id,
			"link_doctype": "User",
			"link_name": user,
			"status": "Pending",
			"staff": 1,
			"token_hash": _hash(token),
			"expires_on": add_to_date(now_datetime(), hours=TOKEN_HOURS),
		}
	).insert(ignore_permissions=True)
	return token


@frappe.whitelist(methods=["POST"])
def open_staff_link(token: str) -> dict:
	"""First proof: the user the link is for opens it while logged in."""
	if frappe.session.user == "Guest":
		frappe.throw(_("Log in to confirm this link."), frappe.PermissionError)
	name = frappe.db.get_value(LINK, {"token_hash": _hash(token), "staff": 1, "status": "Pending"})
	doc = frappe.get_doc(LINK, name) if name else None
	if not doc or (doc.expires_on and doc.expires_on < now_datetime()):
		frappe.throw(_("This link is not valid or has expired."))
	if doc.link_name != frappe.session.user:
		frappe.throw(_("This link was made for another user."), frappe.PermissionError)
	doc.db_set("user_proof", 1)
	return {"next": _("Now send {0} from your {1} account.").format(CONFIRM_WORD, doc.gateway)}


def confirm_in_channel(gateway: str, provider_id: str, text: str) -> bool:
	"""Second proof: CONFIRM from the provider id. True when it verified a link."""
	if (text or "").strip().upper() != CONFIRM_WORD:
		return False
	name = frappe.db.get_value(
		LINK, {"gateway": gateway, "provider_id": provider_id, "staff": 1, "status": "Pending", "user_proof": 1}
	)
	if not name:
		return False
	doc = frappe.get_doc(LINK, name)
	if doc.expires_on and doc.expires_on < now_datetime():
		return False
	doc.channel_proof = 1
	doc.status = "Verified"
	doc.token_hash = None
	doc.save(ignore_permissions=True)
	return True


def _hash(token: str) -> str:
	return hashlib.sha256((token or "").encode()).hexdigest()
