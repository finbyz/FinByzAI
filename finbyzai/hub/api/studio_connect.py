"""Studio part 2, Connect and Engines (TASK41817): MCP servers, channels, API keys, engines.

A secret never comes back from here: MCP keys are write only, and an API key's full text is
returned once, by `create_api_key`, and never again.
"""

from __future__ import annotations

from typing import Any

import frappe
from frappe import _
from frappe.utils import cint

from finbyzai.hub.api.studio import LIMIT, _values, hub_user
from finbyzai.permission_messages import check_doc_permission, require_list_permission

# --- MCP servers -----------------------------------------------------------------------


@frappe.whitelist(methods=["GET"])
def list_mcp_servers() -> list[dict]:
	hub_user()
	servers = frappe.get_list(
		"MCP Server",
		fields=["name", "title", "enabled", "url", "auth_type", "engine", "last_synced_on", "sync_error"],
		order_by="title asc",
		limit=LIMIT,
	)
	for server in servers:
		doc = frappe.get_doc("MCP Server", server.name)
		server.update(
			tools=[{"tool_name": t.tool_name, "enabled": t.enabled, "requires_approval": t.requires_approval, "read_only": t.read_only_hint, "description": (t.description or "")[:200]} for t in doc.tools],
			signed_in=any(row.user == frappe.session.user for row in doc.user_tokens),
			has_key=bool(doc.get_password("api_key", raise_exception=False)) if doc.auth_type in ("API Key Header", "Bearer Token") else None,
		)
	return servers


@frappe.whitelist(methods=["POST"])
def save_mcp_server(values: str | dict, name: str | None = None) -> dict:
	hub_user()
	data = _values(values)
	if name:
		doc = frappe.get_doc("MCP Server", name)
		check_doc_permission(doc, "write")
	else:
		doc = frappe.new_doc("MCP Server")
		check_doc_permission(doc, "create")
	for field in ("title", "url", "auth_type", "header_name", "enabled", "api_key"):
		if field in data and not (field == "api_key" and not data[field]):
			doc.set(field, data[field])
	doc.save() if name else doc.insert()
	return {"name": doc.name}


@frappe.whitelist(methods=["POST"])
def sync_mcp_server(server: str) -> dict:
	hub_user()
	frappe.get_doc("MCP Server", server).check_permission("write")
	from finbyzai.hub import mcp

	return mcp.sync_server(server)


@frappe.whitelist(methods=["POST"])
def set_mcp_tool(server: str, tool_name: str, requires_approval: int | None = None, enabled: int | None = None) -> dict:
	"""Approval and on/off per tool. A tool the server marks read only still keeps the admin's choice."""
	hub_user()
	doc = frappe.get_doc("MCP Server", server)
	check_doc_permission(doc, "write")
	row = next((t for t in doc.tools if t.tool_name == tool_name), None)
	if not row:
		frappe.throw(_("{0} has no tool {1}. Sync the server first.").format(server, tool_name), frappe.DoesNotExistError)
	if requires_approval is not None:
		row.requires_approval = 1 if cint(requires_approval) else 0
	if enabled is not None:
		row.enabled = 1 if cint(enabled) else 0
	doc.save()
	return {"tool_name": tool_name, "requires_approval": row.requires_approval, "enabled": row.enabled}


@frappe.whitelist(methods=["POST"])
def mcp_login_url(server: str) -> str:
	"""Where to send the user to sign in to an OAuth server."""
	hub_user()
	from finbyzai.hub import mcp_oauth

	return mcp_oauth.login_url(server)


@frappe.whitelist(methods=["POST"])
def mcp_sign_out(server: str) -> None:
	hub_user()
	from finbyzai.hub import mcp_oauth

	mcp_oauth.logout(server)


# --- channels --------------------------------------------------------------------------


