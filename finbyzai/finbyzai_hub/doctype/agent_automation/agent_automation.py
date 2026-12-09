"""Author an agent automation as a one-step workflow on the durable workflow engine.

The doctype holds the simple form (When, agent and prompt, Then, guards). Enabling it
compiles that form to a workflow graph, publishes it and switches it on; disabling it
pauses the workflow. There is no second engine: enrolment, retries, idempotency and
metrics are the workflow engine's.
"""

import json

import frappe
from frappe import _
from frappe.model.document import Document

from finbyzai.workflow_builder import authoring, registry
from finbyzai.workflow_builder.flow_steps import run_as_problems
from finbyzai.workflow_builder.schema import parse_object

MAX_CHAIN = 5
AGENT_NODE = "agent-action"
INPUT_NODE_TYPE = "action.agent_automation_input"
NOTE_NODE_TYPE = "action.agent_automation_note"
# the steps a "Then" list may hold, and what each needs
THEN_REQUIRED = {
	"comment": ("text",),
	"notify": ("users", "subject", "message"),
	"todo": ("allocated_to", "description"),
	"create_record": ("doctype", "assignments"),
	"start_workflow": ("workflow",),
}


class AgentAutomation(Document):
	def validate(self):
		_check_definition(self)
		_check_chain(self)

	def on_update(self):
		if self.flags.from_lifecycle:
			return
		if self.enabled:
			sync_workflow(self)
		elif self.workflow and self.status == "Active":
			pause_workflow(self)

	def on_trash(self):
		if self.workflow and self.status == "Active":
			pause_workflow(self)


# --- checks --------------------------------------------------------------------------


def _check_definition(doc):
	if bool(doc.agent) == bool(doc.ai_function):
		frappe.throw(_("Choose one Flow Agent or one AI Function."))
	if problems := run_as_problems(doc.run_as, frappe.session.user):
		frappe.throw(problems[0], frappe.PermissionError)
	if frappe.db.get_value("User", doc.run_as, "user_type") != "System User":
		frappe.throw(_("Choose a System User to run the automation."), frappe.PermissionError)
	if not doc.prompt_template or not doc.prompt_template.strip():
		frappe.throw(_("Enter a prompt template."))
	_trigger(doc.when_json)
	field_mapping = parse_object(doc.field_mapping, "field mapping")
	if any(not isinstance(path, str) or not path.strip() for path in field_mapping.values()):
		frappe.throw(_("Every field mapping must name an AI output key."))
	_then(doc.then_json)


def _check_chain(doc):
	"""A chain has no loop, stays on one record type and is at most MAX_CHAIN long."""
	seen, name = [doc.name], doc.chain_after
	while name:
		if name in seen:
			frappe.throw(_("The chain of automations loops back to {0}.").format(name))
		seen.append(name)
		if len(seen) > MAX_CHAIN:
			frappe.throw(_("A chain can have at most {0} automations.").format(MAX_CHAIN))
		previous = frappe.db.get_value("Agent Automation", name, ["primary_doctype", "chain_after"], as_dict=True)
		if not previous:
			frappe.throw(_("Automation {0} does not exist.").format(name))
		if previous.primary_doctype != doc.primary_doctype:
			frappe.throw(_("A chained automation must use the same record type as the one before it."))
		name = previous.chain_after


def _trigger(when_json):
	try:
		specs = when_json if isinstance(when_json, list) else json.loads(when_json or "[]")
	except (ValueError, TypeError):
		frappe.throw(_("Enrollment triggers must be a JSON array."))
	if not isinstance(specs, list) or len(specs) > 20:
		frappe.throw(_("Enter up to twenty enrollment triggers."))
	if not specs:
		return "trigger.manual", 1, {}
	allowed = {"trigger.document_insert", "trigger.document_change", "trigger.event", "trigger.filter_criteria"}
	if len(specs) == 1:
		allowed |= {"trigger.schedule", "trigger.webhook"}
	triggers = []
	for index, spec in enumerate(specs):
		if not isinstance(spec, dict) or spec.get("type") not in allowed:
			frappe.throw(_("Select a supported workflow trigger."))
		config = spec.get("config", {})
		if not isinstance(config, dict):
			frappe.throw(_("Trigger settings must be a JSON object."))
		triggers.append({"id": f"when-{index + 1}", "type": spec["type"], "config": config})
	if len(triggers) == 1:
		trigger = triggers[0]
		return trigger["type"], 1, trigger["config"]
	return "trigger.any", 2, {"triggers": triggers, "match_mode": "any"}


def _then(then_json) -> list[dict]:
	try:
		steps = then_json if isinstance(then_json, list) else json.loads(then_json or "[]")
	except (ValueError, TypeError):
		frappe.throw(_("Then must be a JSON list."))
	if not isinstance(steps, list) or len(steps) > 10:
		frappe.throw(_("Enter up to ten Then steps."))
	for step in steps:
		kind = step.get("type") if isinstance(step, dict) else None
		if kind not in THEN_REQUIRED:
			frappe.throw(_("A Then step must be one of: {0}.").format(", ".join(THEN_REQUIRED)))
		missing = [key for key in THEN_REQUIRED[kind] if not step.get(key)]
		if missing:
			frappe.throw(_("Then step {0} needs: {1}.").format(kind, ", ".join(missing)))
	return steps


# --- the graph ------------------------------------------------------------------------


