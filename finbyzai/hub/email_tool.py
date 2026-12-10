"""The hub's Send Email tool for Flow agents.

It sends one email about one record, from an Email Template or a body, to the record's
own email address. Unsubscribed addresses are skipped. A send key makes a retry safe: the
same key never sends twice. The tool asks for confirmation; Flow auto-approves it only in
automation (trigger) sessions.
"""

from __future__ import annotations

import hashlib

import frappe
from frappe import _
from frappe.query_builder import DocType
from pypika import functions as fn

from finbyzai.hub.flow_bridge import tool

EMAIL_FIELDS = ("email_id", "email", "contact_email", "email_address")


def _confirm(args: dict) -> str:
	what = args.get("template") or args.get("subject") or ""
	return _("Send email {0} to {1} {2}?").format(what, args.get("reference_doctype"), args.get("reference_name"))


@tool(requires_confirmation=True, confirm_prompt=_confirm)
def send_email(
	reference_doctype: str,
	reference_name: str,
	template: str | None = None,
	subject: str | None = None,
	body: str | None = None,
	recipient_field: str | None = None,
	send_key: str | None = None,
	*,
	ctx,
) -> dict:
	"""Send one email about a record to that record's own email address.
	Use an Email Template name, or a subject and an HTML body. recipient_field names the
	field holding the address when it is not email_id or email. Unsubscribed addresses are
	skipped. Sending again with the same send_key does nothing."""
	return deliver(
		reference_doctype,
		reference_name,
		template=template,
		subject=subject,
		body=body,
		recipient_field=recipient_field,
		send_key=send_key,
		flow_session=ctx.session_id,
	)


def deliver(
	reference_doctype: str,
	reference_name: str,
	*,
	template: str | None = None,
	subject: str | None = None,
	body: str | None = None,
	recipient_field: str | None = None,
	send_key: str | None = None,
	flow_session: str | None = None,
) -> dict:
	doc = frappe.get_doc(reference_doctype, reference_name)
	doc.check_permission("email")
	if template:
		email_template = frappe.get_doc("Email Template", template)
		context = doc.as_dict()
		subject = email_template.get_formatted_subject(context)
		body = email_template.get_formatted_response(context)
	if not (subject and body):
		frappe.throw(_("Give an Email Template, or a subject and a body."))

	recipients = record_recipients(doc, recipient_field)
	if not recipients:
		frappe.throw(_("{0} {1} has no email address.").format(_(reference_doctype), reference_name))
	recipients = [email.strip().lower() for email in recipients]
	skipped = unsubscribed(recipients, reference_doctype, reference_name)
	recipients = [email for email in recipients if email not in skipped]

	send_key = send_key or _default_key(flow_session, reference_doctype, reference_name, subject, body)
	if existing := frappe.db.get_value("AI Email Send", {"send_key": send_key}, ["name", "communication"], as_dict=True):
		return {"status": "already sent", "communication": existing.communication}
	if not recipients:
		return {"status": "not sent", "reason": _("Every recipient has unsubscribed."), "skipped": skipped}

	# the key row first: a second call with the same key fails on the unique key, not by sending
	log = frappe.get_doc(
		{
			"doctype": "AI Email Send",
			"send_key": send_key,
			"reference_doctype": reference_doctype,
			"reference_name": reference_name,
			"subject": subject[:140],
			"recipients": "\n".join(recipients),
			"skipped": "\n".join(skipped),
			"sent_by": frappe.session.user,
			"flow_session": flow_session,
		}
	)

	savepoint = "ai_email_send"
	frappe.db.savepoint(savepoint)
	try:
		log.insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		return {"status": "already sent"}

	try:
		from frappe.core.doctype.communication.email import make

		result = make(
			doctype=reference_doctype,
			name=reference_name,
			subject=subject,
			content=body,
			recipients=recipients,
			send_email=True,
			email_template=template,
		)
	except Exception:
		# make() failed: roll back the log row too, so the send_key is not permanently
		# "used" and a legitimate retry with the same key can still go through.
		frappe.db.rollback(save_point=savepoint)
		raise

	log.db_set("communication", result.get("name"))
	return {"status": "sent", "communication": result.get("name"), "recipients": recipients, "skipped": skipped}


def record_recipients(doc, recipient_field: str | None) -> list[str]:
	fields = [recipient_field] if recipient_field else EMAIL_FIELDS
	for fieldname in fields:
		if not doc.meta.has_field(fieldname):
			continue
		value = (doc.get(fieldname) or "").strip()
		if value:
			return [email.strip() for email in value.replace(";", ",").split(",") if email.strip()]
	return []


def unsubscribed(emails: list[str], reference_doctype: str, reference_name: str) -> list[str]:
	emails = [str(email or "").strip().lower() for email in emails if email]
	if not emails:
		return []

	skipped = set()

	unsubscribe = DocType("Email Unsubscribe")
	rows = (
		frappe.qb.from_(unsubscribe)
		.select(unsubscribe.email)
		.where(
			fn.Lower(unsubscribe.email).isin(emails)
			& (
				(unsubscribe.global_unsubscribe == 1)
				| (
					(unsubscribe.reference_doctype == reference_doctype)
					& (unsubscribe.reference_name == reference_name)
				)
			)
		)
		.distinct()
		.run(pluck=True)
	)
	skipped.update(str(email or "").strip().lower() for email in rows)

	# Lead: Do Not Contact / unsubscribed / disabled leads must not receive AI-sent emails.
	lead = DocType("Lead")
	lead_rows = (
		frappe.qb.from_(lead)
		.select(lead.email_id)
		.where(
			fn.Lower(lead.email_id).isin(emails)
			& ((lead.unsubscribed == 1) | (lead.disabled == 1))
		)
		.distinct()
		.run(pluck=True)
	)
	skipped.update(str(email or "").strip().lower() for email in lead_rows)

	# Contact.unsubscribed
	if frappe.get_meta("Contact").has_field("unsubscribed"):
		contact = DocType("Contact")
		contact_email = DocType("Contact Email")
		contact_rows = (
			frappe.qb.from_(contact)
			.join(contact_email)
			.on(contact_email.parent == contact.name)
			.select(contact_email.email_id)
			.where(fn.Lower(contact_email.email_id).isin(emails) & (contact.unsubscribed == 1))
			.distinct()
			.run(pluck=True)
		)
		skipped.update(str(email or "").strip().lower() for email in contact_rows)

	# finbyzreach-wide suppression (bounces, complaints, manual suppressions), when installed.
	if "finbyzreach" in frappe.get_installed_apps():
		from finbyzreach.consent import suppressed_addresses

		skipped.update(suppressed_addresses(emails).keys())

	return [email for email in emails if email in skipped]


def _default_key(*parts) -> str:
	return hashlib.sha256("\x1f".join(str(part or "") for part in parts).encode()).hexdigest()
