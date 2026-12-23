"""Studio part 2, Monitor (TASK41817): Runs, Usage, Approvals and the kill switch.

Reads use frappe.get_list, so a person sees only what they may read. The approval list is the
exception: workflow approvals are shown to their reviewer or an Automation operator, as the
workflow engine already decides (see workflow_builder.approvals).
"""

from __future__ import annotations

import json
from typing import Any

import frappe
from frappe import _
from frappe.query_builder import Order
from frappe.query_builder.functions import Sum
from frappe.utils import add_days, cint, flt, nowdate

from finbyzai.hub.api.studio import LIMIT, hub_user
from finbyzai.permission_messages import check_doc_permission, require_permission

KINDS = ("flow", "workflow", "function")
PAGE = 50


def _json(value: Any) -> Any:
	try:
		return json.loads(value) if isinstance(value, str) and value else value
	except ValueError:
		return value


# --- runs ------------------------------------------------------------------------------


@frappe.whitelist(methods=["GET"])
def monitor_runs(
	kind: str | None = None,
	agent: str | None = None,
	engine: str | None = None,
	user: str | None = None,
	status: str | None = None,
	from_date: str | None = None,
	to_date: str | None = None,
	record: str | None = None,
	start: int = 0,
) -> dict:
	"""One timeline: Flow runs, workflow runs and AI Function calls, newest first."""
	hub_user()
	if kind and kind not in KINDS:
		frappe.throw(_("Kind must be one of {0}.").format(", ".join(KINDS)), frappe.ValidationError)
	rows: list[dict] = []
	if kind in (None, "flow"):
		rows += _flow_rows(agent, user, status, from_date, to_date, record)
	if kind in (None, "workflow") and not agent:
		rows += _workflow_rows(user, status, from_date, to_date, record)
	if kind in (None, "function") and not agent:
		rows += _function_rows(engine, user, status, from_date, to_date, record)
	rows.sort(key=lambda row: str(row["when"]), reverse=True)
	start = max(cint(start), 0)
	return {"rows": rows[start : start + PAGE], "has_more": len(rows) > start + PAGE}


def _range(filters: dict, field: str, from_date: str | None, to_date: str | None) -> None:
	if from_date and to_date:
		filters[field] = ("between", [from_date, add_days(to_date, 1)])
	elif from_date:
		filters[field] = (">=", from_date)
	elif to_date:
		filters[field] = ("<", add_days(to_date, 1))


def _flow_rows(agent, user, status, from_date, to_date, record) -> list[dict]:
	if not frappe.has_permission("Flow Run", "read"):
		return []
	filters: dict[str, Any] = {}
	if status:
		filters["status"] = status
	if user:
		filters["owner"] = user
	if record:
		filters["reference_name"] = record
	_range(filters, "creation", from_date, to_date)
	if agent:
		sessions = frappe.get_all("Flow Session", filters={"agent": agent}, pluck="name", limit=1000)
		if not sessions:
			return []
		filters["session"] = ("in", sessions)
	runs = frappe.get_list("Flow Run", filters=filters, fields=["name", "session", "status", "owner", "creation", "reference_doctype", "reference_name"], order_by="creation desc", limit=LIMIT)
	agents = {s.name: s.agent for s in frappe.get_all("Flow Session", filters={"name": ("in", [r.session for r in runs])}, fields=["name", "agent"])} if runs else {}
	costs = _costs("flow_run", [r.name for r in runs])
	return [
		{"kind": "flow", "name": r.name, "title": agents.get(r.session) or r.session, "agent": agents.get(r.session), "status": r.status, "user": r.owner, "when": r.creation,
		 "record": f"{r.reference_doctype} {r.reference_name}" if r.reference_name else None, "cost": costs.get(r.name, 0)}
		for r in runs
	]


