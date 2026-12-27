"""AI hub steps for the workflow engine (TASK41810).

Steps: Run Flow agent, AI Function, AI choice. Each is a registry node with an
`executor`, so the engine needs no special case. Long work never holds a worker:
a Flow agent run parks its token behind an Automation Effect Ledger row and the
Flow `on_complete` callback resumes it. A sweep ends runs that pass their timeout.
"""

import json
from typing import Any

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, flt, get_datetime, now_datetime

from . import hub_adapters
from .constants import RUN_TERMINAL_STATUSES
from .errors import AutomationError
from .safe_template import render

ON_COMPLETE = "finbyzai.workflow_builder.flow_steps.on_flow_run_complete"
FLOW_KIND = "flow_agent"
FORBIDDEN_RUN_AS = {"Administrator", "Guest"}
FORBIDDEN_ROLES = {"System Manager"}
# Roles every user has, so they never count as extra power.
BASELINE_ROLES = {"All", "Guest", "Desk User"}

FLOW_STATUS_HANDLE = {"Completed": "success", "Denied": "denied", "Failed": "failed"}


# ---------------------------------------------------------------- shared helpers


def run_as_problems(user: str | None, acting_user: str | None = None) -> list[str]:
	"""Why this user may not run an agent for a workflow. Empty list means allowed.

	`acting_user` is the person saving or publishing; they cannot hand out a role
	they do not hold themselves. At run time only the hard rules apply."""
	if not user:
		return [_("Choose the user the agent runs as.")]
	if user in FORBIDDEN_RUN_AS:
		return [_("The agent cannot run as {0}.").format(user)]
	if not frappe.db.get_value("User", user, "enabled"):
		return [_("The run-as user {0} is missing or disabled.").format(user)]
	roles = set(frappe.get_roles(user))
	if roles & FORBIDDEN_ROLES:
		return [_("The run-as user must not hold the System Manager role.")]
	if acting_user and acting_user != "Administrator":
		extra = roles - set(frappe.get_roles(acting_user)) - BASELINE_ROLES
		if extra:
			return [_("The run-as user holds roles you do not: {0}.").format(", ".join(sorted(extra)))]
	return []


def _render(template: Any, record, outputs: dict) -> str:
	return render(template, {"doc": record, "outputs": outputs})


def _config(node: dict) -> dict:
	return node.get("config") or {}


def _done(handle: str, output: dict) -> dict:
	return {"status": "COMPLETE", "handle": handle, "output": output}


def _function_failed(config: dict, exc: Exception) -> dict:
	if hub_adapters.is_budget_exceeded(exc):
		return _done("failure", {"status": "BUDGET_EXCEEDED", "error": str(exc)})
	if str(config.get("failure_mode") or "branch") == "branch":
		return _done("failure", {"status": "FAILED", "error": str(exc)[:500]})
	raise AutomationError(str(exc)) from exc


# ---------------------------------------------------------------- Run Flow agent


def execute_flow_agent(run, token, node, record, value_record, outputs) -> dict:
	"""Start a Flow agent run and park the token until Flow reports back."""
	from . import engine

	config = _config(node)
	agent = str(config.get("agent") or "").strip()
	if not agent:
		raise AutomationError(_("Choose the Flow agent to run."))
	problems = run_as_problems(config.get("run_as"))
	if problems:
		raise AutomationError(problems[0])
	request = {"type": node["type"], "agent": agent, "run_as": config.get("run_as"), "record_key": run.record_key}
	ledger, completed = engine._claim_effect(run, token, node, request)
	state = json.loads(ledger.result_json or "{}")
	if completed:
		return _done(state.get("handle", "success"), state)
	if state.get("flow_run"):
		return _waiting(ledger, state)  # a retry after a crash must not start a second agent run
	try:
		hub_adapters.check_budget(agent=agent, user=config.get("run_as"))
	except Exception as exc:
		if hub_adapters.is_budget_exceeded(exc):
			return _done("failed", {"status": "BUDGET_EXCEEDED", "error": str(exc)})
		raise
	due_at = add_to_date(now_datetime(), seconds=cint(config.get("timeout_seconds") or 600))
	# Saved before the start, so a fast callback always finds the row it needs.
	ledger.result_json = json.dumps({"kind": FLOW_KIND, "due_at": str(due_at), "node_id": node["id"]})
	ledger.save(ignore_permissions=True)
	try:
		flow_run = hub_adapters.start_agent_run(
			agent,
			_render(config.get("prompt"), value_record, outputs),
			run_as=config.get("run_as"),
			reference_doctype="Automation Effect Ledger",
			reference_name=ledger.name,
			on_complete=ON_COMPLETE,
		)
	except Exception as exc:
		if not hub_adapters.is_budget_exceeded(exc):
			raise
		# The bridge checks the budget again as it starts; nothing was started, so close the effect.
		output = {"status": "BUDGET_EXCEEDED", "error": str(exc)}
		ledger.status = "FAILED"
		ledger.result_json = json.dumps({**output, "handle": "failed"})
		ledger.completed_at = now_datetime()
		ledger.save(ignore_permissions=True)
		return _done("failed", output)
	state = {"kind": FLOW_KIND, "due_at": str(due_at), "node_id": node["id"], "flow_run": getattr(flow_run, "name", flow_run)}
	ledger.result_json = json.dumps(state)
	ledger.save(ignore_permissions=True)
	return _waiting(ledger, state)


