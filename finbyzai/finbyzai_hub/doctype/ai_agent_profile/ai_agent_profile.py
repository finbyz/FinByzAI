import frappe
from frappe import _
from frappe.model.document import Document

# Flow's own tools that read or write anything the user may reach. A visitor's agent never has them.
GENERAL_TOOLS = {
	"read", "grep", "subagent", "web_fetch", "web_search", "find_doctypes", "describe",
	"find_apis", "describe_api", "read_records", "run_report", "search_docs",
}
GENERAL_PARTS = ("create_document", "update_document", "delete", "submit", "cancel", "sql", "python", "shell", "run_method", "call_method")


class AIAgentProfile(Document):
	def validate(self):
		if not self.engine:
			from finbyzai.hub import flow_bridge

			self.engine = flow_bridge.agent_app(self.agent)
		if self.widget_enabled:
			self.check_widget()

	def onload(self):
		self.set_onload("widget_script", frappe.utils.get_url("/assets/finbyzai/js/finbyzai_widget.js"))

	def on_update(self):
		if self.grounding_mode == "Strict" and self.has_value_changed("grounding_mode"):
			self._add_strict_rule()

	def check_widget(self):
		"""The chat widget gives strangers an agent: only a named key, a named low-power user,
		and an agent whose tools are all on an explicit, narrow list."""
		if not self.widget_key:
			frappe.throw(_("Choose the public key for the widget."))
		key = frappe.get_doc("AI API Key", self.widget_key)
		if key.key_type != "Public" or [row.agent for row in key.allowed_agents] != [self.agent]:
			frappe.throw(_("The widget key must be a public key for this agent alone."))
		self.check_run_as()
		self.check_tools()
		if self.widget_handoff and not self.widget_gateway:
			frappe.throw(_("Choose the gateway that receives a hand-off."))

	def check_run_as(self):
		user = self.widget_run_as
		if not user:
			frappe.throw(_("Choose the user visitor chats run as."))
		if user in ("Administrator", "Guest") or "System Manager" in frappe.get_roles(user):
			frappe.throw(_("Visitor chats must run as a named service user without the System Manager role."))

	def check_tools(self):
		allowed = {line.strip() for line in (self.widget_tools or "").splitlines() if line.strip()}
		if not allowed:
			frappe.throw(_("List the tools visitors may use."))
		agent_tools = {row.tool for row in frappe.get_doc("Flow Agent", self.agent).tools}
		for tool in allowed | agent_tools:
			short = tool.rsplit("/", 1)[-1]
			if short in GENERAL_TOOLS or any(part in short for part in GENERAL_PARTS):
				frappe.throw(_("{0} is a general tool. A visitor's agent may only have narrow tools.").format(tool))
		extra = agent_tools - allowed
		if extra:
			frappe.throw(_("The agent has tools that are not on the visitor list: {0}.").format(", ".join(sorted(extra))))

	def _add_strict_rule(self):
		"""Chats in Flow do not pass through grounded_input, so the rule goes into the agent's
		instructions. An agent declared in code keeps its own; its app must add the rule."""
		from finbyzai.hub.knowledge import STRICT_RULE

		agent = frappe.get_doc("Flow Agent", self.agent)
		if agent.is_system_generated:
			frappe.msgprint(
				_("{0} is declared in code. Add the strict rule to its instructions in {1}.").format(
					self.agent, agent.app
				),
				indicator="orange",
			)
			return
		if STRICT_RULE not in (agent.instructions or ""):
			agent.instructions = f"{agent.instructions or ''}\n\n{STRICT_RULE}".strip()
			agent.save()