def _workflow_rows(user, status, from_date, to_date, record) -> list[dict]:
	if not frappe.has_permission("Automation Run", "read"):
		return []
	filters: dict[str, Any] = {}
	if status:
		filters["status"] = status.upper()
	if user:
		filters["owner"] = user
	if record:
		filters["record_name"] = record
	_range(filters, "started_at", from_date, to_date)
	runs = frappe.get_list("Automation Run", filters=filters, fields=["name", "workflow", "status", "owner", "started_at", "record_doctype", "record_name"], order_by="started_at desc", limit=LIMIT)
	return [
		{"kind": "workflow", "name": r.name, "title": r.workflow, "agent": None, "status": r.status, "user": r.owner, "when": r.started_at,
		 "record": f"{r.record_doctype} {r.record_name}" if r.record_name else None, "cost": None}
		for r in runs
	]


def _function_rows(engine, user, status, from_date, to_date, record) -> list[dict]:
	if not frappe.has_permission("AI Call", "read"):
		return []
	filters: dict[str, Any] = {"source": ("in", ["AI Function"])}
	if engine:
		filters["engine"] = engine
	if user:
		filters["user"] = user
	if status:
		filters["status"] = status
	if record:
		filters["reference_name"] = record
	_range(filters, "call_date", from_date, to_date)
	calls = frappe.get_list("AI Call", filters=filters, fields=["name", "agent", "prompt_version", "model", "status", "user", "creation", "engine", "cost", "reference_doctype", "reference_name"], order_by="creation desc", limit=LIMIT)
	return [
		{"kind": "function", "name": c.name, "title": f"AI Function ({c.engine or 'hub'})", "agent": _function_agent(c), "status": c.status, "user": c.user, "when": c.creation,
		 "record": f"{c.reference_doctype} {c.reference_name}" if c.reference_name else None, "cost": flt(c.cost, 6)}
		for c in calls
	]


def _function_agent(call) -> str | None:
	"""The agent of an AI Function call. Calls logged without one still name their prompt ("resume_ranker-v2")."""
	return call.agent or (call.prompt_version or "").rsplit("-v", 1)[0] or None


def _costs(field: str, names: list[str]) -> dict[str, float]:
	if not names or not frappe.has_permission("AI Call", "read"):
		return {}
	totals: dict[str, float] = {}
	for row in frappe.get_all("AI Call", filters={field: ("in", names)}, fields=[field, "cost"], limit=20000):
		totals[row[field]] = totals.get(row[field], 0) + flt(row.cost)
	return {name: round(cost, 6) for name, cost in totals.items()}


@frappe.whitelist(methods=["GET"])
def monitor_run(kind: str, name: str) -> dict:
	"""One run for the detail page: input, output, tool calls, approvals, model calls and links."""
	hub_user()
	if kind == "flow":
		return _flow_detail(name)
	if kind == "workflow":
		return _workflow_detail(name)
	if kind == "function":
		return _function_detail(name)
	frappe.throw(_("Kind must be one of {0}.").format(", ".join(KINDS)), frappe.ValidationError)


def _calls_for(filters: dict) -> list[dict]:
	if not frappe.has_permission("AI Call", "read"):
		return []
	return frappe.get_list(
		"AI Call",
		filters=filters,
		fields=["name", "model", "purpose", "status", "input_tokens", "output_tokens", "total_tokens", "cost", "latency_ms", "error"],
		order_by="creation asc",
		limit=LIMIT,
	)


def _flow_detail(name: str) -> dict:
	run = frappe.get_doc("Flow Run", name)
	check_doc_permission(run, "read")
	return {
		"kind": "flow",
		"agent": frappe.db.get_value("Flow Session", run.session, "agent"),
		"name": run.name,
		"status": run.status,
		"input": run.input,
		"output": run.output,
		"error": run.error,
		"tool_calls": _json(run.tool_calls) or [],
		"approvals": _json(run.questions) or [],
		"usage": _json(run.usage),
		"ai_calls": _calls_for({"flow_run": name}),
		"record": {"doctype": run.reference_doctype, "name": run.reference_name} if run.reference_name else None,
		"links": {"chat": f"/flow/s/{run.session}", "audit": _audit_link(run.reference_doctype, run.reference_name)},
		"can_save_as_workflow": run.status == "Completed" and frappe.has_permission("Automation Workflow", "create"),
	}


