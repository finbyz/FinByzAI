import frappe
from frappe import _
from frappe.model.document import Document


class MCPServer(Document):
	def validate(self):
		from finbyzai.hub.mcp_client import check_url

		check_url(self.url)
		if self.auth_type == "API Key Header" and not self.header_name:
			self.header_name = "X-API-Key"
		if self.auth_type in ("API Key Header", "Bearer Token") and not self.api_key:
			frappe.throw(_("Enter the key or token."), frappe.MandatoryError)

	def on_update(self):
		if self.flags.from_sync:
			return
		# an admin switched a tool or the server on or off, or changed approval
		from finbyzai.hub import mcp

		mcp.register_flow_tools(self)

	def on_trash(self):
		from finbyzai.hub import mcp

		for row in self.tools:
			mcp._remove_flow_tool(row.flow_tool)
