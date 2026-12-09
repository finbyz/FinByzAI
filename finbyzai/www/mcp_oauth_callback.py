"""Where an MCP server's OAuth sign-in returns the user (see finbyzai.hub.mcp_oauth)."""

import frappe
from frappe import _

no_cache = 1


def get_context(context):
	if frappe.session.user == "Guest":
		frappe.throw(_("Sign in to this site first, then start the MCP sign-in again."), frappe.PermissionError)
	args = frappe.form_dict
	context.no_breadcrumbs = True
	if args.get("error"):
		context.ok = False
		context.message = _("The server refused the sign-in: {0}").format(args.get("error_description") or args.get("error"))
		return context
	from finbyzai.hub.mcp_oauth import finish_login

	server = finish_login(args.get("code") or "", args.get("state") or "")
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- a GET page; the tokens must be kept
	context.ok = True
	context.message = _("You are signed in to {0}. You can close this tab.").format(server)
	return context