def _workflow_detail(name: str) -> dict:
	from finbyzai.hub import agent_runtime

	run = frappe.get_doc("Automation Run", name)
	check_doc_permission(run, "read")
	flow_runs = agent_runtime._flow_runs(name)
	effects = frappe.get_all("Automation Effect Ledger", filters={"run": name}, fields=["node_id", "status", "result_json", "completed_at"], order_by="completed_at asc", limit=LIMIT)
	cost, calls = agent_runtime.run_cost(name)
	return {
		"kind": "workflow",
		"agent": None,
		"name": run.name,
		"status": run.status,
		"error": run.error_message,
		"tool_calls": [{"step": e.node_id, "status": e.status, "result": _json(e.result_json)} for e in effects],
		"approvals": frappe.get_all("Automation Human Approval", filters={"run": name}, fields=["name", "status", "title", "reviewed_by", "decision_comment"], limit=50),
		"ai_calls": _calls_for({"flow_run": ("in", flow_runs)}) if flow_runs else _calls_for({"workflow_run": name}),
		"usage": {"cost": cost, "model_calls": calls},
		"record": {"doctype": run.record_doctype, "name": run.record_name},
		"links": {"canvas": f"/ai/workflows/{run.workflow}/runs", "audit": _audit_link(run.record_doctype, run.record_name)},
		"can_save_as_workflow": False,
	}


def _function_detail(name: str) -> dict:
	call = frappe.get_doc("AI Call", name)
	check_doc_permission(call, "read")
	return {
		"kind": "function",
		"agent": _function_agent(call),
		"name": call.name,
		"status": call.status,
		"error": call.error,
		"tool_calls": [],
		"approvals": [],
		"ai_calls": _calls_for({"name": name}),
		"usage": {"cost": call.cost, "tokens": call.total_tokens},
		"record": {"doctype": call.reference_doctype, "name": call.reference_name} if call.reference_name else None,
		"links": {"audit": _audit_link(call.reference_doctype, call.reference_name)},
		"can_save_as_workflow": False,
	}


def _audit_link(doctype: str | None, name: str | None) -> str | None:
	"""Desk's own version history of the record the run touched."""
	if not (doctype and name and frappe.db.exists(doctype, name)):
		return None
	return f"/app/{frappe.scrub(doctype).replace('_', '-')}/{name}#timeline"


# --- usage -----------------------------------------------------------------------------

GROUPS = {"engine": "engine", "agent": "agent", "user": "user", "model": "model", "day": "date"}


@frappe.whitelist(methods=["GET"])
def usage_summary(days: int = 30, group_by: str = "engine") -> dict:
	"""Cost and tokens from AI Usage Daily: per day, and grouped by engine, agent, user or model."""
	hub_user()
	require_permission("AI Usage Daily", "read")
	if group_by not in GROUPS:
		frappe.throw(_("Group by one of {0}.").format(", ".join(GROUPS)), frappe.ValidationError)
	days = min(max(cint(days), 1), 365)
	since = add_days(nowdate(), -days)
	usage = frappe.qb.DocType("AI Usage Daily")
	column = usage[GROUPS[group_by]]  # from the GROUPS allow-list
	totals = (
		frappe.qb.from_(usage)
		.select(column.as_("label"), Sum(usage.cost).as_("cost"), Sum(usage.total_tokens).as_("tokens"), Sum(usage.calls).as_("calls"))
		.where(usage.date >= since)
		.groupby(column)
		.orderby(Sum(usage.cost), order=Order.desc)
		.limit(50)
		.run(as_dict=True)
	)
	per_day = frappe.db.sql(
		"select `date` as day, sum(cost) as cost, sum(total_tokens) as tokens from `tabAI Usage Daily` where `date` >= %s group by `date` order by `date`",
		since,
		as_dict=True,
	)
	for row in totals:
		row.update(label=str(row.label) if row.label else "(none)", cost=flt(row.cost, 6))
	for row in per_day:
		row.update(day=str(row.day), cost=flt(row.cost, 6))
	return {"days": days, "group_by": group_by, "groups": totals, "per_day": per_day, "budgets": _budgets(), **kill_switch_state()}


