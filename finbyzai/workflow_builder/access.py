"""Per-workflow access layered over Frappe roles and document sharing."""

import json

import frappe
from frappe import _

from .constants import AUTOMATION_ROLES
from .errors import AutomationPermissionError

_MISSING = object()


def delete_users(workflow) -> set[str]:
	value = workflow.get("delete_access_json") or "[]"
	users = json.loads(value) if isinstance(value, str) else value
	if not isinstance(users, list) or any(not isinstance(user, str) for user in users):
		frappe.throw(_("Workflow delete access must be a list of users."))
	return set(users)


def can_manage(workflow, user=None) -> bool:
	user = user or frappe.session.user
	return user == workflow.owner or user == "Administrator" or bool(
		AUTOMATION_ROLES["deleter"].intersection(frappe.get_roles(user))
	)


def _share(workflow, user):
	return frappe.db.get_value(
		"DocShare", {"share_doctype": "Automation Workflow", "share_name": workflow.name, "user": user},
		["read", "write"], as_dict=True,
	)


def read_only(workflow, user=None) -> bool:
	user = user or frappe.session.user
	if user in {"Administrator", workflow.owner} or "System Manager" in frappe.get_roles(user):
		return False
	share = _share(workflow, user)
	return bool(share and share.read and not share.write)


READ_TYPES = {"read", "select", "print", "email", "export", "report"}


STARTS_WORKFLOW = {"Automation Schedule", "Automation Inbound Webhook", "Automation Suppression Rule"}


def sees_all_workflows(user=None) -> bool:
	"""Managers see every workflow; everyone else sees what they own or what is shared with them (WF-10)."""
	user = user or frappe.session.user
	return user == "Administrator" or bool(AUTOMATION_ROLES["deleter"].intersection(frappe.get_roles(user)))


def can_read_workflow(workflow, user=None) -> bool:
	user = user or frappe.session.user
	if sees_all_workflows(user) or user == workflow.owner:
		return True
	share = _share(workflow, user)
	return bool(share and share.read)


def has_permission(doc, ptype, user=None, **kwargs):
	# Frappe hooks can deny role-derived rights; DocShare still grants read/write.
	if ptype in READ_TYPES:
		return can_read_workflow(doc, user)
	return ptype == "create" or doc.is_new() or _may_change(doc, user)


def workflow_query_conditions(user=None, doctype=None) -> str:
	"""Hide other people's workflows from list views and reports."""
	user = user or frappe.session.user
	if sees_all_workflows(user):
		return ""
	quoted = frappe.db.escape(user)
	return (
		f"(`tabAutomation Workflow`.`owner` = {quoted} OR `tabAutomation Workflow`.`name` IN "
		f"(SELECT `share_name` FROM `tabDocShare` WHERE `share_doctype` = 'Automation Workflow' "
		f"AND `user` = {quoted} AND `read` = 1))"
	)


def _child_conditions(doctype: str, user=None) -> str:
	user = user or frappe.session.user
	if sees_all_workflows(user):
		return ""
	quoted = frappe.db.escape(user)
	return (
		f"`tab{doctype}`.`workflow` IN (SELECT `name` FROM `tabAutomation Workflow` WHERE `owner` = {quoted} "
		f"UNION SELECT `share_name` FROM `tabDocShare` WHERE `share_doctype` = 'Automation Workflow' "
		f"AND `user` = {quoted} AND `read` = 1)"
	)


def require_operate(workflow_name: str | None, user=None) -> None:
	"""Refuse to run, retry or resolve anything of a workflow the user may not open or may only read."""
	workflow = workflow_name and frappe.db.get_value("Automation Workflow", workflow_name, ["name", "owner"], as_dict=True)
	if workflow and not _may_change(workflow, user):
		raise AutomationPermissionError(_("You do not have access to operate this workflow."))


def _may_change(workflow, user=None) -> bool:
	return can_read_workflow(workflow, user) and not read_only(workflow, user)


def scoped_query_conditions(user=None, doctype=None) -> str:
	"""Rows that belong to a workflow follow that workflow's read access.

	For the doctypes with a `workflow` link (incidents, dead letters, audit events and so on).
	A row with no workflow is system-wide, so it stays visible.
	"""
	user = user or frappe.session.user
	if sees_all_workflows(user) or not doctype:
		return ""
	table = f"`tab{doctype}`.`workflow`"
	return f"({table} IS NULL OR {table} = '' OR {_child_conditions(doctype, user)})"


def has_child_permission(doc, ptype, user=None, **kwargs):
	"""Runs and versions follow their workflow for reading; other rights stay with the roles,
	except for the records that decide when a workflow starts."""
	starts_workflow = doc.doctype in STARTS_WORKFLOW
	if not doc.get("workflow") or (ptype not in READ_TYPES and not starts_workflow):
		return True
	workflow = frappe.db.get_value("Automation Workflow", doc.workflow, ["name", "owner"], as_dict=True)
	if not workflow:
		return True
	return can_read_workflow(workflow, user) if ptype in READ_TYPES else _may_change(workflow, user)


def run_query_conditions(user=None, doctype=None) -> str:
	return _child_conditions("Automation Run", user)


def version_query_conditions(user=None, doctype=None) -> str:
	return _child_conditions("Automation Workflow Version", user)


def draft_query_conditions(user=None, doctype=None) -> str:
	return _child_conditions("Automation Workflow Draft", user)


def has_draft_permission(doc, ptype, user=None, **kwargs):
	if not doc.get("workflow"):
		return False
	workflow = frappe.get_doc("Automation Workflow", doc.workflow)
	return frappe.has_permission("Automation Workflow", "read" if ptype in {"read", "select"} else "write", doc=workflow, user=user)


def can_delete(workflow, user=None) -> bool:
	user = user or frappe.session.user
	if read_only(workflow, user):
		return False
	return bool(AUTOMATION_ROLES["deleter"].intersection(frappe.get_roles(user))) or user in delete_users(workflow)


def capabilities(workflow, user=None, share=_MISSING) -> dict:
	user = user or frappe.session.user
	roles = set(frappe.get_roles(user))
	if share is _MISSING:
		share = _share(workflow, user)
	readonly = user not in {"Administrator", workflow.owner} and "System Manager" not in roles and bool(share and share.read and not share.write)
	writable = not readonly and bool(
		roles.intersection(AUTOMATION_ROLES["builder"]) or (share and share.write)
	)
	return {
		"write": writable,
		"share": writable and (workflow.owner == user or bool(roles.intersection(AUTOMATION_ROLES["deleter"]))),
		"delete": not readonly and (bool(roles.intersection(AUTOMATION_ROLES["deleter"])) or user in delete_users(workflow) or (writable and workflow.owner == user and workflow.status == "DRAFT" and not workflow.get("latest_version"))),
		"publish": writable and bool(roles.intersection(AUTOMATION_ROLES["publisher"])),
		"operate": not readonly and bool(roles.intersection(AUTOMATION_ROLES["operator"])),
	}


def validate_delete_access(workflow):
	users = delete_users(workflow)
	previous = workflow.get_doc_before_save()
	if previous and users != delete_users(previous) and not can_manage(previous):
		raise AutomationPermissionError(_("Only the workflow owner or an Automation Manager can change delete access."))
	workflow.delete_access_json = json.dumps(sorted(users))
