import frappe
from frappe import _
from frappe.model.document import Document


class AICall(Document):
	def on_trash(self):
		if "System Manager" not in frappe.get_roles():
			frappe.throw(_("AI Calls are the spend record and cannot be deleted."), frappe.PermissionError)
