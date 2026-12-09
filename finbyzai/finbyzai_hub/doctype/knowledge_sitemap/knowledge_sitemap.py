import frappe
from frappe.model.document import Document


class KnowledgeSitemap(Document):
	@frappe.whitelist(methods=["POST"])
	def sync_now(self):
		frappe.has_permission(self.doctype, "write", self.name, throw=True)
		frappe.enqueue(
			"finbyzai.hub.sitemap.sync_sitemap", queue="long", job_id=f"finbyzai_sitemap::{self.name}", deduplicate=True, enqueue_after_commit=True, name=self.name
		)
