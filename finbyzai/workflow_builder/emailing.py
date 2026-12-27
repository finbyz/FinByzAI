from __future__ import annotations

import hashlib
from typing import Any
from urllib.parse import quote

import frappe
from frappe import _

from .errors import AutomationError
from .schema import resolve_value
from finbyzai.permission_messages import check_doc_permission


def template_reference_doctype(template) -> str:
	meta = frappe.get_meta("Email Template")
	return str(
		(template.get("custom_reference_doctype") if meta.has_field("custom_reference_doctype") else "")
		or (template.get("reference_doctype") if meta.has_field("reference_doctype") else "")
		or ""
	).strip()


def template_sender(template) -> dict:
	"""The sender an email carries (account address, name, Reply-To). Empty values mean the email sets none."""
	meta = frappe.get_meta("Email Template")
	account = str(template.get("custom_email_account") or "").strip() if meta.has_field("custom_email_account") else ""
	address = ""
	if account:
		address = str(frappe.db.get_value("Email Account", {"name": account, "enable_outgoing": 1}, "email_id") or "").strip()
	return {
		"account": account,
		"email": address,
		"name": (str(template.get("custom_sender_name") or "").strip() if meta.has_field("custom_sender_name") else ""),
		"reply_to": (str(template.get("custom_reply_to") or "").strip() if meta.has_field("custom_reply_to") else ""),
	}


def email_template_summary(template, primary_doctype: str | None = None) -> dict:
	if not template:
		raise AutomationError(_("Choose an Email Template."))
	# if hasattr(template, "enabled") and not bool(template.enabled):
	# 	raise AutomationError(_("The selected Email Template is disabled."))
	reference_doctype = template_reference_doctype(template)
	if reference_doctype and primary_doctype and reference_doctype != primary_doctype:
		raise AutomationError(
			_("Email Template {0} is designed for {1}, not {2}.").format(
				template.name, reference_doctype, primary_doctype
			)
		)
	meta = frappe.get_meta("Email Template")
	mode = str(template.get("custom_builder_mode") if meta.has_field("custom_builder_mode") else "")
	if not mode:
		mode = "Raw HTML" if template.use_html else "Standard"
	return {
		"name": template.name,
		"subject": template.subject or "",
		"mode": mode,
		"preheader": template.get("custom_preheader_text") if meta.has_field("custom_preheader_text") else "",
		"email_type": (template.get("custom_email_type") if meta.has_field("custom_email_type") else "") or "",
		"sender": template_sender(template),
		"reference_doctype": reference_doctype,
		"modified": str(template.modified),
		"builder_route": f"/builder?template={quote(template.name, safe='')}" if mode == "Visual" else None,
		"desk_route": f"/app/email-template/{quote(template.name, safe='')}",
	}


def get_email_template(template_name: str, primary_doctype: str | None = None, *, check_permission: bool = True):
	template_name = str(template_name or "").strip()
	if not template_name or not frappe.db.exists("Email Template", template_name):
		raise AutomationError(_("Choose an existing Email Template."))
	template = frappe.get_doc("Email Template", template_name)
	if check_permission:
		check_doc_permission(template, "read")
	email_template_summary(template, primary_doctype)
	return template


def _template_snapshot(template, subject_override: str | None = None) -> dict:
	if "finbyzreach" in frappe.get_installed_apps():
		from finbyzreach.email_template_builder.services import get_campaign_snapshot

		snapshot = dict(
			get_campaign_snapshot(template.name, subject_override=subject_override, check_permission=False)
		)
		# Rendering must follow the Email Template's actual content field. Visual and
		# manually-authored HTML templates both live in response_html/use_html.
		snapshot["raw_html"] = bool(template.use_html)
		return snapshot
	subject = subject_override or template.subject
	html = template.response_html if template.use_html else template.response
	if not str(subject or "").strip() or not str(html or "").strip():
		raise AutomationError(_("The selected Email Template must contain a subject and email content."))
	return {
		"template": template.name,
		"mode": "Raw HTML" if template.use_html else "Standard",
		"reference_doctype": template_reference_doctype(template),
		"subject": subject,
		"preheader": "",
		"html": html,
		"raw_html": bool(template.use_html),
		"content_hash": hashlib.sha256(f"{subject}\n{html}".encode()).hexdigest(),
	}


def _render_snapshot(snapshot: dict, record, extra_context: dict | None = None) -> dict:
	if "finbyzreach" in frappe.get_installed_apps():
		from finbyzreach.email_template_builder.services import render_campaign_snapshot

		# frappe._dict returns None for unknown attributes, which makes a plain
		# hasattr(record, "as_dict") check look true in older builder services.
		# Normalize preview-only dictionaries so the shared renderer takes its dict path.
		render_record = record
		if isinstance(record, dict) and not callable(getattr(record, "as_dict", None)):
			render_record = dict(record)
		return dict(
			render_campaign_snapshot(
				snapshot["subject"], snapshot["html"], render_record, extra_context=extra_context or None
			)
		)
	values = frappe._dict(record.as_dict() if hasattr(record, "as_dict") else dict(record or {}))
	context = frappe._dict({**values, "doc": values, **(extra_context or {})})
	return {
		"subject": frappe.render_template(snapshot["subject"], context),
		"html": frappe.render_template(snapshot["html"], context),
	}


def _render_subject(subject: str, record, extra_context: dict | None = None) -> str:
	from .safe_template import render

	as_dict = getattr(record, "as_dict", None)
	values = frappe._dict(as_dict() if callable(as_dict) else dict(record or {}))
	return render(subject, {**values, "doc": values, **(extra_context or {})})


def resolve_email_content(
	config: dict,
	*,
	record,
	outputs: dict[str, Any],
	primary_doctype: str,
	extra_context: dict | None = None,
) -> dict:
	content_mode = str(config.get("content_mode") or ("template" if config.get("email_template") else "inline"))
	if content_mode == "template":
		template = get_email_template(config.get("email_template"), primary_doctype, check_permission=False)
		override = resolve_value(config.get("subject_override"), record=record, outputs=outputs)
		override = str(override or "").strip()
		snapshot = _template_snapshot(template, override or None)
		if override:
			# typed into the step, so it gets no database access, unlike the saved Email Template
			subject = _render_subject(snapshot["subject"], record, extra_context)
			rendered = {**_render_snapshot({**snapshot, "subject": ""}, record, extra_context), "subject": subject}
		else:
			rendered = _render_snapshot(snapshot, record, extra_context)
		return {
			"content_mode": "template",
			"email_template": template.name,
			"email_type": template.get("custom_email_type") or "",
			"sender": template_sender(template),
			"subject": str(rendered.get("subject") or "")[:998],
			"message": str(rendered.get("html") or ""),
			"preheader": snapshot.get("preheader") or "",
			"raw_html": bool(snapshot.get("raw_html")),
			"content_hash": snapshot.get("content_hash"),
		}
	if content_mode != "inline":
		raise AutomationError(_("Choose Email Template or quick inline content."))
	raw_html = bool(config.get("raw_html"))
	message = str(resolve_value(config.get("message"), record=record, outputs=outputs) or "")
	if not raw_html:
		# Frappe wraps inline content in an HTML email; raw newline characters
		# collapse there, so retain the line breaks from the message editor.
		message = message.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>")
	return {
		"content_mode": "inline",
		"email_template": None,
		"subject": str(resolve_value(config.get("subject"), record=record, outputs=outputs) or "")[:998],
		"message": message,
		"preheader": "",
		"raw_html": raw_html,
		"content_hash": None,
	}
