from __future__ import annotations

from datetime import timedelta

import frappe
from frappe.utils import cint, get_datetime, now_datetime


DEFAULT_RETENTION_DAYS = 365
# Detail rows written to the archive file before a run is purged.
ARCHIVE_DOCTYPES = ("Automation Run", "Automation Run Event", "Automation Action Attempt", "Automation Enrollment Decision")

RUN_CHILD_DOCTYPES = (
	"Automation Action Attempt",
	"Automation AI Attempt",
	"Automation Human Approval",
	"Automation Timer",
	"Automation Run Token",
	"Automation Run Event",
	"Automation Effect Ledger",
	"Automation Policy Evaluation",
	"Automation Enrollment Decision",
)


def history_retention_days() -> int:
	"""Run logs are kept one year by default (client: 1 year, then archive); six months is the floor."""
	try:
		configured = cint(frappe.db.get_single_value("Automation Settings", "history_retention_days", cache=False) or DEFAULT_RETENTION_DAYS)
	except Exception:
		configured = DEFAULT_RETENTION_DAYS
	return max(configured, 180)


def log_cleanup_interval_hours() -> int:
	try:
		configured = cint(
			frappe.db.get_single_value("Automation Settings", "log_cleanup_interval_hours", cache=False) or 24
		)
	except Exception:
		configured = 24
	return min(max(configured, 1), 168)


def log_cleanup_batch_size() -> int:
	try:
		configured = cint(
			frappe.db.get_single_value("Automation Settings", "log_cleanup_batch_size", cache=False) or 500
		)
	except Exception:
		configured = 500
	return min(max(configured, 100), 5000)


def ai_evidence_retention_days() -> int:
	try:
		configured = cint(
			frappe.db.get_single_value("Automation Settings", "ai_evidence_retention_days", cache=False) or 180
		)
	except Exception:
		configured = 180
	return min(max(configured, 30), 3650)


def _expired_names(
	doctype: str,
	date_field: str,
	cutoff,
	limit: int,
	*,
	statuses: tuple[str, ...] | None = None,
) -> list[str]:
	if not frappe.db.table_exists(doctype):
		return []
	table = frappe.qb.DocType(doctype)
	condition = table[date_field] < cutoff
	if statuses:
		condition &= table.status.isin(statuses)
	return list(
		frappe.qb.from_(table)
		.select(table.name)
		.where(condition)
		.orderby(table[date_field])
		.limit(limit)
		.run(pluck=True)
	)


def archive_runs(run_names: list[str]) -> str | None:
	"""Write the runs and their evidence to a private gzip JSON-lines file; return its File name.

	Purging only continues when this succeeds, so detail is never lost without an archive.
	"""
	import gzip
	import io
	import json

	buffer = io.BytesIO()
	with gzip.GzipFile(fileobj=buffer, mode="wb") as handle:
		for doctype in ARCHIVE_DOCTYPES:
			if not frappe.db.table_exists(doctype):
				continue
			link = "name" if doctype == "Automation Run" else "run"
			for row in frappe.get_all(doctype, filters={link: ["in", run_names]}, fields=["*"], limit_page_length=0):
				handle.write((json.dumps({"doctype": doctype, "row": row}, default=str) + "\n").encode())
	stamp = now_datetime().strftime("%Y%m%d-%H%M%S")
	file_doc = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": f"automation-run-archive-{stamp}.jsonl.gz",
			"content": buffer.getvalue(),
			"is_private": 1,
		}
	).insert(ignore_permissions=True)
	return file_doc.name


