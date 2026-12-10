"""Plain-language messages for "you do not have permission".

Frappe's own refusals are short ("No permission for Customer"). Users need to know what they
tried, which permission is missing and who to ask. This module builds that message once, so
every Desk refusal in finbyzai reads the same way:

	You cannot change Knowledge Base Product Manuals.
	Your account has no Write permission on Knowledge Base.
	Roles that allow this: AI Automation, System Manager.
	Ask your administrator to grant you access.

Role names help a desk user ask the right person. They are shown to System Users only, never to
portal or website users, and can be switched off for everyone with SHOW_ROLES.

Use it for Desk and API refusals. Do not use it for public links and webhooks (unsubscribe, tracking and
inbound webhook endpoints): those answer "invalid link" on purpose and must not say what exists.
"""

import frappe
from frappe import _
from frappe.permissions import get_doctype_roles
from frappe.utils import escape_html

SHOW_ROLES = True
MAX_ROLES_SHOWN = 6
HIDDEN_ROLES = {"Administrator", "Guest", "All"}

PERMISSION_TYPES = (
	"read",
	"write",
	"create",
	"delete",
	"submit",
	"cancel",
	"amend",
	"email",
	"print",
	"export",
	"share",
)


def _action_words():
	"""What the user tried, by permission type. Built per call so it is translated."""
	return {
		"read": _("open"),
		"write": _("change"),
		"create": _("create"),
		"delete": _("delete"),
		"submit": _("submit"),
		"cancel": _("cancel"),
		"amend": _("amend"),
		"email": _("email"),
		"print": _("print"),
		"export": _("export"),
		"share": _("share"),
	}


def _is_system_user(user: str) -> bool:
	return bool(user) and frappe.get_cached_value("User", user, "user_type") == "System User"


def _roles_line(roles: list[str]) -> str:
	roles = [role for role in dict.fromkeys(roles) if role not in HIDDEN_ROLES]
	if not roles:
		return ""
	shown = ", ".join(escape_html(_(role)) for role in roles[:MAX_ROLES_SHOWN])
	extra = len(roles) - MAX_ROLES_SHOWN
	if extra > 0:
		shown += " " + _("and {0} more").format(extra)
	return _("Roles that allow this: {0}.").format(shown)


def build_message(
	doctype: str,
	ptype: str = "read",
	doc=None,
	action: str | None = None,
	user: str | None = None,
) -> str:
	"""The refusal text as HTML lines. `doc` is a name or a Document."""
	user = user or frappe.session.user
	ptype = ptype if ptype in PERMISSION_TYPES else "read"
	name = doc if isinstance(doc, str) else getattr(doc, "name", None)

	target = escape_html(_(doctype))
	if name:
		target = f"{target} {escape_html(str(name))}"

	verb = action or _action_words()[ptype]
	lines = [
		_("You cannot {0} {1}.").format(verb, frappe.bold(target)),
		_("Your account has no {0} permission on {1}.").format(
			frappe.bold(_(ptype.title())), frappe.bold(escape_html(_(doctype)))
		),
	]

	if SHOW_ROLES and _is_system_user(user):
		try:
			roles_line = _roles_line(get_doctype_roles(doctype, ptype))
		except Exception:
			roles_line = ""
		if roles_line:
			lines.append(roles_line)

	lines.append(_("Ask your administrator to grant you access."))
	return "<br>".join(lines)


def _raise(message: str):
	"""What `frappe.throw(message, PermissionError)` does: queue the message, then raise."""
	frappe.msgprint(message, title=_("Not Permitted"), indicator="red", raise_exception=frappe.PermissionError)


def throw_no_permission(
	doctype: str,
	ptype: str = "read",
	doc=None,
	action: str | None = None,
):
	"""Raise PermissionError with the standard message. Use it in place of a bare "Not permitted"."""
	_raise(build_message(doctype, ptype, doc=doc, action=action))


def _refuse(doctype, ptype, doc, action, log_size):
	"""Drop the short message core queued for the same refusal, then raise ours."""
	del frappe.local.message_log[log_size:]
	frappe.flags.error_message = None
	throw_no_permission(doctype, ptype, doc=doc, action=action)


def require_permission(doctype: str, ptype: str = "read", doc=None, action: str | None = None) -> None:
	"""`frappe.has_permission(..., throw=True)` with the standard message on refusal.

	The check itself is core's, so the rule is the same. Only the text changes.
	"""
	log_size = len(frappe.local.message_log)
	extra = {} if doc is None else {"doc": doc}
	try:
		frappe.has_permission(doctype, ptype, throw=True, **extra)
	except frappe.PermissionError:
		_refuse(doctype, ptype, doc, action, log_size)


def check_doc_permission(doc, ptype: str = "read", action: str | None = None) -> None:
	"""`doc.check_permission(ptype)` with the standard message on refusal."""
	log_size = len(frappe.local.message_log)
	try:
		doc.check_permission(ptype)
	except frappe.PermissionError:
		_refuse(doc.doctype, ptype, doc, action, log_size)


def can_list(doctype: str) -> bool:
	"""What `frappe.get_list` needs (Select or Read), checked without core's popup.

	`frappe.get_list` queues "Insufficient Permission for ..." before it raises, so catching
	its PermissionError still shows that popup. Check first instead.
	"""
	return bool(frappe.has_permission(doctype, "select") or frappe.has_permission(doctype, "read"))


def require_list_permission(doctype: str, action: str | None = None) -> None:
	"""Refuse with the standard message where `frappe.get_list` would raise its own."""
	if not can_list(doctype):
		throw_no_permission(doctype, "read", action=action)


def role_refusal_text(what: str, roles) -> str:
	"""Plain text (no HTML) for APIs whose app shows the message as it is, such as the workflow app."""
	shown = [role for role in sorted(set(roles)) if role not in HIDDEN_ROLES]
	lines = [_("You cannot {0}.").format(what)]
	if shown:
		lines.append(_("This needs one of these roles: {0}.").format(", ".join(_(role) for role in shown)))
	lines.append(_("Ask your administrator to grant you access."))
	return " ".join(lines)


def require_role(*roles: str, what: str | None = None) -> None:
	"""Throw the standard message unless the current user holds one of `roles`.

	For actions guarded by role (an admin tool) rather than by a DocType permission.
	`what` finishes "You cannot ...", for example "import consent".
	"""
	if set(roles).intersection(frappe.get_roles()):
		return

	lines = [_("You cannot {0}.").format(what or _("do this"))]
	lines.append(_("This needs one of these roles: {0}.").format(", ".join(escape_html(_(r)) for r in roles)))
	lines.append(_("Ask your administrator to grant you access."))
	_raise("<br>".join(lines))
