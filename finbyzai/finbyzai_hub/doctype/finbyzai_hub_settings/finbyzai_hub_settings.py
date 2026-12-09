from frappe.model.document import Document


class FinByzAIHubSettings(Document):
	def on_update(self):
		from finbyzai.hub.ledger import sync_audit_fields

		sync_audit_fields()