def purge_expired_execution_history(limit: int | None = None) -> int:
	"""Archive, then purge, terminal run detail after the configured retention window.

	Enrollment ledgers and aggregate metrics remain, so re-enrollment semantics and
	long-term counts do not change when detailed execution evidence expires.
	"""
	# Retention is operational housekeeping and must continue while execution is
	# disabled; otherwise an emergency kill switch can also exhaust the database.
	if not frappe.db.table_exists("Automation Run"):
		return 0
	cutoff = now_datetime() - timedelta(days=history_retention_days())
	batch_size = log_cleanup_batch_size() if limit is None else min(max(cint(limit), 1), 5000)
	run_names = _expired_names(
		"Automation Run",
		"completed_at",
		cutoff,
		batch_size,
		statuses=("COMPLETED", "FAILED", "CANCELLED"),
	)
	if not run_names:
		return 0
	try:
		archive_runs(run_names)
	except Exception:
		frappe.log_error(title="Workflow run archive failed; purge skipped", message=frappe.get_traceback())
		return 0
	for doctype in RUN_CHILD_DOCTYPES:
		if frappe.db.table_exists(doctype):
			frappe.db.delete(doctype, {"run": ["in", run_names]})
	for doctype in ("Automation Incident", "Automation Dead Letter"):
		if frappe.db.table_exists(doctype):
			frappe.db.set_value(doctype, {"run": ["in", run_names]}, "run", None, update_modified=False)
	frappe.db.set_value(
		"Automation Enrollment Ledger",
		{"run": ["in", run_names]},
		"run",
		None,
		update_modified=False,
	)
	frappe.db.delete("Automation Run", {"name": ["in", run_names]})
	return len(run_names)


def purge_expired_automation_logs(limit: int | None = None) -> dict[str, int]:
	"""Remove expired terminal workflow evidence without touching active work.

	Enrollment ledgers and daily metrics remain because they carry deduplication
	and long-term aggregate semantics. Open incidents, open dead letters, pending
	outbox events, and active backfills are intentionally never removed.
	"""
	batch_size = log_cleanup_batch_size() if limit is None else min(max(cint(limit), 1), 5000)
	cutoff = now_datetime() - timedelta(days=history_retention_days())
	counts = {"runs": purge_expired_execution_history(batch_size)}

	cleanup_specs = (
		("Automation Outbox Event", "processed_at", ("PROCESSED",), "outbox_events"),
		("Automation Dead Letter", "resolved_at", ("RESOLVED", "DISCARDED"), "dead_letters"),
		("Automation Audit Event", "occurred_at", None, "audit_events"),
	)
	for doctype, date_field, statuses, result_key in cleanup_specs:
		names = _expired_names(doctype, date_field, cutoff, batch_size, statuses=statuses)
		if names:
			frappe.db.delete(doctype, {"name": ["in", names]})
		counts[result_key] = len(names)

	ai_cutoff = now_datetime() - timedelta(days=ai_evidence_retention_days())
	ai_names: list[str] = []
	if frappe.db.table_exists("Automation AI Attempt"):
		attempt = frappe.qb.DocType("Automation AI Attempt")
		ai_names = list(
			frappe.qb.from_(attempt)
			.select(attempt.name)
			.where(
				(attempt.completed_at < ai_cutoff)
				& attempt.status.isin(("COMPLETED", "LOW_CONFIDENCE", "HANDOFF", "FAILED"))
				& (attempt.run.isnull() | (attempt.run == ""))
			)
			.orderby(attempt.completed_at)
			.limit(batch_size)
			.run(pluck=True)
		)
	if ai_names:
		frappe.db.delete("Automation AI Attempt", {"name": ["in", ai_names]})
	counts["ai_attempts"] = len(ai_names)

	# Support-session summaries are model memory, not permanent business records.
	# Expire even waiting sessions after the configured AI evidence window; a
	# future message starts a new issue-scoped session without stale context.
	session_names = _expired_names(
		"Automation AI Support Session",
		"modified",
		ai_cutoff,
		batch_size,
	)
	if session_names:
		frappe.db.delete("Automation AI Support Session", {"name": ["in", session_names]})
	counts["ai_support_sessions"] = len(session_names)

	incident_names = _expired_names(
		"Automation Incident", "resolved_at", cutoff, batch_size, statuses=("RESOLVED",)
	)
	if incident_names and frappe.db.table_exists("Automation Dead Letter"):
		linked = set(
			frappe.get_all(
				"Automation Dead Letter",
				filters={"incident": ["in", incident_names]},
				pluck="incident",
				limit_page_length=0,
			)
		)
		incident_names = [name for name in incident_names if name not in linked]
	if incident_names:
		frappe.db.delete("Automation Incident", {"name": ["in", incident_names]})
	counts["incidents"] = len(incident_names)

	backfill_names = _expired_names(
		"Automation Backfill Job",
		"completed_at",
		cutoff,
		batch_size,
		statuses=("COMPLETED", "FAILED", "CANCELLED"),
	)
	if backfill_names:
		if frappe.db.table_exists("Automation Schedule"):
			frappe.db.set_value(
				"Automation Schedule",
				{"last_backfill_job": ["in", backfill_names]},
				"last_backfill_job",
				None,
				update_modified=False,
			)
		frappe.db.delete("Automation Backfill Job", {"name": ["in", backfill_names]})
	counts["backfill_jobs"] = len(backfill_names)
	return counts


