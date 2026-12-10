import frappe
from frappe import _
from frappe.model.document import Document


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
		from finbyzai.workflow_builder.flow_steps import run_as_problems

		problems = run_as_problems(self.run_as, acting_user=frappe.session.user)
		if problems:
			frappe.throw(problems[0], frappe.ValidationError)
