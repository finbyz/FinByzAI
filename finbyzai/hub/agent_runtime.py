"""Run-time side of Agent Automations (TASK41811).

- two workflow steps the compiled graph uses: `action.agent_automation_input` (the output
  of the automation before it in a chain) and `action.agent_automation_note` (one
  timeline comment with the result, the cost and a link to the run),
- chaining: when a run of an automation completes, automations that name it in
  "Run After" are enrolled for the same record, within a cost limit,
- the Run button on forms and lists, with background bulk runs and progress,
- saving a finished Flow Run as a draft workflow.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import frappe
from frappe import _
from frappe.utils import cint, flt, escape_html

CHAIN_PREFIX = "CHAIN:"
AGENT_NODE = "agent-action"
INLINE_LIMIT = 5  # more records than this run in the background
BULK_LIMIT = 500
PROGRESS_KEY = "finbyzai_automation_bulk"
SUMMARY_LIMIT = 400


# --- workflow steps ------------------------------------------------------------------


def execute_input(run, token, node, record, value_record, outputs) -> dict:
	"""The previous automation's answer, as outputs[<this step>].previous."""
	previous_run = _previous_run(run.source)
	return {"status": "COMPLETE", "output": {"previous": _answer_of(previous_run) if previous_run else None, "chain_id": _chain(run.name)[-1]}}


def execute_note(run, token, node, record, value_record, outputs) -> dict:
	"""One comment on the record: result, cost and the run."""
	config = node.get("config") or {}
	title = frappe.db.get_value("Agent Automation", config.get("automation"), "title") or config.get("automation")
	title = escape_html(title)
	cost, calls = run_cost(run.name)
	link = f'<a href="/app/automation-run/{run.name}">{run.name}</a>'
	if config.get("ok"):
		answer = _summary(_find_answer(outputs))
		text = _("Agent automation {0} finished. {1}").format(frappe.bold(title), answer)
	else:
		text = _("Agent automation {0} could not finish. Open the run to see why.").format(frappe.bold(title))
	text += "<br>" + _("Cost {0} for {1} model calls. Run {2}.").format(f"{cost:.4f}", calls, link)
	frappe.get_doc(
		{
			"doctype": "Comment",
			"comment_type": "Info",
			"reference_doctype": run.record_doctype,
			"reference_name": run.record_name,
			"content": text,
		}
	).insert(ignore_permissions=True)
	return {"status": "COMPLETE", "output": {"comment": True, "cost": cost, "model_calls": calls}}


def _find_answer(outputs: dict) -> Any:
	step = outputs.get(AGENT_NODE) or {}
	return step.get("answer") if "answer" in step else step.get("output")


def _summary(value: Any) -> str:
	if value is None:
		return ""
	text = value if isinstance(value, str) else json.dumps(value, default=str)
	return frappe.utils.escape_html(text[:SUMMARY_LIMIT]) + ("..." if len(text) > SUMMARY_LIMIT else "")


# --- cost and chains ------------------------------------------------------------------


def run_cost(run_name: str) -> tuple[float, int]:
	"""(cost, model calls) of one workflow run: AI Calls stamped with the run, and those of
	the Flow runs its agent steps started."""
	flow_runs = _flow_runs(run_name)
	filters = [["AI Call", "workflow_run", "=", run_name]]
	rows = frappe.get_all("AI Call", filters=filters, fields=["cost"])
	if flow_runs:
		rows += frappe.get_all("AI Call", filters={"flow_run": ("in", flow_runs)}, fields=["cost"])
	return sum(flt(row.cost) for row in rows), len(rows)


def _flow_runs(run_name: str) -> list[str]:
	found = []
	for result in frappe.get_all("Automation Effect Ledger", filters={"run": run_name}, pluck="result_json"):
		try:
			flow_run = (json.loads(result or "{}") or {}).get("flow_run")
		except ValueError:
			continue
		if flow_run:
			found.append(flow_run)
	return found


def _previous_run(source: str | None) -> str | None:
	return source[len(CHAIN_PREFIX) :] if source and source.startswith(CHAIN_PREFIX) else None


