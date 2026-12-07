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


def has_permission(doc, ptype, user=None, **kwargs):
	# Frappe hooks can deny role-derived rights; DocShare still grants read/write.
	return ptype in {"read", "select", "print", "email", "export", "report"} or not read_only(doc, user)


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
