"""Studio part 2, Automations (TASK41817): list, builder, prompt preview and a dry-run test.

An Agent Automation compiles to a workflow when it is enabled. The builder saves it switched
off, "Test on a record" simulates the compiled graph without a model call or a write, and
only then is it enabled.
"""

from __future__ import annotations

import json
from typing import Any

import frappe
from frappe import _
from frappe.utils import cint
from finbyzai.permission_messages import can_list, check_doc_permission, require_permission

from finbyzai.hub.api.studio import LIMIT, _values, hub_user
from finbyzai.workflow_builder.flow_steps import FORBIDDEN_ROLES, FORBIDDEN_RUN_AS

FORM_FIELDS = (
	"title", "primary_doctype", "run_as", "agent", "ai_function", "prompt_template", "function_input",
	"debounce_seconds", "max_runs_per_hour", "max_concurrent_runs", "show_buttons", "chain_after", "chain_max_cost",
	"workflow",
)
JSON_FIELDS = {"when_json": [], "then_json": [], "field_mapping": {}}
RECENT_RUNS = 30  # the cost column covers this many of the latest runs


def _loads(value: Any, default: Any) -> Any:
	if isinstance(value, (list, dict)):
		return value
	try:
		return json.loads(value) if value else default
	except ValueError:
		return default


def _when_text(when: list[dict]) -> str:
	if not when:
		return "Started by hand"
	labels = {
		"trigger.document_insert": "A record is created",
		"trigger.document_change": "A record changes",
		"trigger.event": "An event happens",
		"trigger.filter_criteria": "A record matches",
		"trigger.schedule": "On a schedule",
		"trigger.webhook": "A webhook is called",
	}
	return ", ".join(dict.fromkeys(labels.get(item.get("type"), item.get("type") or "") for item in when))


@frappe.whitelist(methods=["GET"])
def list_automations() -> list[dict]:
	hub_user()
	rows = frappe.get_list(
		"Agent Automation",
		fields=["name", "title", "enabled", "status", "agent", "ai_function", "primary_doctype", "when_json", "workflow", "last_error", "modified"],
		order_by="modified desc",
		limit=LIMIT,
	)
	for row in rows:
		runs = (
			frappe.get_all(
				"Automation Run",
				filters={"workflow": row.workflow},
				fields=["name", "started_at"],
				order_by="started_at desc",
				limit=RECENT_RUNS,
			)
			if row.workflow
			else []
		)
		from finbyzai.hub import agent_runtime

		row.update(
			when=_when_text(_loads(row.pop("when_json"), [])),
			target=row.agent or row.ai_function,
			runs=frappe.db.count("Automation Run", {"workflow": row.workflow}) if row.workflow else 0,
			last_fired=runs[0].started_at if runs else None,
			cost_recent=round(sum(agent_runtime.run_cost(run.name)[0] for run in runs), 6),
		)
	return rows


@frappe.whitelist(methods=["GET"])
def get_automation(name: str) -> dict:
	hub_user()
	doc = frappe.get_doc("Agent Automation", name)
	check_doc_permission(doc, "read")
	out = {field: doc.get(field) for field in FORM_FIELDS}
	out.update(
		name=doc.name,
		enabled=doc.enabled,
		status=doc.status,
		last_error=doc.last_error,
		can_write=bool(doc.has_permission("write")),
		webhook_url=_webhook_url(doc),
		**{key: _loads(doc.get(key), default) for key, default in JSON_FIELDS.items()},
	)
	return out


def _webhook_url(doc) -> str | None:
	"""The address and secret live on the workflow's webhook trigger. Studio shows the address only."""
	if not doc.workflow:
		return None
	return frappe.utils.get_url(f"/api/method/finbyzai.workflow_builder.api.signal_event?workflow={doc.workflow}")


@frappe.whitelist(methods=["GET"])
def automation_options() -> dict:
	"""What the builder's pickers list."""
	hub_user()
	privileged = frappe.get_all("Has Role", filters={"parenttype": "User", "role": ("in", list(FORBIDDEN_ROLES))}, pluck="parent")
	return {
		"agents": frappe.get_list("Flow Agent", filters={"enabled": 1}, fields=["name", "title"], limit=LIMIT) if can_list("Flow Agent") else [],
		"functions": frappe.get_list("AI Function", fields=["name", "title"], limit=LIMIT) if frappe.has_permission("AI Function", "read") else [],
		"automations": frappe.get_list("Agent Automation", fields=["name", "title", "primary_doctype"], limit=LIMIT) if can_list("Agent Automation") else [],
		"workflows": frappe.get_list("Automation Workflow", fields=["name", "title"], limit=LIMIT) if frappe.has_permission("Automation Workflow", "read") else [],
		"users": frappe.get_all("User", filters={"enabled": 1, "user_type": "System User", "name": ("not in", [*FORBIDDEN_RUN_AS, *privileged])}, fields=["name", "full_name"], order_by="name", limit=LIMIT),
	}


