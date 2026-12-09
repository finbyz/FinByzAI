import frappe
from frappe.model.document import Document


class KnowledgeBulkImport(Document):
	@frappe.whitelist(methods=["POST"])
	def start(self):
		frappe.has_permission(self.doctype, "write", self.name, throw=True)
		from finbyzai.hub import bulk_intake

		bulk_intake.start(self.name)

	@frappe.whitelist(methods=["POST"])
	def refresh_status(self):
		frappe.has_permission(self.doctype, "write", self.name, throw=True)
		from finbyzai.hub import bulk_intake

		bulk_intake.refresh(self)
		self.save()