def _waiting(ledger, state: dict) -> dict:
	return {"status": "WAIT_EXTERNAL", "output": {"effect": ledger.name, "flow_run": state.get("flow_run"), "status": "WAITING"}}


def _check_output_schema(value: Any, schema: dict | None) -> tuple[Any, str | None]:
	if not schema:
		return value, None
	try:
		data = json.loads(value) if isinstance(value, str) else value
	except ValueError:
		return value, _("The agent did not return valid JSON.")
	if not isinstance(data, dict):
		return value, _("The agent must return a JSON object.")
	missing = [key for key in schema.get("required") or [] if key not in data]
	if missing:
		return data, _("The agent output misses: {0}.").format(", ".join(missing))
	return data, None


def on_flow_run_complete(flow_run) -> None:
	"""Called by Flow with the finished Flow Run. Resumes the parked workflow token."""
	if getattr(flow_run, "reference_doctype", None) != "Automation Effect Ledger":
		return
	status = getattr(flow_run, "status", None)
	handle = FLOW_STATUS_HANDLE.get(status)
	if not handle:
		return  # Running or Paused: not finished yet
	output = {"flow_run": flow_run.name, "status": status.upper()}
	if handle != "success" and getattr(flow_run, "error", None):
		output["error"] = str(flow_run.error)[:500]
	if handle == "success":
		node_schema = _node_output_schema(flow_run.reference_name)
		value, problem = _check_output_schema(flow_run.output, node_schema)
		if problem:
			handle, output["error"] = "failed", str(problem)
		else:
			output["answer"] = value
	_resume(flow_run.reference_name, handle, output)


def _node_output_schema(ledger_name: str) -> dict | None:
	ledger = frappe.db.get_value("Automation Effect Ledger", ledger_name, ["run", "node_id"], as_dict=True)
	if not ledger:
		return None
	run = frappe.get_doc("Automation Run", ledger.run)
	graph = json.loads(frappe.db.get_value("Automation Workflow Version", run.workflow_version, "graph_json") or "{}")
	node = next((n for n in graph.get("nodes") or [] if n.get("id") == ledger.node_id), {})
	schema = _config(node).get("output_schema")
	return schema if isinstance(schema, dict) else None


def _resume(ledger_name: str, handle: str, output: dict) -> bool:
	"""Finish a parked Flow step once. A repeated callback does nothing."""
	from . import engine

	ledger = frappe.get_doc("Automation Effect Ledger", ledger_name, for_update=True)
	if ledger.status != "STARTED":
		return False
	token_name = frappe.db.get_value(
		"Automation Run Token",
		{"run": ledger.run, "node_id": ledger.node_id, "status": "WAITING"},
		"name",
		order_by="creation desc",
		for_update=True,
	)
	if not token_name:
		return False
	run = frappe.get_doc("Automation Run", ledger.run, for_update=True)
	token = frappe.get_doc("Automation Run Token", token_name, for_update=True)
	ledger.status = "COMPLETED" if handle == "success" else "FAILED"
	ledger.result_json = json.dumps({**json.loads(ledger.result_json or "{}"), **output, "handle": handle}, default=str)
	ledger.completed_at = now_datetime()
	ledger.save(ignore_permissions=True)
	if run.status in RUN_TERMINAL_STATUSES:
		return False
	version = frappe.get_doc("Automation Workflow Version", run.workflow_version)
	graph = json.loads(version.graph_json or "{}")
	engine._finish_or_continue(run, token, graph, _done(handle, output))
	return True


