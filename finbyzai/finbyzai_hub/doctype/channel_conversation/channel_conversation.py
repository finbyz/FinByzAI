import frappe
from frappe.model.document import Document


class ChannelConversation(Document):
	@frappe.whitelist()
	def release_to_ai(self):
		"""A person is done: the AI answers the next message."""
		from finbyzai.hub.channels import handoff

		self.check_permission("write")
		handoff.release(self)
