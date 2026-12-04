import frappe
from frappe import _
from frappe.model.document import Document

from finbyzai.workflow_builder.folders import ensure_folder_path
from finbyzai.workflow_builder.registry import doctype_eligibility


class AutomationWorkflow(Document):
	def validate(self):
		from finbyzai.workflow_builder.access import validate_delete_access

		validate_delete_access(self)
		self.folder = ensure_folder_path(self.folder)
		if self.status not in {"DRAFT", "ACTIVE", "PAUSED", "DISABLED"}:
			frappe.throw(_("Invalid automation workflow status."))
		if self.execution_user and not frappe.db.get_value("User", self.execution_user, "enabled"):
			frappe.throw(_("Execution user must be enabled."))
		if self.is_new():
			access = doctype_eligibility(self.primary_doctype)
			if not access["available"]:
				frappe.throw(access["explanation"], frappe.ValidationError)
		else:
			previous = self.get_doc_before_save()
			if previous and previous.primary_doctype != self.primary_doctype:
				frappe.throw(_("The primary DocType cannot change after a workflow is created."))

	def after_insert(self):
		# WF-02: a workflow added from the Desk form needs a draft, or the editor cannot open it.
		if not self.flags.skip_default_draft:
			from finbyzai.workflow_builder.authoring import ensure_workflow_draft

			ensure_workflow_draft(self.name)