def _chain(run_name: str) -> list[str]:
	"""The runs of a chain, newest first, ending at the first."""
	runs = [run_name]
	for _step in range(10):
		previous = _previous_run(frappe.db.get_value("Automation Run", runs[-1], "source"))
		if not previous or previous in runs:
			break
		runs.append(previous)
	return runs


def chain_cost(run_name: str) -> float:
	return sum(run_cost(name)[0] for name in _chain(run_name))


def _answer_of(run_name: str) -> Any:
	events = frappe.get_all(
		"Automation Run Event",
		filters={"run": run_name, "event_type": "NODE_COMPLETED", "node_id": AGENT_NODE},
		fields=["payload_json"],
		order_by="creation desc",
		limit=1,
	)
	if not events:
		return None
	try:
		payload = json.loads(events[0].payload_json or "{}")
	except ValueError:
		return None
	return payload.get("answer") if "answer" in payload else payload.get("output")


def on_run_completed(run) -> None:
	"""Called by the workflow engine when a run completes. Never raises."""
	try:
		_chain_next(run)
	except Exception:
		frappe.log_error(title="Agent automation chain failed")


def _chain_next(run) -> None:
	automation = frappe.db.get_value("Agent Automation", {"workflow": run.workflow}, "name")
	if not automation:
		return
	from finbyzai.workflow_builder import engine

	followers = frappe.get_all(
		"Agent Automation",
		filters={"chain_after": automation, "enabled": 1, "status": "Active"},
		fields=["name", "title", "workflow", "chain_max_cost"],
	)
	if not followers:
		return
	spent = chain_cost(run.name)
	for follower in followers:
		if follower.chain_max_cost and spent >= flt(follower.chain_max_cost):
			engine._timeline_note(
				run.record_doctype,
				run.record_name,
				_("Automation {0} did not start: the chain has cost {1}, the limit is {2}.").format(
					follower.title, f"{spent:.4f}", follower.chain_max_cost
				),
			)
			continue
		engine.enroll(
			follower.workflow,
			run.record_doctype,
			run.record_name,
			source=f"{CHAIN_PREFIX}{run.name}",
			occurrence_key=f"chain:{run.name}:{follower.name}"[:140],
			recursion_depth=len(_chain(run.name)),
		)


# --- buttons --------------------------------------------------------------------------


def _may_run(row) -> bool:
	if row.agent:
		return bool(frappe.has_permission("Flow Agent", "read", row.agent))
	return bool(frappe.has_permission("AI Function", "read", row.ai_function))


@frappe.whitelist(methods=["GET", "POST"])  # Desk frappe.xcall sends POST
def button_automations(doctype: str) -> list[dict[str, Any]]:
	"""Automations that show a Run button for `doctype` and that the user may run."""
	rows = frappe.get_all(
		"Agent Automation",
		filters={"primary_doctype": doctype, "enabled": 1, "show_buttons": 1, "status": "Active"},
		fields=["name", "title", "agent", "ai_function"],
		order_by="title asc",
	)
	return [{"name": row.name, "title": row.title} for row in rows if _may_run(row)]


@frappe.whitelist(methods=["POST"])
def run_for_records(automation: str, record_names: str | list, idempotency_key: str | None = None) -> dict[str, Any]:
	"""Run one automation on the given records. Up to INLINE_LIMIT run now; more go to a
	background job whose progress `bulk_status` reports."""
	names = frappe.parse_json(record_names) if isinstance(record_names, str) else record_names
	if not isinstance(names, list) or not names or len(names) > BULK_LIMIT:
		frappe.throw(_("Select between 1 and {0} records.").format(BULK_LIMIT))
	names = [str(name) for name in dict.fromkeys(names)]
	row = frappe.db.get_value(
		"Agent Automation",
		automation,
		["name", "title", "agent", "ai_function", "workflow", "primary_doctype", "enabled", "status", "show_buttons"],
		as_dict=True,
	)
	if not row or not row.enabled or row.status != "Active" or not row.show_buttons:
		frappe.throw(_("This automation has no Run button."), frappe.PermissionError)
	if not _may_run(row):
		frappe.throw(_("You may not use the agent of this automation."), frappe.PermissionError)
	user = frappe.session.user
	key = _scope_key(user, idempotency_key or f"btn-{frappe.generate_hash(length=10)}")
	if len(names) <= INLINE_LIMIT:
		return {"queued": False, **_enroll_records(row, names, key)}
	_set_progress(key, {"total": len(names), "done": 0, "enrolled": 0, "skipped": 0, "finished": False, "user": user})
	frappe.enqueue(
		"finbyzai.hub.agent_runtime.run_in_background",
		queue="long",
		automation=row.name,
		names=names,
		key=key,
		user=user,
		enqueue_after_commit=True,
	)
	return {"queued": True, "key": key, "count": len(names)}


