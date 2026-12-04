import frappe
from frappe import _
from frappe.model.document import Document

FORBIDDEN_ROLES = {"System Manager"}


class ChannelGateway(Document):
	def validate(self):
		self.check_adapter()
		self.check_service_user()
		if self.handoff_target == "ToDo" and not self.handoff_user:
			frappe.throw(_("Choose who a hand-off ToDo is assigned to."))

	def check_adapter(self):
		from finbyzai.hub import channels

		if self.enabled:
			channels.get_adapter(self.adapter)  # throws when no active engine declares it

	def check_service_user(self):
		if self.run_as in ("Administrator", "Guest"):
			frappe.throw(_("Run As must be a named service user, not {0}.").format(self.run_as))
		if FORBIDDEN_ROLES & set(frappe.get_roles(self.run_as)):
			frappe.throw(_("The service user must not have the System Manager role."))
