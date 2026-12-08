"""WF-12: enrol records that already meet a condition trigger when a workflow is published.

Condition triggers are "Record fulfils criteria", "Record changed" with filters, and "Record enters
segment". Without this option only records that change after publishing are enrolled.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint

from .schema import condition_fields, condition_predicates, evaluate_expression, event_filter_matches, parse_object

SEGMENT_TOPIC = "crm.segment.entered"
CRITERIA_TRIGGERS = {"trigger.filter_criteria", "trigger.document_change"}
PAGE_SIZE = 500
SAMPLE_SIZE = 10
# The publish dialog's count runs in a web request, so it reads at most this many rows and shows "+".
# Enrolment itself runs in a background job and reads everything.
PREVIEW_SCAN = 5000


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


def _condition_triggers(specs: list[dict]) -> list[dict]:
	return [
		spec
		for spec in specs
		if (spec["type"] in CRITERIA_TRIGGERS and spec["config"].get("condition"))
		or (
			spec["type"] == "trigger.event"
			and spec["config"].get("event_topic") == SEGMENT_TOPIC
			and all(
				predicate.get("field") == "segment"
				for predicate in condition_predicates(spec["config"].get("event_filter"))
			)
		)
	]


class _ScanBudget:
	"""Rows a preview may still read. None means no limit."""

	def __init__(self, limit: int | None):
		self.left = limit
		self.capped = False

	def take(self, rows: list) -> bool:
		if self.left is None:
			return True
		if self.left <= 0:
			self.capped = True
			return False
		self.left -= len(rows)
		return True


def _pages(query, doctype: str, fields: list[str], filters: dict | None = None, budget: _ScanBudget | None = None, **kwargs):
	filters = dict(filters or {})
	while True:
		if budget and not budget.take([]):
			break
		rows = query(
			doctype, fields=fields, filters=filters, limit_page_length=PAGE_SIZE, order_by="name asc", **kwargs
		)
		if not rows:
			break
		if budget:
			budget.take(rows)
		yield rows
		if len(rows) < PAGE_SIZE:
			break
		filters["name"] = [">", rows[-1].name]


def _attach_child_rows(doctype: str, rows: list, table_fields: list) -> None:
	"""Load the condition's child-table rows for a whole page in one query per table, not per record."""
	names = [row.name for row in rows]
	for field in table_fields:
		children: dict[str, list] = {}
		for child in frappe.get_all(
			field.options,
			filters={"parent": ["in", names], "parenttype": doctype, "parentfield": field.fieldname},
			fields=["*"],
			order_by="idx asc",
			limit_page_length=0,
		):
			children.setdefault(child.parent, []).append(child)
		for row in rows:
			row[field.fieldname] = children.get(row.name, [])


def _name_pages(doctype: str, fields: list[str], user: str, record_names: list[str], budget: _ScanBudget | None):
	for start in range(0, len(record_names), PAGE_SIZE):
		chunk = record_names[start:start + PAGE_SIZE]
		if budget and not budget.take([]):
			break
		if budget:
			budget.take(chunk)
		yield frappe.get_list(
			doctype, fields=fields, filters={"name": ["in", chunk]}, limit_page_length=PAGE_SIZE, user=user
		)


def _matching_rows(
	doctype: str, condition, user: str, record_names: list[str] | None = None, budget: _ScanBudget | None = None
) -> set[str]:
	if isinstance(condition, dict) and condition.get("operator") == "in_segment":
		try:
			from finbyzreach.segment_service import workflow_condition_query
		except ImportError:
			return set()

		query = workflow_condition_query(condition.get("value"), doctype, user)
		table = frappe.qb.DocType(doctype)
		if record_names is not None:
			query = query.where(table.name.isin(record_names))
		matched, after = set(), None
		while not budget or budget.take([]):
			page = query.where(table.name > after) if after else query
			rows = page.orderby(table.name).limit(PAGE_SIZE).run(as_dict=True)
			if budget:
				budget.take(rows)
			matched.update(row.name for row in rows)
			if len(rows) < PAGE_SIZE:
				break
			after = rows[-1].name
		return matched
	meta = frappe.get_meta(doctype)
	fields = condition_fields(condition)
	document_fields = sorted(field for field in fields if meta.has_field(field))
	table_fields = [
		meta.get_field(field) for field in document_fields if meta.get_field(field).fieldtype in frappe.model.table_fields
	]
	scalar = {"name", *fields.intersection({"owner", "creation", "modified"})}
	scalar.update(field for field in document_fields if meta.get_field(field).fieldtype not in frappe.model.table_fields)
	if record_names is None:
		pages = _pages(frappe.get_list, doctype, sorted(scalar), budget=budget, user=user)
	else:
		pages = _name_pages(doctype, sorted(scalar), user, record_names, budget)

	matched = set()
	for rows in pages:
		if table_fields and rows:
			_attach_child_rows(doctype, rows, table_fields)
		for row in rows:
			if not condition or evaluate_expression(condition, frappe._dict(row, doctype=doctype)):
				matched.add(row.name)
	return matched