def _scope_key(user: str, key: str) -> str:
	"""An idempotency/progress key scoped to the user who started it, so two different
	users can never collide on, or observe, each other's progress key."""
	return f"{user}:{key}"[:100]


def run_in_background(automation: str, names: list[str], key: str, user: str | None = None) -> None:
	# user defaults for jobs queued by 16.2.1, which did not pass it (enqueue keeps the session user)
	user = user or frappe.session.user
	row = frappe.db.get_value(
		"Agent Automation",
		automation,
		["name", "title", "agent", "ai_function", "workflow", "primary_doctype", "enabled", "status"],
		as_dict=True,
	)
	if not row or not row.enabled or row.status != "Active":
		# The automation was disabled or deactivated after this job was queued (TOCTOU):
		# refuse to run it now, rather than trust the state it had when enqueued.
		frappe.log_error(
			title="Agent automation run_in_background refused",
			message=f"{automation} is disabled or inactive; its queued background run was skipped.",
		)
		_set_progress(key, {"total": len(names), "done": 0, "enrolled": 0, "skipped": len(names), "finished": True, "user": user, "refused": True})
		return
	state = {"total": len(names), "done": 0, "enrolled": 0, "skipped": 0, "reasons": [], "finished": False, "user": user}
	for start in range(0, len(names), 20):
		batch = names[start : start + 20]
		result = _enroll_records(row, batch, key)
		state["done"] += len(batch)
		state["enrolled"] += result["enrolled"]
		state["skipped"] += result["skipped_count"]
		state["reasons"] = (state["reasons"] + [item["reason"] for item in result["skipped"]])[:5]
		_set_progress(key, state)
		frappe.publish_progress(
			state["done"] * 100 / state["total"],
			title=_("Running {0}").format(row.title),
			description=_("{0} of {1} records").format(state["done"], state["total"]),
		)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit (background job, one batch at a time)
	state["finished"] = True
	_set_progress(key, state)


@frappe.whitelist(methods=["GET", "POST"])  # Desk frappe.xcall sends POST
def bulk_status(key: str) -> dict[str, Any]:
	state = frappe.cache.get_value(f"{PROGRESS_KEY}:{key}") or {}
	if not state:
		return {}
	owner = state.get("user")
	if owner and owner != frappe.session.user and "System Manager" not in frappe.get_roles(frappe.session.user):
		raise frappe.PermissionError(_("You may not see another user's run progress."))
	return {k: v for k, v in state.items() if k != "user"}


def _set_progress(key: str, state: dict) -> None:
	frappe.cache.set_value(f"{PROGRESS_KEY}:{key}", dict(state), expires_in_sec=3600)


def _occurrence_key(key: str, name: str) -> str:
	"""A stable, collision-free occurrence key: truncating `f"{key}:{name}"` to 140 chars
	let two distinct long record names collapse onto the same key, so hash instead."""
	return hashlib.sha256(f"{key}:{name}".encode()).hexdigest()


def _enroll_records(row, names: list[str], key: str) -> dict[str, Any]:
	from finbyzai.workflow_builder import engine

	enrolled, skipped = 0, []
	for name in names:
		try:
			frappe.get_doc(row.primary_doctype, name).check_permission("read")
			run = engine.enroll(
				row.workflow,
				row.primary_doctype,
				name,
				source="MANUAL",
				occurrence_key=_occurrence_key(key, name),
				skip_limits=("concurrency",),
			)
		except Exception as exc:
			frappe.log_error(
				title="Agent automation enroll failed",
				message=f"{row.name} on {row.primary_doctype} {name}: {exc}",
			)
			skipped.append(
				{"record": name, "reason": _("Could not run this automation on {0}. See Error Log for details.").format(name)}
			)
			continue
		if run:
			enrolled += 1
		else:
			skipped.append({"record": name, "reason": _skip_reason(row.workflow, name)})
	return {"enrolled": enrolled, "skipped": skipped[:50], "skipped_count": len(skipped)}