@frappe.whitelist(methods=["POST"])
def save_automation(values: str | dict, name: str | None = None) -> dict:
	"""Create or change an automation. It is saved switched off; `set_automation_enabled` turns it on."""
	hub_user()
	data = _values(values)
	if name:
		doc = frappe.get_doc("Agent Automation", name)
		check_doc_permission(doc, "write")
	else:
		doc = frappe.new_doc("Agent Automation")
		check_doc_permission(doc, "create")
	for field in FORM_FIELDS:
		if field in data and field != "workflow":
			doc.set(field, data[field] if data[field] != "" else None)
	for key, default in JSON_FIELDS.items():
		if key in data:
			doc.set(key, json.dumps(_loads(data[key], default)))
	if "when_json" in data and not doc.is_new() and doc.enabled:
		doc.enabled = 0  # a changed definition is tested again before it runs
	doc.save() if name else doc.insert()
	return get_automation(doc.name)


@frappe.whitelist(methods=["POST"])
def set_automation_enabled(name: str, enabled: int) -> dict:
	hub_user()
	doc = frappe.get_doc("Agent Automation", name)
	check_doc_permission(doc, "write")
	doc.enabled = 1 if cint(enabled) else 0
	doc.save()
	return get_automation(name)


@frappe.whitelist(methods=["GET"])
def sample_records(doctype: str, search: str | None = None) -> list[dict]:
	hub_user()
	require_permission(doctype, "read")
	meta = frappe.get_meta(doctype)
	fields = ["name"] + ([meta.title_field] if meta.title_field and meta.title_field != "name" else [])
	return frappe.get_list(doctype, fields=fields, or_filters={"name": ("like", f"%{search}%")} if search else None, order_by="modified desc", limit=10)


def _record(doctype: str, record_name: str):
	record = frappe.get_doc(doctype, record_name)
	check_doc_permission(record, "read")
	return record


@frappe.whitelist(methods=["POST"])
def preview_prompt(doctype: str, record_name: str, template: str) -> dict:
	"""The prompt as the agent would see it for one record."""
	hub_user()
	require_permission("Agent Automation", "write")
	from finbyzai.workflow_builder.flow_steps import _render

	record = _record(doctype, record_name)
	return {"prompt": _render(template, record, {})}


@frappe.whitelist(methods=["POST"])
def test_automation(values: str | dict, record_name: str) -> dict:
	"""A dry run on one record: the rendered prompt and the path the workflow would take. It makes
	no model call and writes nothing, so it costs nothing. Whether the agent's answer is good is
	checked by running the agent itself, from Open chat on its page."""
	hub_user()
	require_permission("Agent Automation", "write")
	from finbyzai.finbyzai_hub.doctype.agent_automation import agent_automation as form
	from finbyzai.workflow_builder import engine
	from finbyzai.workflow_builder.flow_steps import _render
	from finbyzai.workflow_builder.schema import validate_graph

	data = _values(values)
	doc = frappe.new_doc("Agent Automation")
	for field in FORM_FIELDS:
		if field in data and field != "workflow":
			doc.set(field, data[field] if data[field] != "" else None)
	for key, default in JSON_FIELDS.items():
		doc.set(key, json.dumps(_loads(data.get(key), default)))
	doc.name = data.get("name") or "dry-run"
	form._check_definition(doc)  # the same checks as a save
	record = _record(doc.primary_doctype, record_name)
	if not frappe.has_permission(doc.primary_doctype, "read", doc=record, user=doc.run_as):
		frappe.throw(_("{0} cannot read this record.").format(doc.run_as), frappe.PermissionError)
	graph = form._graph(doc)
	validation = validate_graph(graph, primary_doctype=doc.primary_doctype)
	if not validation["valid"]:
		return {"valid": False, "issues": validation["issues"], "prompt": None, "path": []}
	result = engine.simulate_graph(validation["graph"], record, execution_user=doc.run_as)
	return {
		"valid": True,
		"issues": [],
		"prompt": _render(doc.prompt_template, record, {}),
		"path": result.get("path", []),
		"mutated": bool(result.get("mutated")),
		"note": _("Dry run. No model was called and nothing was written."),
	}