def run_scheduled_log_cleanup(force: bool = False) -> dict:
	"""Run retention cleanup when its administrator-configured interval is due."""
	now = now_datetime()
	last_cleanup = None
	try:
		last_cleanup = frappe.db.get_single_value("Automation Settings", "last_log_cleanup_at", cache=False)
	except Exception:
		# The field may not exist during a rolling deploy before migrate completes.
		pass
	if not force and last_cleanup:
		due_at = get_datetime(last_cleanup) + timedelta(hours=log_cleanup_interval_hours())
		if now < due_at:
			return {"ran": False, "next_run_at": due_at, "counts": {}}
	counts = purge_expired_automation_logs()
	try:
		frappe.db.set_single_value(
			"Automation Settings", "last_log_cleanup_at", now, update_modified=False
		)
	except Exception:
		# Cleanup is still useful during the same rolling-deploy window.
		pass
	return {"ran": True, "completed_at": now, "counts": counts}


def unsubscribe_gaps_in_published_workflows() -> list[dict]:
	"""EM-11: published workflow emails that cannot be sent as marketing mail.

	A marketing email must carry its own unsubscribe link. Versions published before
	that rule can still hold such steps; their sends are now skipped with an incident.
	Run with: bench --site <site> execute finbyzai.workflow_builder.maintenance.unsubscribe_gaps_in_published_workflows
	"""
	if "finbyzreach" not in frappe.get_installed_apps():
		return []
	import json

	from finbyzreach.consent import email_has_unsubscribe

	has_type_column = frappe.db.has_column("Email Template", "custom_email_type")
	gaps = []
	for workflow in frappe.get_all(
		"Automation Workflow", filters={"status": "ACTIVE"}, fields=["name", "title", "active_version"]
	):
		graph_json = frappe.db.get_value("Automation Workflow Version", workflow.active_version, "graph_json")
		try:
			nodes = (json.loads(graph_json or "{}") or {}).get("nodes") or []
		except (TypeError, ValueError):
			continue
		for node in nodes:
			if not isinstance(node, dict) or node.get("type") != "action.send_email":
				continue
			config = node.get("config") or {}
			template = config.get("email_template")
			topic = str(config.get("subscription_topic") or "").strip()
			if not topic and template and has_type_column:
				topic = frappe.db.get_value("Email Template", template, "custom_email_type") or ""
			if not topic or topic == "Transactional":
				continue
			problem = None
			if config.get("content_mode") == "inline" or not template:
				problem = "Quick email has no unsubscribe link"
			else:
				row = frappe.db.get_value("Email Template", template, ["use_html", "response_html", "response"], as_dict=True)
				source = (row.response_html if row and row.use_html else (row.response if row else "")) or ""
				if row and not email_has_unsubscribe(source):
					problem = "Template has no unsubscribe link"
			if problem:
				gaps.append(
					{"workflow": workflow.name, "title": workflow.title, "node": node.get("id"),
					 "email_type": topic, "template": template, "problem": problem}
				)
	return gaps
