"""Whitelisted hub methods. Studio and Desk call only these, never Flow doctypes directly."""

from __future__ import annotations

import json

import frappe
from frappe import _

from finbyzai.hub import functions
from finbyzai.permission_messages import require_permission

USER_ROLES = {"FinByzAI User", "FinByzAI Manager", "System Manager"}
LONG_CALL_SECONDS = 20


def require_hub_user() -> None:
	if not USER_ROLES & set(frappe.get_roles()):
		frappe.throw(_("You need the FinByzAI User role."), frappe.PermissionError)


@frappe.whitelist(methods=["POST"])
def run_function(
	name: str, inputs: str | dict | None = None, reference_doctype: str | None = None, reference_name: str | None = None
) -> dict:
	"""Run AI Function `name`. A function with a timeout over 20 seconds runs in a background
	job; the reply then has `job_id`, and `function_result(job_id)` gives the result later."""
	require_hub_user()
	require_permission("AI Function", "read", doc=name)
	if reference_doctype and reference_name:
		require_permission(reference_doctype, "read", doc=reference_name)
	values = _inputs(inputs)
	if (frappe.db.get_value("AI Function", name, "timeout") or 60) > LONG_CALL_SECONDS:
		job_id = f"finbyzai_function::{frappe.generate_hash(length=12)}"
		frappe.enqueue(
			"finbyzai.hub.api.run_function_job",
			queue="long",
			job_id=job_id,
			name=name,
			inputs=values,
			reference_doctype=reference_doctype,
			reference_name=reference_name,
			cache_key=job_id,
			user=frappe.session.user,
		)
		return {"job_id": job_id}
	return functions.run_function(name, values, reference_doctype=reference_doctype, reference_name=reference_name)


def run_function_job(name, inputs, reference_doctype, reference_name, cache_key, user) -> None:
	try:
		result = functions.run_function(name, inputs, reference_doctype=reference_doctype, reference_name=reference_name)
	except Exception as exc:
		result = {"error": str(exc)}
	frappe.cache.set_value(cache_key, {"user": user, **result}, expires_in_sec=3600)


@frappe.whitelist(methods=["GET"])
def function_result(job_id: str) -> dict | None:
	"""The result of a background run, or None while it runs."""
	require_hub_user()
	result = frappe.cache.get_value(job_id)
	if result and result.get("user") != frappe.session.user:
		frappe.throw(_("Not your function run."), frappe.PermissionError)
	return result


def test_function(name: str, inputs: str) -> dict:
	"""For the Test button: runs now, and adds the call's tokens and cost."""
	require_hub_user()
	require_permission("AI Function", "write", doc=name)
	result = functions.run_function(name, _inputs(inputs))
	if result.get("ai_call"):
		call = frappe.db.get_value("AI Call", result["ai_call"], ["total_tokens", "cost"], as_dict=True)
		result.update(tokens=call.total_tokens, cost=call.cost)
	return result


def _inputs(inputs: str | dict | None) -> dict:
	if not inputs:
		return {}
	if isinstance(inputs, str):
		try:
			inputs = json.loads(inputs)
		except ValueError:
			frappe.throw(_("Inputs must be a JSON object."))
	if not isinstance(inputs, dict):
		frappe.throw(_("Inputs must be a JSON object."))
	return inputs


@frappe.whitelist(methods=["GET", "POST"])
def search_knowledge(kb: str, query: str, limit: int = 8) -> list[dict]:
	"""Passages from Flow knowledge base `kb`, for outside scripts (such as the SEO scripts
	that read Pinecone today)."""
	require_hub_user()
	require_permission("Flow Knowledge Base", "read", doc=kb)
	from finbyzai.hub import knowledge

	return knowledge.retrieve([kb], query, min(int(limit or 8), 30))


@frappe.whitelist(methods=["POST"])
def run_knowledge_tests(knowledge_base: str | None = None, agent: str | None = None) -> str:
	require_hub_user()
	require_permission("Knowledge Test Run", "read")
	from finbyzai.hub import knowledge_tests

	return knowledge_tests.start_run(knowledge_base=knowledge_base, agent=agent)


# FinByzAI Studio (TASK41816): the methods Studio calls, as finbyzai.hub.api.<name>
from finbyzai.hub.api.studio import (  # noqa: E402,F401
	add_knowledge_source,
	delete_knowledge_base,
	get_agent,
	get_knowledge_base,
	get_prompt,
	get_skill,
	list_agents,
	list_chunks,
	list_functions,
	list_knowledge_bases,
	list_models,
	list_prompts,
	list_skills,
	list_tools,
	open_chat,
	publish_prompt_version,
	save_agent,
	save_model,
	save_prompt_draft,
	save_provider,
	save_skill,
	set_tool_approval,
	studio_home,
	studio_search,
	test_model,
)


# FinByzAI Studio part 2 (TASK41817)
from finbyzai.hub.api.studio_automations import (  # noqa: E402,F401
	automation_options,
	get_automation,
	list_automations,
	preview_prompt,
	sample_records,
	save_automation,
	set_automation_enabled,
	test_automation,
)
from finbyzai.hub.api.studio_connect import (  # noqa: E402,F401
	create_api_key,
	embed_snippet,
	engine_overview,
	list_api_keys,
	list_channels,
	list_mcp_servers,
	mcp_login_url,
	mcp_sign_out,
	revoke_api_key,
	save_mcp_server,
	set_mcp_tool,
	studio_pages,
	sync_mcp_server,
)
from finbyzai.hub.api.studio_monitor import (  # noqa: E402,F401
	approvals_inbox,
	decide_approval,
	monitor_run,
	monitor_runs,
	set_kill_switch,
	usage_summary,
)
from finbyzai.hub.agent_runtime import save_run_as_workflow  # noqa: E402,F401