def _budgets() -> list[dict]:
	from finbyzai.hub import ledger

	if not frappe.has_permission("AI Budget", "read"):
		return []
	rows = frappe.get_list("AI Budget", fields=["name", "enabled", "scope", "target", "period", "limit_cost", "limit_tokens", "warn_at_percent", "action"], limit=LIMIT)
	for row in rows:
		state = ledger.budget_state(frappe._dict(row))
		row.update(cost=flt(state["cost"], 6), tokens=state["tokens"], used=round(state["used"], 4), over=state["over"], warn=state["warn"])
	return rows


def kill_switch_state() -> dict:
	return {
		"kill_switch": bool(frappe.db.get_single_value("FinByzAI Hub Settings", "kill_switch", cache=False)),
		"kill_reason": frappe.db.get_single_value("FinByzAI Hub Settings", "kill_reason", cache=False) or "",
	}


@frappe.whitelist(methods=["POST"])
def set_kill_switch(on: int, reason: str | None = None, confirm: int = 0) -> dict:
	"""Stop (or resume) every model call on the site. Turning it on needs `confirm`."""
	hub_user()
	doc = frappe.get_doc("FinByzAI Hub Settings")
	check_doc_permission(doc, "write")
	if cint(on) and not cint(confirm):
		frappe.throw(_("Confirm that you want to stop every AI call on this site."), frappe.ValidationError)
	doc.kill_switch = 1 if cint(on) else 0
	doc.kill_reason = (reason or "") if cint(on) else ""
	doc.save()
	return kill_switch_state()


# --- approvals -------------------------------------------------------------------------


@frappe.whitelist(methods=["GET"])
def approvals_inbox() -> dict:
	"""Workflow approvals waiting for a person, and Flow runs paused with questions."""
	hub_user()
	rows: list[dict] = []
	if frappe.has_permission("Automation Human Approval", "read") or _is_reviewer():
		from finbyzai.workflow_builder.approvals import list_approvals

		for row in list_approvals(status="PENDING")["rows"]:
			row["evidence"] = _json(row.pop("evidence_json", None))
			rows.append({"kind": "workflow", "id": row["name"], "title": row["title"], "created": row["created_at"], **{k: row[k] for k in ("instructions", "draft_text", "allow_edit", "record_doctype", "record_name", "evidence", "expires_at")}})
	if frappe.has_permission("Flow Run", "read"):
		for run in frappe.get_list("Flow Run", filters={"status": "Paused"}, fields=["name", "session", "questions", "creation", "reference_doctype", "reference_name"], order_by="creation desc", limit=LIMIT):
			rows.append({"kind": "flow", "id": run.name, "title": f"Flow run {run.name}", "created": run.creation, "questions": _json(run.questions), "chat": f"/flow/s/{run.session}", "record_doctype": run.reference_doctype, "record_name": run.reference_name})
	rows.sort(key=lambda row: str(row["created"]), reverse=True)
	return {"rows": rows}


def _is_reviewer() -> bool:
	return bool(frappe.db.exists("Automation Human Approval", {"reviewer": frappe.session.user, "status": "PENDING"}))


@frappe.whitelist(methods=["POST"])
def decide_approval(approval: str, decision: str, final_text: str | None = None, comment: str | None = None) -> dict:
	"""Approve, edit_and_approve (with `final_text`) or reject a workflow approval. The workflow engine
	checks that the user may review it and that nothing was tampered with."""
	hub_user()
	from finbyzai.workflow_builder.approvals import resolve_approval

	decision = decision.upper()
	if decision not in ("APPROVE", "EDIT_AND_APPROVE", "REJECT"):
		frappe.throw(_("Decision must be approve, edit_and_approve or reject."), frappe.ValidationError)
	return resolve_approval(approval, decision, final_text=final_text, comment=comment)