def _then_node(step: dict) -> dict:
	kind = step["type"]
	if kind == "comment":
		return {"type": "action.add_comment", "config": {"content": step["text"]}}
	if kind == "notify":
		users = step["users"] if isinstance(step["users"], list) else [step["users"]]
		return {
			"type": "action.notify_user",
			"config": {"audience": "specific", "for_user": users[0], "subject": step["subject"], "message": step["message"]},
		}
	if kind == "todo":
		return {"type": "action.create_todo", "config": {"allocated_to": step["allocated_to"], "description": step["description"]}}
	if kind == "create_record":
		assignments = [{"field": field, "value": {"kind": "literal", "value": value}} for field, value in step["assignments"].items()]
		return {"type": "action.create_record", "config": {"target_doctype": step["doctype"], "assignments": assignments}}
	return {"type": "action.call_subflow", "config": {"subflow_id": step["workflow"], "wait_for_completion": False}}


def _graph(doc):
	trigger_type, trigger_version, trigger_config = _trigger(doc.when_json)
	if doc.agent:
		action_type = "action.flow_agent"
		config = {"agent": doc.agent, "run_as": doc.run_as, "prompt": doc.prompt_template, "timeout_seconds": 600}
		output_key = "answer"
	else:
		action_type = "action.ai_function"
		config = {
			"function": doc.ai_function,
			"inputs": {doc.function_input or "text": doc.prompt_template},
			"confidence_threshold": 0,
			"failure_mode": "branch",
		}
		output_key = "output"
	nodes = [{"id": "trigger-1", "type": trigger_type, "type_version": trigger_version, "config": trigger_config}]
	edges = []
	last = {"id": "trigger-1", "handle": "default"}

	def add(node_id, node_type, node_config, next_handle="default"):
		nodes.append({"id": node_id, "type": node_type, "type_version": 1, "config": node_config})
		edges.append({"id": f"e-{node_id}", "source": last["id"], "source_handle": last["handle"], "target": node_id})
		last.update(id=node_id, handle=next_handle)

	if doc.chain_after:
		add("chain-input", INPUT_NODE_TYPE, {})
	add(AGENT_NODE, action_type, config, next_handle="success")
	mappings = parse_object(doc.field_mapping, "field mapping")
	if mappings:
		assignments = [
			{"field": field, "value": {"kind": "node_output", "node_id": AGENT_NODE, "path": f"{output_key}.{path.strip()}"}}
			for field, path in mappings.items()
		]
		if doc.agent:
			config["output_schema"] = {"type": "object"}
		add("apply-result", "action.update_record", {"assignments": assignments})
	for index, step in enumerate(_then(doc.then_json)):
		node = _then_node(step)
		add(f"then-{index + 1}", node["type"], node["config"])
	add("finish-note", NOTE_NODE_TYPE, {"automation": doc.name, "ok": True})
	# A failed, denied or timed-out agent ends on a timeline note, not silently.
	nodes.append({"id": "failure-note", "type": NOTE_NODE_TYPE, "type_version": 1, "config": {"automation": doc.name, "ok": False}})
	for failure in ("failed", "denied", "timed_out") if doc.agent else ("failure",):
		edges.append({"id": f"e-{failure}", "source": AGENT_NODE, "source_handle": failure, "target": "failure-note"})
	for index, node in enumerate(nodes):
		node["position"] = {"x": 120, "y": 160 + 180 * index}
	return {"schema_version": 1, "primary_doctype": doc.primary_doctype, "start_node_id": "trigger-1", "nodes": nodes, "edges": edges}


def _settings(doc) -> dict:
	return {
		"reenrollment": "AFTER_COMPLETION",
		"allow_manual_enrollment": 1 if doc.show_buttons or doc.chain_after else 0,
		"agent_automation_limits": {
			"debounce_seconds": doc.debounce_seconds or 0,
			"max_runs_per_hour": doc.max_runs_per_hour or 0,
			"max_concurrent_runs": doc.max_concurrent_runs or 0,
		},
	}


# --- lifecycle ------------------------------------------------------------------------


def sync_workflow(doc) -> None:
	"""Compile, publish and switch on. A failure is shown on the form and leaves the
	automation off."""
	try:
		if not doc.workflow:
			created = authoring.create_workflow_record(doc.title, doc.primary_doctype, execution_user=doc.run_as)
			doc.db_set("workflow", created["workflow"])
			revision = created["draft_revision"]
		else:
			revision = frappe.db.get_value("Automation Workflow Draft", {"workflow": doc.workflow}, "draft_revision")
		saved = authoring.save_workflow_draft(doc.workflow, revision, _graph(doc), _settings(doc))
		if not saved["valid"]:
			problems = "; ".join(f"{issue.get('code')}: {issue.get('message')}" for issue in saved["validation"][:3])
			frappe.throw(_("The workflow is not valid: {0}").format(problems))
		authoring.publish_workflow(doc.workflow, saved["draft_revision"], activate=True)
	except Exception as exc:
		doc.db_set({"status": "Error", "enabled": 0, "last_error": str(exc)[:500]})
		raise
	doc.db_set({"status": "Active", "last_error": None})


def pause_workflow(doc) -> None:
	authoring.change_workflow_state(doc.workflow, "PAUSED")
	doc.db_set("status", "Paused")


@frappe.whitelist(methods=["POST"])
def open_workflow_draft(name: str) -> dict:
	registry.require_builder()
	doc = frappe.get_doc("Agent Automation", name, for_update=True)
	doc.check_permission("write")
	if doc.workflow:
		frappe.get_doc("Automation Workflow", doc.workflow).check_permission("read")
		return {"workflow": doc.workflow}
	_check_definition(doc)
	created = authoring.create_workflow_record(doc.title, doc.primary_doctype, execution_user=doc.run_as)
	authoring.save_workflow_draft(created["workflow"], created["draft_revision"], _graph(doc), _settings(doc))
	doc.db_set("workflow", created["workflow"])
	return {"workflow": doc.workflow}