@frappe.whitelist(methods=["GET"])
def list_channels() -> dict:
	"""Gateways, and the channel adapters installed engines provide (none until an engine adds one)."""
	hub_user()
	from finbyzai.hub import engines

	require_list_permission("Channel Gateway")
	gateways = frappe.get_list(
		"Channel Gateway",
		fields=["name", "gateway_name", "adapter", "enabled", "run_as", "default_agent", "default_workflow", "after_hours_mode"],
		order_by="gateway_name asc",
		limit=LIMIT,
	)
	adapters = [{"name": name, "title": entry.get("title") or name, "engine": entry.get("engine")} for name, entry in engines.channel_adapters().items()]
	waiting = {}
	if frappe.has_permission("Channel Outbox", "read"):
		pending = frappe.get_all("Channel Outbox", filters={"status": ("in", ["Queued", "Retry", "Ambiguous"])}, pluck="conversation", limit=5000)
		for conversation in pending:
			gateway = frappe.db.get_value("Channel Conversation", conversation, "gateway")
			waiting[gateway] = waiting.get(gateway, 0) + 1
	for gateway in gateways:
		gateway["outbox_waiting"] = waiting.get(gateway.name, 0)
	return {"gateways": gateways, "adapters": adapters}


# --- API keys --------------------------------------------------------------------------


@frappe.whitelist(methods=["GET"])
def list_api_keys() -> list[dict]:
	hub_user()
	require_list_permission("AI API Key")
	keys = frappe.get_list(
		"AI API Key",
		fields=["name", "label", "key_type", "enabled", "owner_user", "key_id", "expires_on", "last_used", "scope_chat", "scope_run_function", "scope_read_runs", "allowed_origins"],
		order_by="creation desc",
		limit=LIMIT,
	)
	for key in keys:
		doc = frappe.get_doc("AI API Key", key.name)
		key.update(agents=[row.agent for row in doc.allowed_agents], functions=[row.function for row in doc.allowed_functions])
	return keys


@frappe.whitelist(methods=["POST"])
def create_api_key(values: str | dict) -> dict:
	"""Make a key. The full key is in the answer once and is not kept anywhere readable."""
	hub_user()
	data = _values(values)
	doc = frappe.new_doc("AI API Key")
	check_doc_permission(doc, "create")
	doc.update(
		{
			"label": data.get("label"),
			"key_type": data.get("key_type") or "Secret",
			"owner_user": data.get("owner_user") or frappe.session.user,
			"enabled": 1,
			"scope_chat": cint(data.get("scope_chat", 1)),
			"scope_run_function": cint(data.get("scope_run_function")),
			"scope_read_runs": cint(data.get("scope_read_runs")),
			"allowed_origins": data.get("allowed_origins") or "",
			"expires_on": data.get("expires_on") or None,
		}
	)
	for agent in data.get("agents") or []:
		doc.append("allowed_agents", {"agent": agent})
	for function in data.get("functions") or []:
		doc.append("allowed_functions", {"function": function})
	doc.insert()
	return {"name": doc.name, "key": doc.flags.full_key, "key_id": doc.key_id}


@frappe.whitelist(methods=["POST"])
def revoke_api_key(name: str) -> dict:
	"""Switch a key off at once. It is kept, so its past calls still show who used it."""
	hub_user()
	doc = frappe.get_doc("AI API Key", name)
	check_doc_permission(doc, "write")
	doc.enabled = 0
	doc.save()
	return {"name": name, "enabled": 0}


@frappe.whitelist(methods=["GET"])
def embed_snippet(key: str, agent: str) -> dict:
	"""The script tag for the chat widget. Only a public key is embedded in a web page."""
	hub_user()
	doc = frappe.get_doc("AI API Key", key)
	check_doc_permission(doc, "read")
	if doc.key_type != "Public":
		frappe.throw(_("Only a public key can be placed in a web page."), frappe.ValidationError)
	src = frappe.utils.get_url("/assets/finbyzai/js/finbyzai_widget.js")
	return {"snippet": f'<script src="{src}"\n  data-agent="{agent}"\n  data-key="{doc.key_id}" async></script>'}


# --- engines ---------------------------------------------------------------------------


@frappe.whitelist(methods=["GET"])
def studio_pages() -> list[dict[str, Any]]:
	"""The engine pages this user may open, with the module Studio loads for each."""
	hub_user()
	from finbyzai.hub import engines

	return engines.studio_pages()


@frappe.whitelist(methods=["GET"])
def engine_overview() -> list[dict[str, Any]]:
	"""Installed engines with version, status, spend, settings and the Studio pages each provides."""
	hub_user()
	from finbyzai.hub import engines

	rows = engines.list_engines()
	for row in rows:
		if row.get("settings_doctype") and frappe.db.exists("DocType", row["settings_doctype"]):
			row["settings_link"] = f"/app/{frappe.scrub(row['settings_doctype']).replace('_', '-')}"
	return rows
