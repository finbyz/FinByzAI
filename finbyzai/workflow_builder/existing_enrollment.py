"""WF-12: enrol records that already meet a condition trigger when a workflow is published.

Condition triggers are "Record fulfils criteria", "Record changed" with filters, and "Record enters
segment". Without this option only records that change after publishing are enrolled.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint

from .schema import condition_fields, condition_predicates, evaluate_expression, parse_object

SEGMENT_TOPIC = "crm.segment.entered"
CRITERIA_TRIGGERS = {"trigger.filter_criteria", "trigger.document_change"}
# Records read per condition when counting; larger audiences are counted up to this number.
MAX_SCAN = 50000
SAMPLE_SIZE = 10


def _trigger_specs(graph: dict) -> tuple[list[dict], str]:
	nodes = {node.get("id"): node for node in graph.get("nodes") or [] if isinstance(node, dict)}
	start = nodes.get(graph.get("start_node_id")) or {}
	config = start.get("config") or {}
	if start.get("type") == "trigger.any":
		specs = [
			{"type": str(entry.get("type") or ""), "config": entry.get("config") if isinstance(entry.get("config"), dict) else {}}
			for entry in config.get("triggers") or []
			if isinstance(entry, dict)
		]
		return specs, "all" if str(config.get("match_mode") or "any").lower() == "all" else "any"
	if start.get("type") == "trigger.event":
		events = config.get("events") if isinstance(config.get("events"), list) else [config]
		return [{"type": "trigger.event", "config": {**event, "condition": config.get("condition")}} for event in events if isinstance(event, dict)], "any"
	return [{"type": str(start.get("type") or ""), "config": config}], "any"


def _segments(config: dict) -> list[str] | None:
	"""Segment names an "enters segment" trigger listens to; None when it is any segment."""
	names = []
	for predicate in condition_predicates(config.get("event_filter")):
		if predicate.get("field") == "segment" and predicate.get("operator") in ("eq", "in"):
			value = predicate.get("value")
			names.extend(value if isinstance(value, list) else [value])
	names = [str(name) for name in names if str(name or "").strip()]
	return names or None


def condition_triggers(graph: dict) -> list[dict]:
	specs, _mode = _trigger_specs(graph)
	return [
		spec
		for spec in specs
		if (spec["type"] in CRITERIA_TRIGGERS and spec["config"].get("condition"))
		or (spec["type"] == "trigger.event" and spec["config"].get("event_topic") == SEGMENT_TOPIC)
	]


def _rows_matching(doctype: str, condition, user: str | None = None) -> set[str]:
	if not condition:
		return set()
	meta = frappe.get_meta(doctype)
	fields = sorted(field for field in condition_fields(condition) if meta.has_field(field) or field in {"name", "owner", "creation", "modified"})
	table_fields = [field for field in fields if meta.has_field(field) and meta.get_field(field).fieldtype in frappe.model.table_fields]
	scalar = [field for field in fields if field not in table_fields]
	rows = frappe.get_list(doctype, fields=["name", *[field for field in scalar if field != "name"]], limit=MAX_SCAN, order_by="creation asc", user=user)
	matched = set()
	for row in rows:
		record = frappe.get_doc(doctype, row.name) if table_fields else frappe._dict(row, doctype=doctype)
		if evaluate_expression(condition, record):
			matched.add(row.name)
	return matched


def _segment_members(doctype: str, spec: dict, user: str | None = None) -> set[str]:
	if not frappe.db.table_exists("Reach Segment Member"):
		return set()
	segments = _segments(spec["config"])
	filters = {"is_current": 1}
	segment_filter = {"audience_doctype": doctype, "archived": 0}
	if segments:
		segment_filter["name"] = ["in", segments]
	filters["segment"] = ["in", frappe.get_all("Reach Segment", filters=segment_filter, pluck="name") or [""]]
	members = set(frappe.get_all("Reach Segment Member", filters=filters, pluck="record_name", limit=MAX_SCAN))
	condition = spec["config"].get("condition")
	return members & _rows_matching(doctype, condition, user) if condition and members else members


def matching_records(workflow_name: str, primary_doctype: str, graph, execution_user: str | None = None) -> dict:
	"""Records that already meet the condition triggers and are not yet in this workflow."""
	graph = parse_object(graph, "workflow graph")
	specs = condition_triggers(graph)
	if not specs:
		return {"supported": False, "count": 0, "sample": [], "names": []}
	_all, mode = _trigger_specs(graph)
	# Read as the workflow's execution user: it can only enrol records it is allowed to see.
	user = execution_user or frappe.session.user
	sets = [
		_segment_members(primary_doctype, spec, user) if spec["type"] == "trigger.event" else _rows_matching(primary_doctype, spec["config"].get("condition"), user)
		for spec in specs
	]
	names = set.intersection(*sets) if mode == "all" and len(sets) == len(_all) else set().union(*sets)
	if names and workflow_name:
		names -= set(frappe.get_all("Automation Run", filters={"workflow": workflow_name, "record_name": ["in", list(names)]}, pluck="record_name", limit_page_length=0))
	ordered = sorted(names)
	return {"supported": True, "count": len(ordered), "sample": ordered[:SAMPLE_SIZE], "names": ordered, "capped": any(len(found) >= MAX_SCAN for found in sets)}


def enroll_existing(workflow_name: str, version_name: str) -> dict:
	"""Background job after publish: enrol the records that already meet the trigger."""
	from .engine import enroll

	version = frappe.get_doc("Automation Workflow Version", version_name)
	result = matching_records(workflow_name, version.primary_doctype, version.graph_json, version.execution_user)
	enrolled = 0
	for name in result["names"]:
		try:
			enrolled += bool(
				enroll(
					workflow_name,
					version.primary_doctype,
					name,
					source="BACKFILL",
					occurrence_key=f"publish:{version_name}:{name}"[:140],
					workflow_version=version_name,
					require_active_version=True,
					causation_id=f"publish:{version_name}",
				)
			)
		except Exception:
			frappe.log_error(title=_("Workflow: enrolling an existing record failed"), message=f"{workflow_name} {name}")
		if enrolled and enrolled % 200 == 0:
			frappe.db.commit()
	return {"enrolled": enrolled, "candidates": result["count"]}


def queue_after_publish(workflow_name: str, version_name: str) -> dict | None:
	settings = parse_object(frappe.db.get_value("Automation Workflow Version", version_name, "settings_json") or "{}", "workflow settings")
	if not cint(settings.get("enroll_existing_on_publish")):
		return None
	frappe.enqueue(
		"finbyzai.workflow_builder.existing_enrollment.enroll_existing",
		queue="long",
		timeout=3600,
		enqueue_after_commit=True,
		job_id=f"workflow-existing-{version_name}",
		deduplicate=True,
		workflow_name=workflow_name,
		version_name=version_name,
	)
	return {"queued": True}