def _segment_members(doctype: str, spec: dict, user: str, budget: _ScanBudget | None = None) -> set[str]:
	if not frappe.db.table_exists("Reach Segment Member"):
		return set()
	config = spec["config"]
	members = set()
	for rows in _pages(frappe.get_all, "Reach Segment", ["name"], {"audience_doctype": doctype, "archived": 0}):
		names = [row.name for row in rows if event_filter_matches(config.get("event_filter"), {"segment": row.name})]
		if not names:
			continue
		filters = {"is_current": 1, "segment": ["in", names]}
		for membership in _pages(frappe.get_all, "Reach Segment Member", ["name", "record_name"], filters, budget):
			members.update(row.record_name for row in membership if row.record_name)
	return _matching_rows(doctype, config.get("condition"), user, sorted(members), budget)


def _remove_existing_runs(workflow_name: str, names: set[str]):
	ordered = sorted(names)
	for start in range(0, len(ordered), PAGE_SIZE):
		names.difference_update(frappe.get_all(
			"Automation Run",
			filters={"workflow": workflow_name, "record_name": ["in", ordered[start:start + PAGE_SIZE]]},
			pluck="record_name", distinct=True, limit_page_length=0,
		))


def matching_records(
	workflow_name: str, primary_doctype: str, graph, execution_user: str | None = None, scan_limit: int | None = None
) -> dict:
	"""Records that already meet the condition triggers and are not yet in this workflow.

	With scan_limit, at most that many rows are read and "capped" says the count may be higher.
	"""
	graph = parse_object(graph, "workflow graph")
	triggers, mode = _trigger_specs(graph)
	specs = _condition_triggers(triggers)
	if not specs or (mode == "all" and len(specs) != len(triggers)):
		return {"supported": False, "count": 0, "sample": [], "names": []}
	# Read as the workflow's execution user so preview and enrollment see the same records.
	user = execution_user or frappe.session.user
	budget = _ScanBudget(scan_limit)
	matches = [
		_segment_members(primary_doctype, spec, user, budget)
		if spec["type"] == "trigger.event"
		else _matching_rows(primary_doctype, spec["config"].get("condition"), user, budget=budget)
		for spec in specs
	]
	names = set.intersection(*matches) if mode == "all" else set.union(*matches)
	if workflow_name and names:
		_remove_existing_runs(workflow_name, names)
	ordered = sorted(names)
	return {"supported": True, "count": len(ordered), "sample": ordered[:SAMPLE_SIZE], "names": ordered, "capped": budget.capped}


BACKFILL_COMMIT_EVERY = 20


def enroll_existing(workflow_name: str, version_name: str) -> dict:
	"""Background job after publish: enrol the records that already meet the trigger."""
	from .engine import enroll

	version = frappe.get_doc("Automation Workflow Version", version_name)
	result = matching_records(workflow_name, version.primary_doctype, version.graph_json, version.execution_user)
	enrolled = 0
	for position, name in enumerate(result["names"], start=1):
		# A failed record must not leave half its writes behind for the next commit.
		frappe.db.savepoint("workflow_existing_enrollment")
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
			frappe.db.rollback(save_point="workflow_existing_enrollment")
			frappe.log_error(title=_("Workflow: enrolling an existing record failed"), message=f"{workflow_name} {name}")
		if position % BACKFILL_COMMIT_EVERY == 0:
			# Long background job: commit in small batches. enroll() locks the workflow row
			# FOR UPDATE and keeps it until commit, so live enrolments of this workflow
			# (and their outbox events) wait for the whole batch. 200 records held it long
			# enough to hit lock-wait timeouts.
			frappe.db.commit()  # nosemgrep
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
