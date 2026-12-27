import frappe
from frappe import _
from frappe.model.document import Document

from finbyzai.workflow_builder.flow_steps import BASELINE_ROLES, FORBIDDEN_RUN_AS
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
		self._check_execution_user()
		self._check_state_change()
		if self.is_new():
			access = doctype_eligibility(self.primary_doctype)
			if not access["available"]:
				frappe.throw(access["explanation"], frappe.ValidationError)
		else:
			previous = self.get_doc_before_save()
			if previous and previous.primary_doctype != self.primary_doctype:
				frappe.throw(_("The primary DocType cannot change after a workflow is created."))

	def _check_execution_user(self):
		"""Steps run with this user's rights, so nobody may name a user who can do more than they can."""
		user = self.execution_user
		if not user or user == frappe.session.user or not self.has_value_changed("execution_user"):
			return
		own_roles = set(frappe.get_roles())
		if frappe.session.user == "Administrator" or "System Manager" in own_roles:
			return
		if user in FORBIDDEN_RUN_AS or set(frappe.get_roles(user)) - own_roles - BASELINE_ROLES:
			frappe.throw(_("You cannot run this workflow as {0}. That user has more rights than you.").format(user), frappe.PermissionError)

	def _check_state_change(self):
		"""Publishing and activating check the graph and the role first, so a plain save may not do either."""
		if self.flags.lifecycle_change or "System Manager" in frappe.get_roles():
			return
		if self.is_new():
			changed = self.status != "DRAFT" or self.active_version
		else:
			changed = self.has_value_changed("status") or self.has_value_changed("active_version")
		if changed:
			frappe.throw(_("Use Publish or the state buttons in the workflow editor to change this."), frappe.PermissionError)

	def after_insert(self):
		# WF-02: a workflow added from the Desk form needs a draft, or the editor cannot open it.
		if not self.flags.skip_default_draft:
			from finbyzai.workflow_builder.authoring import ensure_workflow_draft

			ensure_workflow_draft(self.name)
