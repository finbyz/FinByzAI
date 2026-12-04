import frappe
from frappe import _
from frappe.model.document import Document


class ChannelIdentityLink(Document):
	def validate(self):
		if self.status == "Verified" and self.staff and not (self.user_proof and self.channel_proof):
			frappe.throw(_("A staff link needs both proofs before it is verified."))
		if self.staff and self.link_doctype != "User":
			frappe.throw(_("A staff link points to a User."))
