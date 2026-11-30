import frappe

from finbyzai.workflow_builder.authoring import ensure_workflow_draft


def execute():
	"""WF-02, WF-09: workflows added from the Desk form had no draft and could not be opened."""
	missing = frappe.db.sql(
		"""select w.name from `tabAutomation Workflow` w
		left join `tabAutomation Workflow Draft` d on d.workflow = w.name
		where d.name is null""",
		pluck=True,
	)
	for name in missing:
		ensure_workflow_draft(name)
