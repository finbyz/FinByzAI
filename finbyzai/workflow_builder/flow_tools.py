"""Workflow operations available to Frappe Flow."""

import frappe
from frappe import _

from finbyzai.hub.flow_bridge import ToolContext, tool

from . import api, registry


@tool(requires_confirmation=True, needs_user=True)
def enroll_in_workflow(workflow: str, doctype: str, names: list[str], *, ctx: ToolContext) -> dict:
	"""Start an active workflow for the specified records after the user approves."""
	registry.require_operator()
	session = frappe.db.get_value(
		"Flow Session", ctx.session_id, ["source", "approval_mode", "owner"], as_dict=True
	)
	if (
		not session
		or session.source != "Manual"
		or session.approval_mode != "Ask"
		or session.owner != ctx.user
		or ctx.user != frappe.session.user
		or ctx.read_only
	):
		frappe.throw(_("Workflow enrollment requires a Flow chat in Ask mode."), frappe.PermissionError)

	if not names or len(names) > api.MANUAL_START_LIMIT:
		frappe.throw(_("Select between 1 and {0} records.").format(api.MANUAL_START_LIMIT))
	if any(not name.strip() for name in names):
		frappe.throw(_("Every record name must be a non-empty string."))
	target = api._manual_workflow(workflow)
	if target.primary_doctype != doctype:
		frappe.throw(_("The requested DocType does not match the workflow."))
	key = frappe.utils.sha256_hash(f"flow-enrollment:{ctx.session_id}")[:32]
	return api._enroll_records(target, list(dict.fromkeys(names)), key)