def expire_flow_waits(limit: int = 100) -> int:
	"""Scheduler: end Flow steps that passed their timeout, down the timed_out path."""
	if not frappe.db.table_exists("Automation Effect Ledger"):
		return 0
	rows = frappe.get_all(
		"Automation Effect Ledger",
		filters={"status": "STARTED", "result_json": ["like", f'%"kind": "{FLOW_KIND}"%']},
		fields=["name", "result_json"],
		order_by="creation asc",
		limit=limit,
	)
	expired = 0
	for row in rows:
		due_at = json.loads(row.result_json or "{}").get("due_at")
		if due_at and get_datetime(due_at) <= now_datetime():
			expired += int(_resume(row.name, "timed_out", {"status": "TIMED_OUT"}))
	return expired


# ---------------------------------------------------------------- AI Function


def execute_ai_function(run, token, node, record, value_record, outputs) -> dict:
	"""Run one hub AI Function. Branches success, low_confidence or failure."""
	config = _config(node)
	name = str(config.get("function") or "").strip()
	if not name:
		raise AutomationError(_("Choose the AI Function to run."))
	inputs = {key: _render(template, value_record, outputs) for key, template in (config.get("inputs") or {}).items()}
	try:
		with hub_adapters.ai_context(workflow_run=run.name):
			result = hub_adapters.run_function(name, inputs, reference_doctype=run.record_doctype, reference_name=run.record_name)
	except Exception as exc:
		return _function_failed(config, exc)
	confidence = result.get("confidence")
	output = {"output": result.get("output"), "confidence": confidence, "ai_call": result.get("ai_call")}
	if confidence is not None and flt(confidence) < flt(config.get("confidence_threshold") or 0):
		return _done("low_confidence", output)
	return _done("success", output)


# ---------------------------------------------------------------- AI choice

CHOICE_FUNCTION = "classify"


def choice_handles(config: dict) -> list[str]:
	return [str(path.get("handle")) for path in config.get("paths") or [] if path.get("handle")]


def execute_ai_choice(run, token, node, record, value_record, outputs) -> dict:
	"""The AI must pick one named path. Low confidence or an unknown pick goes to `uncertain`."""
	config = _config(node)
	paths = [path for path in config.get("paths") or [] if path.get("handle")]
	if len(paths) < 2:
		raise AutomationError(_("AI choice needs at least two paths."))
	inputs = {
		"text": _render(config.get("input"), value_record, outputs),
		"options": [{"name": path["handle"], "description": path.get("description") or path.get("label") or ""} for path in paths],
	}
	try:
		with hub_adapters.ai_context(workflow_run=run.name):
			result = hub_adapters.run_function(
				str(config.get("function") or CHOICE_FUNCTION),
				inputs,
				reference_doctype=run.record_doctype,
				reference_name=run.record_name,
			)
	except Exception as exc:
		return _function_failed(config, exc)
	picked = result.get("output")
	picked = picked.get("label") if isinstance(picked, dict) else picked
	confidence = flt(result.get("confidence"))
	output = {"choice": picked, "confidence": confidence, "ai_call": result.get("ai_call")}
	if picked not in {path["handle"] for path in paths} or confidence < flt(config.get("confidence_threshold") or 0.7):
		output["todo"] = _open_review_todo(run, config)
		return _done("uncertain", output)
	return _done(str(picked), output)


def _open_review_todo(run, config: dict) -> str | None:
	reviewer = str(config.get("reviewer") or "").strip()
	if not reviewer or not frappe.db.get_value("User", reviewer, "enabled"):
		return None
	todo = frappe.get_doc(
		{
			"doctype": "ToDo",
			"allocated_to": reviewer,
			"reference_type": run.record_doctype,
			"reference_name": run.record_name,
			"description": _("The AI could not choose a path with enough confidence. Please decide."),
			"priority": "Medium",
		}
	).insert(ignore_permissions=True)
	return todo.name


# ---------------------------------------------------------------- old "Understand with AI" config

LEGACY_MODE_TO_FUNCTION = {
	"summarize": "summarize",
	"classify_extract": "classify",
	"draft_reply": "draft",
	"grounded_answer": "answer",
}


def legacy_ai_generate_to_function(config: dict) -> dict:
	"""Map an old action.ai_generate config to AI Function config, so saved workflows can keep running."""
	return {
		"function": LEGACY_MODE_TO_FUNCTION.get(str(config.get("mode") or "summarize"), "summarize"),
		"inputs": {"prompt": str(config.get("user_prompt") or ""), "instructions": str(config.get("instructions") or "")},
		"confidence_threshold": flt(config.get("confidence_threshold") or 0),
		"failure_mode": "branch" if config.get("failure_mode") == "branch" else "fail_workflow",
	}
