import frappe
from frappe import _
from frappe.model.document import Document


class AutomationWorkflowDraft(Document):
	def validate(self):
		previous = self.get_doc_before_save()
		if previous and previous.workflow != self.workflow:
			frappe.throw(_("A workflow draft cannot be moved to another workflow."))
