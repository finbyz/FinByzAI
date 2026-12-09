"""Turns Flow's per-call usage into AI Call rows, and rolls AI Calls up per day."""

from __future__ import annotations

import frappe
from frappe.utils import add_days, nowdate

from finbyzai.hub import flow_bridge, ledger

ENDED = ("Completed", "Failed", "Denied")
ROLLUP_DAYS = 7


def on_flow_run_update(doc, method: str | None = None) -> None:
	"""doc_events Flow Run on_update: once a run ends, collect its session's usage."""
	if doc.status not in ENDED or not doc.has_value_changed("status"):
		return
	frappe.enqueue(
		"finbyzai.hub.usage.collect_session_usage",
		queue="short",
		enqueue_after_commit=True,
		job_id=f"finbyzai_usage::{doc.session}",
		deduplicate=True,
		session=doc.session,
		flow_run=doc.name,
	)


def collect_session_usage(session: str, flow_run: str | None = None, *, client=None) -> int:
	"""Write an AI Call for each usage row of `session` not logged yet. Returns how many.
	The last logged seq per session, and a unique key on (flow_session, flow_seq),
	keep a row from being counted twice."""
	info = flow_bridge.session_info(session)
	since = last_logged_seq(session)
	rows = flow_bridge.read_usage(session, since, client=client)
	run_name = flow_run or frappe.db.get_value("Flow Run", {"session": session}, "name", order_by="creation desc")
	run = frappe.db.get_value("Flow Run", run_name, ["reference_doctype", "reference_name"], as_dict=True) or {}
	api_key = None
	if run.get("reference_doctype") == "AI API Conversation":
		api_key = frappe.db.get_value("AI API Conversation", run.get("reference_name"), "api_key")
	for row in rows:
		ledger.log_call(
			source="Flow",
			model=info["model"],
			input_tokens=row["input_tokens"],
			output_tokens=row["output_tokens"],
			cache_read_tokens=row["cache_read_tokens"],
			cache_write_tokens=row["cache_write_tokens"],
			# Flow's daemon prices every call; keep its number so the rows add up to Flow Run.usage
			cost=row["cost"],
			engine="api" if api_key else info["engine"],
			api_key=api_key,
			agent=info["agent"],
			user=info["owner"],
			flow_run=run_name,
			flow_session=session,
			flow_seq=row["seq"],
			subagent_id=row["subagent_id"],
			purpose=_purpose(row),
			reference_doctype=run.get("reference_doctype"),
			reference_name=run.get("reference_name"),
		)
	if rows:
		ledger.stop_agent_if_over(info["agent"])
	return len(rows)


def collect_missed_usage(days: int = 2, limit: int = 50) -> int:
	"""Hourly: collect usage for runs that ended without the Flow Run hook queueing it, for
	example a Flow server that started on code without the hook. Safe to repeat: a row is
	never written twice. Returns how many AI Calls were written."""
	since = add_days(nowdate(), -days)
	run = frappe.qb.DocType("Flow Run")
	sessions = (
		frappe.qb.from_(run)
		.select(run.session)
		.where(run.status.isin(ENDED) & (run.modified >= since))
		.groupby(run.session)
		.limit(limit)
		.run(pluck=True)
	)
	written = 0
	for session in sessions:
		try:
			written += collect_session_usage(session)
		except Exception:
			frappe.log_error(title="Collect missed usage failed", reference_doctype="Flow Session", reference_name=session)
	return written


def last_logged_seq(session: str) -> int:
	from frappe.query_builder.functions import Max

	call = frappe.qb.DocType("AI Call")
	return frappe.qb.from_(call).select(Max(call.flow_seq)).where(call.flow_session == session).run()[0][0] or 0


def _purpose(row: dict) -> str:
	if row.get("purpose") == "title":
		return "title"
	if row.get("purpose") == "review":
		return "review"
	if row.get("standalone"):
		return "summary"
	if row.get("subagent_id"):
		return "sub-agent"
	return "main"


def ensure_unique_seq() -> None:
	"""after_migrate: one AI Call per Flow log entry."""
	frappe.db.add_unique("AI Call", ["flow_session", "flow_seq"], constraint_name="unique_flow_seq")


# --- daily rollup ------------------------------------------------------------------

GROUP = ("call_date", "engine", "agent", "user", "model")
SUMS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "total_tokens", "cost")


def rebuild_daily(days: int = ROLLUP_DAYS) -> None:
	"""Hourly: rebuild AI Usage Daily for the last `days` days, so late rows correct it."""
	from frappe.query_builder.functions import Count, Sum

	start = add_days(nowdate(), -days)
	call = frappe.qb.DocType("AI Call")
	rows = (
		frappe.qb.from_(call)
		.select(*[call[field] for field in GROUP], Count("*").as_("calls"), *[Sum(call[field]).as_(field) for field in SUMS])
		.where(call.call_date >= start)
		.groupby(*[call[field] for field in GROUP])
		.run(as_dict=True)
	)
	frappe.db.delete("AI Usage Daily", {"date": (">=", start)})
	for row in rows:
		doc = frappe.get_doc(
			{
				"doctype": "AI Usage Daily",
				"date": row.call_date,
				**{field: row[field] for field in ("engine", "agent", "user", "model", "calls", *SUMS)},
			}
		)
		doc.insert(ignore_permissions=True)