SKIP_REASONS = {
	"AUTOMATION_DEBOUNCED": "Ran on this record a moment ago",
	"AUTOMATION_RATE_LIMIT": "The hourly run limit is reached",
	"AUTOMATION_CONCURRENCY_LIMIT": "Too many runs are open",
	"PREVIOUS_RUN_ACTIVE": "A run for this record is still open",
}


def _skip_reason(workflow: str, record_name: str) -> str:
	code = frappe.db.get_value(
		"Automation Enrollment Decision",
		{"workflow": workflow, "record_name": record_name},
		"reason_code",
		order_by="creation desc",
	)
	return _(SKIP_REASONS.get(code, "Not eligible")) + (f" ({code})" if code else "")


# --- save a finished run as a workflow --------------------------------------------------


@frappe.whitelist(methods=["POST"])
def save_run_as_workflow(flow_run: str, title: str | None = None, primary_doctype: str | None = None, run_as: str | None = None) -> dict[str, Any]:
	"""A DRAFT workflow that repeats the tool calls of a finished Flow Run, one step each,
	with no AI inside. A person reviews and publishes it. Tool calls that have no workflow
	step become a comment step telling the reviewer what to replace."""
	from finbyzai.workflow_builder import authoring, registry

	registry.require_builder()
	run = frappe.get_doc("Flow Run", flow_run)
	run.check_permission("read")
	if run.status != "Completed":
		frappe.throw(_("Only a completed run can be saved as a workflow."))
	doctype = primary_doctype or run.reference_doctype
	if not doctype or doctype == "Automation Effect Ledger":
		frappe.throw(_("Choose the record type the workflow is for."))
	calls = json.loads(run.tool_calls or "[]")
	if not calls:
		frappe.throw(_("This run called no tools, so there is nothing to repeat."))
	user = run_as or frappe.session.user
	graph, unmapped = _graph_from_calls(calls, doctype, user)
	created = authoring.create_workflow_record(title or _("From run {0}").format(flow_run), doctype, execution_user=user)
	saved = authoring.save_workflow_draft(created["workflow"], created["draft_revision"], graph, {"reenrollment": "AFTER_COMPLETION"})
	return {"workflow": created["workflow"], "steps": len(calls), "unmapped": unmapped, "validation": saved["validation"]}


def _graph_from_calls(calls: list[dict], doctype: str, run_as: str) -> tuple[dict, list[str]]:
	nodes = [{"id": "trigger-1", "type": "trigger.manual", "type_version": 1, "config": {}}]
	edges, unmapped, previous, handle = [], [], "trigger-1", "default"
	for index, call in enumerate(calls, start=1):
		node_id = f"step-{index}"
		node = _node_for_call(call, run_as)
		if node is None:
			unmapped.append(call["name"])
			node = {
				"type": "action.add_comment",
				"config": {"content": f"TODO: replace this with a step for the tool {call['name']} (it was called with {json.dumps(call.get('arguments') or {}, default=str)[:300]})."},
			}
		nodes.append({"id": node_id, "type_version": 1, **node})
		edges.append({"id": f"e-{index}", "source": previous, "source_handle": handle, "target": node_id})
		previous, handle = node_id, "success" if node["type"] == "action.mcp_tool" else "default"
	for index, node in enumerate(nodes):
		node["position"] = {"x": 120, "y": 160 + 180 * index}
	return {"schema_version": 1, "primary_doctype": doctype, "start_node_id": "trigger-1", "nodes": nodes, "edges": edges}, unmapped


def _node_for_call(call: dict, run_as: str) -> dict | None:
	tool = frappe.db.get_value("MCP Server Tool", {"flow_tool": call.get("name"), "parenttype": "MCP Server"}, ["parent", "tool_name"], as_dict=True)
	if tool:
		return {
			"type": "action.mcp_tool",
			"config": {"server": tool.parent, "tool": tool.tool_name, "arguments": call.get("arguments") or {}, "run_as": run_as},
		}
	return None
