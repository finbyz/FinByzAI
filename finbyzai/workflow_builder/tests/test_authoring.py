import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.workflow_builder import engine, maintenance
from finbyzai.workflow_builder.api import get_canvas_metrics, simulate

from finbyzai.workflow_builder.authoring import (
	change_workflow_state,
	compare_versions,
	create_workflow_record,
	delete_workflow_record,
	get_workflow_draft,
	list_workflow_records,
	publish_workflow,
	save_workflow_draft,
	set_workflow_folder,
	rename_workflow_record,
	validate_bindings,
	validate_published_version,
	validate_settings,
	validate_workflow_draft,
)
from finbyzai.workflow_builder.engine import (
	_business_hours_state,
	cancel_run_record,
	_enabled_user_names,
	_execute_node,
	_hold_for_execution_window,
	_reserve_drip_slot,
	_round_robin_users,
	_transform_output,
	enroll,
	execute_token,
	release_due_timers,
	release_event_waiters,
	recover_stale_external_effects,
)
from finbyzai.workflow_builder.principal import (
	_assert_worker_execution,
	current_automation_context,
	current_execution_user,
	execution_principal,
)
from finbyzai.workflow_builder.errors import AutomationConflictError, AutomationError, AutomationPermissionError
from finbyzai.workflow_builder.folders import create_folder, delete_folder, rename_folder, ensure_folder_path, list_folders
from finbyzai.workflow_builder.registry import field_catalog_result
from finbyzai.workflow_builder.schema import empty_graph, validate_graph
from finbyzai.workflow_builder.setup import (
	ensure_automation_roles,
	ensure_automation_settings_defaults,
	quarantine_invalid_active_versions,
)


class TestAutomationAuthoring(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.enabled = patch.object(engine, "automation_enabled", return_value=True)
		self.enabled.start()
		self.addCleanup(self.enabled.stop)
		self.runtime_allowed = patch.object(engine, "workflow_runtime_allowed", return_value=True)
		self.runtime_allowed.start()
		self.addCleanup(self.runtime_allowed.stop)

	def add_terminal_step(self, workflow_name: str, draft_revision: int) -> dict:
		graph = get_workflow_draft(workflow_name)["draft"]["graph"]
		graph["nodes"].append(
			{"id": "end-1", "type": "end.complete", "type_version": 1, "position": {"x": 360, "y": 160}, "config": {}}
		)
		graph["edges"] = [
			{"id": "edge-1", "source": graph["start_node_id"], "source_handle": "default", "target": "end-1"}
		]
		return save_workflow_draft(workflow_name, draft_revision, graph)

	def test_workflow_search_and_pagination_contract(self):
		rows = [frappe._dict(name="WF-1"), frappe._dict(name="WF-2")]
		counts = [frappe._dict(status="ACTIVE", count=1), frappe._dict(status="DRAFT", count=1)]
		# get_all is the query for the shares of the visible rows (WF-10), so it must not use the get_list mock.
		with patch.object(frappe, "get_list", side_effect=[rows, counts]) as get_list, \
			patch.object(frappe, "get_all", return_value=[]):
			result = list_workflow_records(start=0, page_length=1, search="invoice")

		self.assertEqual([row["name"] for row in result["rows"]], ["WF-1"])
		self.assertIsNone(result["rows"][0]["trigger_type"])
		self.assertIn("permissions", result["rows"][0])
		self.assertTrue(result["has_more"])
		self.assertEqual(result["total_count"], 2)
		self.assertEqual(result["status_counts"], {"ACTIVE": 1, "PAUSED": 0})
		kwargs = get_list.call_args_list[0].kwargs
		self.assertEqual(kwargs["limit"], 2)
		self.assertEqual(kwargs["or_filters"]["name"], ["like", "%invoice%"])
		self.assertEqual(kwargs["or_filters"]["title"], ["like", "%invoice%"])
		self.assertEqual(kwargs["or_filters"]["folder"], ["like", "%invoice%"])
		self.assertEqual(kwargs["or_filters"]["primary_doctype"], ["like", "%invoice%"])
		self.assertEqual(get_list.call_count, 2)
		self.assertEqual(get_list.call_args_list[1].kwargs["group_by"], "status")
		with patch.object(frappe, "get_list", side_effect=[[], []]) as unfiled_list, \
			patch.object(frappe, "get_all", return_value=[]):
			list_workflow_records(folder="")
		self.assertEqual(unfiled_list.call_args_list[0].kwargs["filters"]["folder"], ["is", "not set"])

	def test_workflow_folder_is_created_moved_and_filterable(self):
		created = create_workflow_record("Folder contract", "Lead", folder="Sales/Nurture")
		self.assertEqual(frappe.db.get_value("Automation Workflow", created["workflow"], "folder"), "Sales/Nurture")
		self.assertEqual(set_workflow_folder(created["workflow"], "Marketing/Qualified")["folder"], "Marketing/Qualified")
		rows = list_workflow_records(folder="Marketing/Qualified")["rows"]
		self.assertIn(created["workflow"], {row.name for row in rows})
		with self.assertRaisesRegex(AutomationError, "dot path"):
			set_workflow_folder(created["workflow"], "../Unsafe")

	def test_workflow_can_be_renamed_without_changing_its_id(self):
		created = create_workflow_record("Rename contract", "Lead")
		result = rename_workflow_record(created["workflow"], "  Qualified   leads  ")
		self.assertEqual(result, {"workflow_id": created["workflow"], "title": "Qualified leads"})
		self.assertEqual(frappe.db.get_value("Automation Workflow", created["workflow"], "title"), "Qualified leads")
		self.assertTrue(frappe.db.exists("Automation Audit Event", {"workflow": created["workflow"], "event_type": "WORKFLOW_RENAMED"}))
		with self.assertRaises(frappe.ValidationError):
			rename_workflow_record(created["workflow"], "   ")
		with self.assertRaises(frappe.ValidationError):
			rename_workflow_record(created["workflow"], "x" * 141)

	def test_workflow_folder_tree_preserves_paths_and_guards_deletion(self):
		root = f"Folder test {frappe.generate_hash(length=8)}"
		child = f"{root}/Nurture"
		self.assertEqual(create_folder(root)["path"], root)
		self.assertEqual(create_folder("Nurture", root)["path"], child)
		self.assertEqual(ensure_folder_path(child), child)
		self.assertEqual(frappe.db.get_value("Automation Workflow Folder", child, "parent_folder"), root)
		self.assertIn(child, {row.name for row in list_folders()})
		with self.assertRaisesRegex(AutomationError, "subfolders"):
			delete_folder(root)
		created = create_workflow_record("Folder member", "Lead", folder=child)
		with self.assertRaisesRegex(AutomationError, "workflows"):
			delete_folder(child)
		self.assertEqual(set_workflow_folder(created["workflow"], "")["folder"], "")
		renamed_root = f"{root} renamed"
		self.assertEqual(rename_folder(root, f"{root} renamed")["path"], renamed_root)
		renamed_child = f"{renamed_root}/Nurture"
		self.assertEqual(frappe.db.get_value("Automation Workflow Folder", renamed_child, "parent_folder"), renamed_root)
		self.assertFalse(frappe.db.exists("Automation Workflow Folder", child))
		self.assertEqual(delete_folder(renamed_child)["deleted"], renamed_child)
		self.assertEqual(delete_folder(renamed_root)["deleted"], renamed_root)

	def test_workflow_list_bulk_loads_published_graphs(self):
		graph = empty_graph("Lead", "trigger.record_created")
		rows = [
			frappe._dict(name=f"WF-{index}", active_version=f"AWV-{index}")
			for index in range(1, 21)
		]
		versions = [
			frappe._dict(name=f"AWV-{index}", graph_json=frappe.as_json(graph))
			for index in range(1, 21)
		]
		with (
			patch.object(
				frappe,
				"get_list",
				side_effect=[rows, [frappe._dict(status="ACTIVE", count=20)]],
			),
			# One query for the 20 published graphs, one for the shares of the 20 rows (WF-10): no query per row.
			patch.object(frappe, "get_all", side_effect=[versions, []]) as get_all,
		):
			result = list_workflow_records(page_length=20)

		self.assertEqual(len(result["rows"]), 20)
		self.assertEqual({row.trigger_type for row in result["rows"]}, {"trigger.record_created"})
		self.assertEqual(get_all.call_count, 2)
		self.assertEqual(get_all.call_args_list[0].args[0], "Automation Workflow Version")
		self.assertEqual(get_all.call_args_list[1].args[0], "DocShare")

	def test_create_record_requires_mandatory_fields_without_defaults(self):
		graph = empty_graph("Lead")
		graph["nodes"].append({
			"id": "create-order",
			"type": "action.create_record",
			"type_version": 1,
			"config": {"target_doctype": "Sales Order", "assignments": []},
		})
		graph["edges"] = [{"id": "edge-1", "source": "trigger-1", "source_handle": "default", "target": "create-order"}]
		issues = validate_bindings(graph, "Administrator")
		mandatory = [issue for issue in issues if issue["code"] == "MISSING_MANDATORY_CREATE_FIELD"]
		self.assertTrue(any("Customer" in issue["message"] for issue in mandatory))
		unsupported = [issue for issue in issues if issue["code"] == "UNSUPPORTED_MANDATORY_CREATE_FIELD"]
		self.assertTrue(any("Items" in issue["message"] for issue in unsupported))

	def test_update_record_blocks_clearing_a_mandatory_frappe_field(self):
		# Customer name is required and writable. Lead status is required too, but Megasol makes it read-only.
		for assignment in (
			{"field": "customer_name", "operation": "clear"},
			{"field": "customer_name", "operation": "set", "value": {"kind": "literal", "value": ""}},
		):
			graph = empty_graph("Customer")
			graph["nodes"].append({
				"id": "update",
				"type": "action.update_record",
				"type_version": 1,
				"config": {"assignments": [assignment]},
			})
			graph["edges"] = [{"id": "edge-1", "source": "trigger-1", "source_handle": "default", "target": "update"}]
			with self.subTest(assignment=assignment):
				issues = validate_bindings(graph, "Administrator")
				self.assertIn("MANDATORY_FIELD_CLEAR", {issue["code"] for issue in issues})

		graph = empty_graph("Lead")
		graph["nodes"].append({
			"id": "update",
			"type": "action.update_record",
			"type_version": 1,
			"config": {"assignments": [{"field": "company_name", "operation": "clear"}]},
		})
		graph["edges"] = [{"id": "edge-1", "source": "trigger-1", "source_handle": "default", "target": "update"}]
		self.assertNotIn(
			"MANDATORY_FIELD_CLEAR",
			{issue["code"] for issue in validate_bindings(graph, "Administrator")},
		)

	def test_literal_date_wait_does_not_require_record_field_access(self):
		graph = empty_graph("Lead")
		graph["nodes"].append({
			"id": "wait",
			"type": "delay.until_date",
			"type_version": 1,
			"config": {"mode": "literal", "datetime": "2026-12-15 14:30:00", "field": ""},
		})
		graph["edges"] = [{"id": "edge-1", "source": "trigger-1", "source_handle": "default", "target": "wait"}]
		issues = validate_bindings(graph, "Administrator")
		self.assertNotIn("DELAY_FIELD_PERMISSION", {issue["code"] for issue in issues})

	def test_email_subscription_topic_must_be_an_enabled_reach_topic(self):
		graph = empty_graph("Lead")
		graph["nodes"].append({
			"id": "email",
			"type": "action.send_email",
			"type_version": 2,
			"config": {
				"content_mode": "inline",
				"recipient": {"kind": "record_field", "field": "email_id"},
				"subject": {"kind": "literal", "value": "Hello"},
				"message": {"kind": "literal", "value": "Body"},
				"subscription_topic": "Disabled topic",
			},
		})
		graph["edges"] = [{"id": "edge-1", "source": "trigger-1", "source_handle": "default", "target": "email"}]
		with (
			patch.object(frappe, "get_installed_apps", return_value=["finbyzreach"]),
			patch.object(frappe.db, "exists", return_value=False),
		):
			issues = validate_bindings(graph, "Administrator")

		self.assertIn("INVALID_SUBSCRIPTION_TOPIC", {issue["code"] for issue in issues})
		self.assertIn("nodes.email.config.subscription_topic", {issue["path"] for issue in issues})

	def test_email_type_is_validated_for_any_record_type(self):
		graph = empty_graph("Customer")
		graph["nodes"].append({
			"id": "email",
			"type": "action.send_email",
			"type_version": 2,
			"config": {
				"content_mode": "inline",
				"recipient": {"kind": "literal", "value": "person@example.com"},
				"subject": {"kind": "literal", "value": "Hello"},
				"message": {"kind": "literal", "value": "Body"},
				"subscription_topic": "Product Updates",
			},
		})
		graph["edges"] = [{"id": "edge-1", "source": "trigger-1", "source_handle": "default", "target": "email"}]

		issues = validate_bindings(graph, "Administrator")

		# An unknown email type is rejected on Customer workflows too.
		self.assertIn("INVALID_SUBSCRIPTION_TOPIC", {issue["code"] for issue in issues})
		self.assertIn("nodes.email.config.subscription_topic", {issue["path"] for issue in issues})

	def test_template_email_without_unsubscribe_link_cannot_be_published(self):
		graph = empty_graph("Customer")
		graph["nodes"].append({
			"id": "email", "type": "action.send_email", "type_version": 2,
			"config": {"content_mode": "template", "email_template": "Some Template", "subscription_topic": "Marketing E-Mails",
				"recipient": {"kind": "literal", "value": "person@example.com"}},
		})
		graph["edges"] = [{"id": "edge-1", "source": "trigger-1", "source_handle": "default", "target": "email"}]
		template = frappe._dict(use_html=1, response_html="<p>No opt-out here</p>", response="")
		with patch("finbyzai.workflow_builder.authoring.emailing.get_email_template"), \
				patch.object(frappe.db, "get_value", return_value=template), patch.object(frappe.db, "has_column", return_value=True):
			issues = validate_bindings(graph, "Administrator")
		self.assertIn("EMAIL_UNSUBSCRIBE_REQUIRED", {issue["code"] for issue in issues})

	def test_quick_marketing_email_cannot_be_published(self):
		graph = empty_graph("Customer")
		graph["nodes"].append({
			"id": "email", "type": "action.send_email", "type_version": 2,
			"config": {"content_mode": "inline", "subject": "Hi", "message": "Hello", "subscription_topic": "Marketing E-Mails",
				"recipient": {"kind": "literal", "value": "person@example.com"}},
		})
		graph["edges"] = [{"id": "edge-1", "source": "trigger-1", "source_handle": "default", "target": "email"}]
		issues = validate_bindings(graph, "Administrator")
		self.assertIn("EMAIL_UNSUBSCRIBE_REQUIRED", {issue["code"] for issue in issues})

	def test_email_step_without_email_type_cannot_be_published(self):
		from unittest.mock import patch
		graph = empty_graph("Customer")
		graph["nodes"].append({
			"id": "email",
			"type": "action.send_email",
			"type_version": 2,
			"config": {
				"content_mode": "inline",
				"recipient": {"kind": "literal", "value": "person@example.com"},
				"subject": {"kind": "literal", "value": "Hello"},
				"message": {"kind": "literal", "value": "Body"},
			},
		})
		graph["edges"] = [{"id": "edge-1", "source": "trigger-1", "source_handle": "default", "target": "email"}]

		with patch("finbyzreach.consent.policy_ready", return_value=True):
			issues = validate_bindings(graph, "Administrator")

		self.assertIn("EMAIL_TYPE_REQUIRED", {issue["code"] for issue in issues})
		self.assertIn("nodes.email.config.subscription_topic", {issue["path"] for issue in issues})

	def test_branch_field_permissions_skip_blank_rows_and_point_to_the_affected_path(self):
		graph = empty_graph("Lead")
		graph["nodes"].append({
			"id": "branch",
			"type": "condition.if_else",
			"type_version": 2,
			"config": {"branches": [
				{"handle": "blank", "name": "Blank", "condition": {"kind": "predicate", "field": "", "operator": "eq", "value": None}},
				{"handle": "invalid", "name": "Invalid", "condition": {"kind": "predicate", "field": "missing_private_field", "operator": "eq", "value": "x"}},
			]},
		})
		issues = [issue for issue in validate_bindings(graph, "Administrator") if issue["code"] == "FIELD_PERMISSION"]
		self.assertEqual(len(issues), 1)
		self.assertEqual(issues[0]["path"], "nodes.branch.config.branches.1.condition")

	def test_creation_idempotency_is_durable(self):
		key = frappe.generate_hash(length=20)
		first = create_workflow_record("Idempotent create", "Lead", idempotency_key=key)
		second = create_workflow_record("Ignored retry title", "Lead", idempotency_key=key)
		self.assertEqual(first["workflow"], second["workflow"])
		self.assertTrue(second["deduplicated"])
		self.assertEqual(frappe.db.count("Automation Workflow", {"creation_key": ["is", "set"], "name": first["workflow"]}), 1)

	def test_inactive_publish_preserves_active_version_and_subscription(self):
		created = create_workflow_record("Inactive publication", "Lead", trigger_type="trigger.document_insert")
		first = publish_workflow(created["workflow"], 0)
		saved = self.add_terminal_step(created["workflow"], 0)
		second = publish_workflow(created["workflow"], saved["draft_revision"], activate=False)
		workflow = frappe.get_doc("Automation Workflow", created["workflow"])
		self.assertEqual((workflow.status, workflow.active_version), ("ACTIVE", first["version"]))
		self.assertEqual(frappe.db.get_value("Automation Trigger Subscription", {"workflow_version": first["version"]}, "active"), 1)
		self.assertEqual(frappe.db.get_value("Automation Trigger Subscription", {"workflow_version": second["version"]}, "active"), 0)

	def test_replication_activates_only_latest_subscription(self):
		created = create_workflow_record("Republish trigger", "Lead", trigger_type="trigger.document_insert")
		first = publish_workflow(created["workflow"], 0)
		saved = self.add_terminal_step(created["workflow"], 0)
		second = publish_workflow(created["workflow"], saved["draft_revision"])
		self.assertEqual(
			frappe.db.count("Automation Trigger Subscription", {"workflow": created["workflow"], "active": 1}),
			1,
		)
		self.assertEqual(frappe.db.get_value("Automation Trigger Subscription", {"workflow": created["workflow"], "active": 1}, "workflow_version"), second["version"])
		self.assertNotEqual(first["version"], second["version"])

	def test_a_created_record_is_linked_back_to_the_enrolled_record(self):
		"""action.create_todo links its task to the record via add_assignment.
		action.create_record had no equivalent, so a ToDo it created was
		orphaned - absent from the source record's timeline and assignments."""
		from unittest.mock import patch as _patch

		from finbyzai.workflow_builder import engine, events

		lead = frappe.get_doc({
			"doctype": "Lead", "lead_name": f"Link check {frappe.generate_hash(length=6)}",
			"company_name": "Link Check Co",
		}).insert(ignore_permissions=True)

		created = create_workflow_record(
			f"Create record back-link {frappe.generate_hash(length=6)}", "Lead", trigger_type="trigger.manual"
		)
		graph = created["graph"]
		graph["nodes"].append({
			"id": "make-todo", "type": "action.create_record", "type_version": 1,
			"position": {"x": 0, "y": 200},
			"config": {
				"target_doctype": "ToDo",
				"assignments": [{"field": "description", "value": {"kind": "literal", "value": "Follow up"}}],
			},
		})
		graph["edges"] = [{"id": "e1", "source": graph["start_node_id"], "source_handle": "default", "target": "make-todo"}]
		saved = save_workflow_draft(created["workflow"], 0, graph)
		published = publish_workflow(created["workflow"], saved["draft_revision"], reenrollment="ALWAYS")
		self.assertTrue(published)

		run = engine.enroll(created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="link-1")
		with _patch.object(events, "_matching_subscriptions", return_value=[]):
			while token := frappe.db.get_value(
				"Automation Run Token", {"run": run, "status": "READY"}, "name", order_by="creation asc"
			):
				engine.execute_token(token)

		todo = frappe.get_all(
			"ToDo", filters={"reference_type": "Lead", "reference_name": lead.name}, pluck="name"
		)
		self.assertTrue(todo, "the created ToDo must point back at the Lead that triggered it")

	def test_an_inline_ai_step_can_be_saved(self):
		"""build_profile_snapshot marks an inline prompt with the sentinel
		source_agent "inline". That was being written into a Link field, so
		saving asked Frappe for an AI Agent named "inline" and failed."""
		created = create_workflow_record("Inline AI save", "Lead", trigger_type="trigger.document_insert")
		model = frappe.db.get_value("LLM", {"enabled": 1, "is_embedding_model": 0}, "name")
		if not model:
			self.skipTest("no enabled LLM on this site")
		graph = created["graph"]
		graph["nodes"].append({
			"id": "ai-1", "type": "action.ai_generate", "type_version": 1,
			"position": {"x": 360, "y": 160},
			"config": {
				"prompt_mode": "inline", "model": model,
				"user_prompt": "Summarise {{ doc.lead_name }}", "field_allowlist": ["lead_name"],
				"output_format": "text", "failure_mode": "branch", "mode": "summarize",
				"confidence_threshold": 0.75, "timeout_seconds": 60,
			},
		})
		graph["edges"] = [{"id": "e0", "source": graph["start_node_id"], "source_handle": "default", "target": "ai-1"}]

		saved = save_workflow_draft(created["workflow"], 0, graph)
		self.assertTrue(saved["draft_revision"])

	def test_publish_only_demands_ai_paths_that_can_actually_fire(self):
		"""Authors choose which AI outcomes continue; an unconnected outcome
			ends its path, while provider errors require explicit handling."""
		created = create_workflow_record("AI path reachability", "Lead", trigger_type="trigger.document_insert")

		def build(output_format, failure_mode, handles):
			graph = json.loads(json.dumps(created["graph"]))
			graph["nodes"].append({
				"id": "ai-1", "type": "action.ai_generate", "type_version": 1,
				"position": {"x": 360, "y": 160},
				"config": {
					"prompt_mode": "inline", "model": "openrouter/openai/gpt-4o",
					"user_prompt": "Summarise {{ doc.lead_name }}", "field_allowlist": ["lead_name"],
					"output_format": output_format, "failure_mode": failure_mode,
					"mode": "summarize", "confidence_threshold": 0.75, "timeout_seconds": 60,
				},
			})
			graph["nodes"].append({
				"id": "note-1", "type": "action.add_comment", "type_version": 1,
				"position": {"x": 360, "y": 320}, "config": {"content": "done"},
			})
			graph["edges"] = [{"id": "e0", "source": graph["start_node_id"], "source_handle": "default", "target": "ai-1"}]
			for index, handle in enumerate(handles):
				graph["edges"].append({"id": f"e{index + 1}", "source": "ai-1", "source_handle": handle, "target": "note-1"})
			return graph

		def ai_issues(graph):
			result = validate_graph(graph, primary_doctype="Lead", publish=True)
			return [i for i in result["issues"] if i.get("code") == "AI_PATHS_INCOMPLETE"]

		# Unreachable paths are not demanded.
		self.assertFalse(ai_issues(build("text", "fail_workflow", ["success"])))
		# A reachable provider failure needs either a connected Failed path or
		# fail_workflow, so it cannot silently complete the run.
		self.assertTrue(ai_issues(build("text", "branch", ["success"])))
		self.assertFalse(ai_issues(build("text", "branch", ["success", "failure"])))
		# Low confidence may end its path without an extra action.
		self.assertFalse(ai_issues(build("json", "branch", ["success", "failure"])))
		self.assertFalse(ai_issues(build("json", "fail_workflow", ["low_confidence"])))

	def test_a_cleanly_validating_node_stops_being_a_placeholder(self):
		"""``placeholder`` is how the AI marks a step it could not finish. Nothing
		used to clear it, so the node blocked publishing forever even once the
		user had filled every field in."""
		created = create_workflow_record("Placeholder clearing", "Lead", trigger_type="trigger.document_insert")
		graph = created["graph"]
		graph["nodes"].append({
			"id": "comment-1", "type": "action.add_comment", "type_version": 1,
			"position": {"x": 360, "y": 160},
			"config": {"content": ""},          # incomplete -> legitimately flagged
			"placeholder": True,
		})
		graph["edges"] = [{"id": "edge-1", "source": graph["start_node_id"], "source_handle": "default", "target": "comment-1"}]

		saved = save_workflow_draft(created["workflow"], 0, graph)
		stored = get_workflow_draft(created["workflow"])["draft"]["graph"]
		node = next(n for n in stored["nodes"] if n["id"] == "comment-1")
		self.assertTrue(node.get("placeholder"), "an incomplete node keeps its flag")

		# The user fills the field in; the stale flag must go with it.
		stored["nodes"][-1]["config"]["content"] = "Follow up with this lead"
		save_workflow_draft(created["workflow"], saved["draft_revision"], stored)
		done = get_workflow_draft(created["workflow"])["draft"]["graph"]
		self.assertFalse(
			next(n for n in done["nodes"] if n["id"] == "comment-1").get("placeholder"),
			"a node that validates clean must not stay unpublishable",
		)

	def test_mixed_trigger_publication_creates_one_active_subscription_per_or_trigger(self):
		created = create_workflow_record("Mixed trigger publication", "Lead", trigger_type="trigger.any")
		graph = created["graph"]
		graph["nodes"][0]["config"] = {
			"triggers": [
				{"id": "created", "type": "trigger.document_insert", "config": {"condition": None}},
				{"id": "qualified", "type": "trigger.event", "config": {"event_topic": "crm.lead.qualified", "event_filter": None, "condition": None}},
			]
		}
		saved = save_workflow_draft(created["workflow"], 0, graph)
		published = publish_workflow(created["workflow"], saved["draft_revision"])
		subscriptions = frappe.get_all(
			"Automation Trigger Subscription",
			filters={"workflow_version": published["version"], "active": 1},
			fields=["event_type", "config_json"],
			order_by="event_type asc",
		)
		self.assertEqual([row.event_type for row in subscriptions], ["AFTER_INSERT", "EVENT"])
		self.assertEqual({frappe.parse_json(row.config_json)["_trigger_group_id"] for row in subscriptions}, {"created", "qualified"})

	def test_drip_cursor_batches_are_durable_and_transform_operations_are_deterministic(self):
		created = create_workflow_record("Drip cursor contract", "Lead")
		published = publish_workflow(created["workflow"], 0)
		run = SimpleNamespace(workflow_version=published["version"])
		node = {"id": frappe.generate_hash(length=10)}
		with execution_principal("Administrator", {"trace_id": "drip-test"}):
			first = _reserve_drip_slot(run, node, {"batch_size": 2, "interval_seconds": 3600})
			second = _reserve_drip_slot(run, node, {"batch_size": 2, "interval_seconds": 3600})
			third = _reserve_drip_slot(run, node, {"batch_size": 2, "interval_seconds": 3600})
		self.assertTrue(first["released"])
		self.assertTrue(second["released"])
		self.assertFalse(third["released"])
		self.assertEqual((first["position"], second["position"], third["position"]), (1, 2, 1))
		self.assertEqual(_transform_output({"operation": "parse_number"}, ["1.234,50"], seed="x"), 1234.5)
		self.assertEqual(_transform_output({"operation": "format_currency", "currency": "CHF", "precision": 2}, [12.5], seed="x"), "CHF 12.50")
		self.assertEqual(
			_transform_output({"operation": "random_number", "minimum": 1, "maximum": 10, "integer": 1}, [], seed="stable"),
			_transform_output({"operation": "random_number", "minimum": 1, "maximum": 10, "integer": 1}, [], seed="stable"),
		)

	def test_execution_history_retention_has_a_six_month_floor_and_preserves_enrollment_identity(self):
		with patch.object(frappe.db, "get_single_value", return_value=30):
			self.assertEqual(maintenance.history_retention_days(), 180)

		lead = frappe.get_doc({"doctype": "Lead", "first_name": "Retention Contract"}).insert()
		created = create_workflow_record("Retention contract", "Lead")
		publish_workflow(created["workflow"], 0)
		run_name = enroll(created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="retention")
		execute_token(frappe.db.get_value("Automation Run Token", {"run": run_name, "status": "READY"}, "name"))
		frappe.db.set_value(
			"Automation Run",
			run_name,
			"completed_at",
			frappe.utils.add_days(frappe.utils.now_datetime(), -181),
			update_modified=False,
		)
		self.assertEqual(maintenance.purge_expired_execution_history(), 1)
		self.assertFalse(frappe.db.exists("Automation Run", run_name))
		self.assertIsNone(
			frappe.db.get_value(
				"Automation Enrollment Ledger",
				{"workflow": created["workflow"], "record_name": lead.name, "occurrence_key": "retention"},
				"run",
			)
		)

	def test_log_cleanup_removes_only_expired_terminal_operational_logs(self):
		lead = frappe.get_doc({"doctype": "Lead", "first_name": "Cleanup Log Contract"}).insert()
		created = create_workflow_record("Cleanup log contract", "Lead")
		audit_name = frappe.db.get_value(
			"Automation Audit Event", {"workflow": created["workflow"]}, "name", order_by="creation asc"
		)
		old_at = frappe.utils.add_days(frappe.utils.now_datetime(), -181)
		frappe.db.set_value("Automation Audit Event", audit_name, "occurred_at", old_at, update_modified=False)
		processed = frappe.get_doc(
			{
				"doctype": "Automation Outbox Event",
				"event_id": frappe.generate_hash(length=20),
				"event_type": "ON_UPDATE",
				"object_doctype": "Lead",
				"object_name": lead.name,
				"status": "PROCESSED",
				"processed_at": old_at,
			}
		).insert(ignore_permissions=True)
		pending = frappe.get_doc(
			{
				"doctype": "Automation Outbox Event",
				"event_id": frappe.generate_hash(length=20),
				"event_type": "ON_UPDATE",
				"object_doctype": "Lead",
				"object_name": lead.name,
				"status": "PENDING",
				"available_at": old_at,
			}
		).insert(ignore_permissions=True)

		counts = maintenance.purge_expired_automation_logs(limit=100)

		self.assertEqual(counts["audit_events"], 1)
		self.assertEqual(counts["outbox_events"], 1)
		self.assertFalse(frappe.db.exists("Automation Audit Event", audit_name))
		self.assertFalse(frappe.db.exists("Automation Outbox Event", processed.name))
		self.assertTrue(frappe.db.exists("Automation Outbox Event", pending.name))

	def test_scheduled_log_cleanup_honors_the_configured_interval(self):
		now = datetime(2026, 8, 21, 12, 0, 0)
		with (
			patch.object(maintenance, "now_datetime", return_value=now),
			patch.object(
				frappe.db,
				"get_single_value",
				side_effect=lambda _doctype, field, **_kwargs: {
					"last_log_cleanup_at": datetime(2026, 8, 21, 10, 0, 0),
					"log_cleanup_interval_hours": 4,
				}.get(field),
			),
			patch.object(maintenance, "purge_expired_automation_logs") as purge,
		):
			result = maintenance.run_scheduled_log_cleanup()
		self.assertFalse(result["ran"])
		purge.assert_not_called()

	def test_log_cleanup_settings_reject_unsafe_ranges(self):
		settings = frappe.get_single("Automation Settings")
		settings.history_retention_days = 179
		settings.log_cleanup_interval_hours = 24
		settings.log_cleanup_batch_size = 500
		with self.assertRaisesRegex(frappe.ValidationError, "retention"):
			settings.validate()
		settings.history_retention_days = 180
		settings.log_cleanup_interval_hours = 0
		with self.assertRaisesRegex(frappe.ValidationError, "interval"):
			settings.validate()
		settings.log_cleanup_interval_hours = 24
		settings.log_cleanup_batch_size = 99
		with self.assertRaisesRegex(frappe.ValidationError, "batch size"):
			settings.validate()

	def test_existing_single_settings_receive_cleanup_defaults_during_migrate(self):
		with (
			patch.object(frappe.db, "get_single_value", return_value=0),
			patch.object(frappe.db, "set_single_value") as set_value,
		):
			ensure_automation_settings_defaults()
		self.assertEqual(
			{call.args[1:3] for call in set_value.call_args_list},
			{
				("history_retention_days", 365),
				("log_cleanup_interval_hours", 24),
				("log_cleanup_batch_size", 500),
				("ai_max_context_characters", 50000),
				("ai_max_thread_messages", 20),
				("ai_max_output_tokens", 2048),
				("ai_default_timeout_seconds", 60),
				("ai_daily_token_budget", 1000000),
				("ai_max_provider_retries", 2),
				("ai_authoring_max_output_tokens", 4096),
				("ai_authoring_daily_request_budget", 200),
				("ai_circuit_failure_threshold", 5),
				("ai_circuit_cooldown_minutes", 10),
				("ai_test_requests_per_10_minutes", 10),
				("ai_evidence_retention_days", 180),
			},
		)

	def test_publication_state_ignores_layout_but_versions_execution_changes(self):
		created = create_workflow_record("Publication state", "Lead")
		before = get_workflow_draft(created["workflow"])["publication"]
		self.assertEqual((before["state"], before["next_version_no"]), ("NEVER_PUBLISHED", 1))

		first = publish_workflow(created["workflow"], 0)
		published = get_workflow_draft(created["workflow"])["publication"]
		self.assertEqual((published["state"], published["has_unpublished_changes"]), ("PUBLISHED", False))

		retry = publish_workflow(created["workflow"], 0)
		self.assertTrue(retry["unchanged"])
		self.assertEqual(retry["version"], first["version"])
		self.assertEqual(frappe.db.count("Automation Workflow Version", {"workflow": created["workflow"]}), 1)

		graph = get_workflow_draft(created["workflow"])["draft"]["graph"]
		graph["nodes"][0]["position"]["x"] += 20
		layout = save_workflow_draft(created["workflow"], 0, graph)
		self.assertEqual(layout["publication"]["state"], "PUBLISHED")
		self.assertFalse(layout["publication"]["has_unpublished_changes"])
		self.assertNotEqual(layout["graph_hash"], frappe.db.get_value("Automation Workflow Version", first["version"], "graph_hash"))
		self.assertEqual(compare_versions(created["workflow"], first["version"], "DRAFT")["nodes"]["changed"], [])

		layout_retry = publish_workflow(created["workflow"], layout["draft_revision"])
		self.assertTrue(layout_retry["unchanged"])
		self.assertEqual(layout_retry["version"], first["version"])
		self.assertEqual(frappe.db.count("Automation Workflow Version", {"workflow": created["workflow"]}), 1)

		saved = self.add_terminal_step(created["workflow"], layout["draft_revision"])
		self.assertEqual(saved["publication"]["state"], "DRAFT_CHANGES")
		self.assertEqual(saved["publication"]["next_version_no"], 2)

		second = publish_workflow(created["workflow"], saved["draft_revision"])
		self.assertEqual(second["version_no"], 2)
		self.assertFalse(second["unchanged"])
		self.assertEqual(second["publication"]["state"], "PUBLISHED")

	def test_role_provisioning_uses_real_role_names(self):
		ensure_automation_roles()
		for role_name in ("Automation Builder", "Automation Publisher", "Automation Operator"):
			self.assertTrue(frappe.db.exists("Role", role_name))

	def test_subflow_self_reference_and_dependency_cycle_are_rejected(self):
		def call_graph(created, target):
			graph = frappe.parse_json(frappe.as_json(created["graph"]))
			graph["nodes"].extend([
				{"id": "subflow", "type": "action.call_subflow", "type_version": 1, "config": {"subflow_id": target, "wait_for_completion": 1}},
				{"id": "end", "type": "end.complete", "type_version": 1, "config": {}},
			])
			graph["edges"] = [
				{"id": "e1", "source": "trigger-1", "source_handle": "default", "target": "subflow"},
				{"id": "e2", "source": "subflow", "source_handle": "default", "target": "end"},
			]
			return graph

		first = create_workflow_record("Subflow first", "Lead")
		self_result = save_workflow_draft(first["workflow"], 0, call_graph(first, first["workflow"]))
		self.assertIn("SUBFLOW_SELF_REFERENCE", {issue["code"] for issue in self_result["validation"]})

		second = create_workflow_record("Subflow second", "Lead")
		publish_workflow(second["workflow"], 0)
		first_result = save_workflow_draft(first["workflow"], 1, call_graph(first, second["workflow"]))
		self.assertTrue(first_result["valid"])
		publish_workflow(first["workflow"], 2)
		cycle_result = save_workflow_draft(second["workflow"], 0, call_graph(second, first["workflow"]))
		self.assertIn("SUBFLOW_DEPENDENCY_CYCLE", {issue["code"] for issue in cycle_result["validation"]})
		self.assertFalse(validate_workflow_draft(second["workflow"], publish=True)["valid"])

	def test_run_record_filter_and_pagination_contract(self):
		workflow = MagicMock(name="workflow")
		workflow.name = "WF-1"
		workflow.title = "Workflow"
		workflow.primary_doctype = "Lead"
		workflow.status = "ACTIVE"
		workflow.active_version = None
		rows = [{"name": "RUN-1"}, {"name": "RUN-2"}]
		with (
			patch.object(frappe, "get_doc", return_value=workflow),
			patch.object(frappe, "get_list", side_effect=[rows, [frappe._dict(count=2)]]) as get_list,
		):
			result = engine.list_run_records("WF-1", page_length=1, record_name="LEAD-7")

		workflow.check_permission.assert_called_once_with("read")
		self.assertEqual(result["rows"], [{"name": "RUN-1"}])
		self.assertTrue(result["has_more"])
		self.assertEqual(result["total_count"], 2)
		kwargs = get_list.call_args_list[0].kwargs
		self.assertEqual(kwargs["filters"]["record_name"], ["like", "%LEAD-7%"])
		self.assertEqual(kwargs["limit"], 2)

	def test_revision_conflict_publish_and_immutable_version(self):
		created = create_workflow_record("Foundation test", "Lead")
		draft = get_workflow_draft(created["workflow"])["draft"]
		result = save_workflow_draft(created["workflow"], 0, draft["graph"])
		self.assertEqual(result["draft_revision"], 1)
		with self.assertRaises(AutomationConflictError):
			save_workflow_draft(created["workflow"], 0, draft["graph"])

		published = publish_workflow(created["workflow"], 1)
		self.assertEqual(published["version_no"], 1)
		self.assertEqual(published["status"], "ACTIVE")
		version = frappe.get_doc("Automation Workflow Version", published["version"])
		version.graph_hash = "changed"
		with self.assertRaises(frappe.ValidationError):
			version.save(ignore_permissions=True)

	def test_simulation_rejects_invalid_graph_before_loading_record(self):
		created = create_workflow_record("Invalid simulation", "Lead")
		graph = created["graph"]
		graph["nodes"].append({"id": "wait", "type": "delay.until_event", "type_version": 1, "config": {}})
		graph["edges"] = [{"id": "e1", "source": "trigger-1", "source_handle": "default", "target": "wait"}]
		result = simulate(workflow_id=created["workflow"], record_name="DOES-NOT-EXIST", graph=graph)
		self.assertFalse(result["valid"])
		self.assertEqual(result["path"], [])
		self.assertIn("MISSING_EVENT_TOPIC", {issue["code"] for issue in result["issues"]})

	def test_execution_principal_is_task_local_and_never_mutates_session(self):
		previous_user = frappe.session.user
		previous_sid = frappe.session.sid
		previous_data = frappe.session.data
		fake_user = "workflow-executor@example.com"
		original_get_value = frappe.db.get_value

		def get_value(doctype, name, fields=None, **kwargs):
			if doctype == "User" and name == fake_user:
				return frappe._dict(enabled=1, user_type="System User")
			return original_get_value(doctype, name, fields, **kwargs)

		with (
			patch.object(frappe.db, "get_value", side_effect=get_value),
			patch.object(frappe, "set_user", side_effect=AssertionError("set_user must not be called")),
			self.assertRaisesRegex(RuntimeError, "action failure"),
		):
			with execution_principal(
				fake_user, {"trace_id": "inner-trace", "causation_id": "inner-cause", "recursion_depth": 4}
			):
				self.assertEqual(current_execution_user(), fake_user)
				self.assertEqual(current_automation_context()["trace_id"], "inner-trace")
				self.assertEqual(frappe.session.user, previous_user)
				raise RuntimeError("action failure")

		self.assertEqual(frappe.session.user, previous_user)
		self.assertEqual(frappe.session.sid, previous_sid)
		self.assertIs(frappe.session.data, previous_data)
		self.assertIsNone(current_execution_user(required=False))
		self.assertEqual(dict(current_automation_context()), {})

	def test_execution_principal_rejects_non_worker_production_calls(self):
		previous_job = getattr(frappe.local, "job", None)
		frappe.local.job = None
		try:
			with patch.object(frappe, "in_test", False), self.assertRaisesRegex(
				AutomationError, "isolated background worker"
			):
				_assert_worker_execution()
		finally:
			frappe.local.job = previous_job

	def test_blocked_doctype_is_safe_for_existing_drafts_and_rejected_for_new_workflows(self):
		with self.assertRaises(AutomationPermissionError):
			create_workflow_record("Blocked", "Access Log")

		created = create_workflow_record("Legacy invalid metadata", "Lead")
		frappe.db.set_value("Automation Workflow", created["workflow"], "primary_doctype", "Access Log", update_modified=False)
		result = get_workflow_draft(created["workflow"])
		self.assertFalse(result["metadata"]["available"])
		self.assertIn("PRIMARY_DOCTYPE_UNAVAILABLE", {issue["code"] for issue in result["draft"]["validation"]})
		self.assertEqual(field_catalog_result("Access Log", permission_type="read")["fields"], [])

	def test_primary_doctype_is_immutable(self):
		created = create_workflow_record("Immutable primary", "Lead")
		workflow = frappe.get_doc("Automation Workflow", created["workflow"])
		workflow.primary_doctype = "Contact"
		with self.assertRaises(frappe.ValidationError):
			workflow.save()

	def test_only_unpublished_never_executed_drafts_can_be_deleted(self):
		created = create_workflow_record("Disposable draft", "Lead")
		self.assertTrue(delete_workflow_record(created["workflow"])["deleted"])
		self.assertFalse(frappe.db.exists("Automation Workflow", created["workflow"]))
		self.assertFalse(frappe.db.exists("Automation Workflow Draft", {"workflow": created["workflow"]}))

		published = create_workflow_record("Permanent history", "Lead")
		publish_workflow(published["workflow"], 0)
		lead = frappe.get_doc({"doctype": "Lead", "first_name": "Disposable History"}).insert()
		run_name = enroll(
			published["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="delete-history"
		)
		execute_token(frappe.db.get_value("Automation Run Token", {"run": run_name, "status": "READY"}, "name"))
		with (
			patch.object(frappe, "get_roles", return_value=["Automation Builder"]),
			self.assertRaisesRegex(AutomationPermissionError, "System Manager"),
		):
			delete_workflow_record(published["workflow"], delete_history=True)
		with self.assertRaisesRegex(AutomationError, "Confirm permanent deletion"):
			delete_workflow_record(published["workflow"])
		with self.assertRaisesRegex(AutomationError, "Disable this workflow"):
			delete_workflow_record(published["workflow"], delete_history=True)
		change_workflow_state(published["workflow"], "DISABLED")
		effect = frappe.get_doc(
			{
				"doctype": "Automation Effect Ledger",
				"effect_key": f"delete-race:{run_name}",
				"request_hash": frappe.utils.sha256_hash("delete-race"),
				"status": "PROCESSING",
				"run": run_name,
				"node_id": "external-action",
			}
		).insert(ignore_permissions=True)
		with self.assertRaisesRegex(AutomationError, "unresolved delivery"):
			delete_workflow_record(published["workflow"], delete_history=True)
		effect.status = "FAILED"
		effect.save(ignore_permissions=True)
		result = delete_workflow_record(published["workflow"], delete_history=True)
		self.assertTrue(result["deleted"])
		self.assertTrue(result["history_deleted"])
		self.assertFalse(frappe.db.exists("Automation Workflow", published["workflow"]))
		self.assertFalse(frappe.db.exists("Automation Workflow Version", {"workflow": published["workflow"]}))
		self.assertFalse(frappe.db.exists("Automation Run", run_name))
		self.assertFalse(frappe.db.exists("Automation Enrollment Ledger", {"workflow": published["workflow"]}))

	def test_manual_enrollment_deduplication_and_terminal_run(self):
		lead = frappe.get_doc({"doctype": "Lead", "first_name": "Automation Test"}).insert()
		created = create_workflow_record("Enrollment test", "Lead")
		published = publish_workflow(created["workflow"], 0)
		run_name = enroll(created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="one")
		self.assertIsNotNone(run_name)
		self.assertIsNone(enroll(created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="two"))
		token_name = frappe.db.get_value("Automation Run Token", {"run": run_name}, "name")
		execute_token(token_name)
		frappe.get_doc({
			"doctype": "Automation Run Token",
			"run": run_name,
			"node_id": "branch-metric",
			"occurrence": 1,
			"status": "COMPLETED",
			"output_json": frappe.as_json({"selected_handle": "qualified"}),
		}).insert(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value("Automation Run", run_name, "status"), "COMPLETED")
		self.assertEqual(frappe.db.get_value("Automation Run", run_name, "workflow_version"), published["version"])
		metrics = get_canvas_metrics(created["workflow"], published["version"])
		self.assertEqual(metrics["total_enrollments"], 1)
		trigger_metric = next(row for row in metrics["nodes"] if row["node_id"] == "trigger-1")
		self.assertEqual(trigger_metric["reached"], 1)
		self.assertEqual(trigger_metric["completed"], 1)
		branch_metric = next(row for row in metrics["nodes"] if row["node_id"] == "branch-metric")
		self.assertEqual(branch_metric["branches"], {"qualified": 1})

	def test_enrollment_rejects_initially_ineligible_record(self):
		lead = frappe.get_doc({"doctype": "Lead", "first_name": "Not eligible"}).insert()
		created = create_workflow_record("Initial eligibility", "Lead")
		settings = {
			"eligibility_condition": {"kind": "predicate", "field": "first_name", "operator": "eq", "value": "Eligible"},
			"unenroll_when_ineligible": False,
		}
		saved = save_workflow_draft(created["workflow"], 0, created["graph"], settings)
		publish_workflow(created["workflow"], saved["draft_revision"])
		self.assertIsNone(enroll(created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="ineligible"))
		self.assertFalse(frappe.db.exists("Automation Run", {"workflow": created["workflow"], "record_name": lead.name}))
		self.assertEqual(
			frappe.db.get_value("Automation Enrollment Decision", {"workflow": created["workflow"], "record_name": lead.name}, "reason_code"),
			"ELIGIBILITY_CONDITION_FALSE",
		)

	def test_waiting_subflow_resumes_parent(self):
		lead = frappe.get_doc({"doctype": "Lead", "first_name": "Subflow completion"}).insert()
		child = create_workflow_record("Runtime child subflow", "Lead")
		publish_workflow(child["workflow"], 0)
		parent = create_workflow_record("Runtime parent subflow", "Lead")
		graph = parent["graph"]
		graph["nodes"].extend([
			{"id": "subflow", "type": "action.call_subflow", "type_version": 1, "config": {"subflow_id": child["workflow"], "wait_for_completion": 1}},
			{"id": "end", "type": "end.complete", "type_version": 1, "config": {}},
		])
		graph["edges"] = [
			{"id": "e1", "source": "trigger-1", "source_handle": "default", "target": "subflow"},
			{"id": "e2", "source": "subflow", "source_handle": "default", "target": "end"},
		]
		saved = save_workflow_draft(parent["workflow"], 0, graph)
		publish_workflow(parent["workflow"], saved["draft_revision"])
		parent_run = enroll(parent["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="parent")
		execute_token(frappe.db.get_value("Automation Run Token", {"run": parent_run, "node_id": "trigger-1"}, "name"))
		execute_token(frappe.db.get_value("Automation Run Token", {"run": parent_run, "node_id": "subflow"}, "name"))
		child_run = frappe.db.get_value("Automation Run", {"workflow": child["workflow"], "source": "SUBFLOW"}, "name", order_by="creation desc")
		self.assertEqual(frappe.db.get_value("Automation Run", parent_run, "status"), "WAITING")
		execute_token(frappe.db.get_value("Automation Run Token", {"run": child_run}, "name"))
		self.assertEqual(frappe.db.get_value("Automation Run Token", {"run": parent_run, "node_id": "subflow"}, "status"), "COMPLETED")
		end_token = frappe.db.get_value("Automation Run Token", {"run": parent_run, "node_id": "end"}, "name")
		self.assertTrue(end_token)
		execute_token(end_token)
		self.assertEqual(frappe.db.get_value("Automation Run", parent_run, "status"), "COMPLETED")

	def test_falsy_values_and_business_hours_keep_typed_semantics(self):
		run = MagicMock(name="run")
		record = frappe._dict(doctype="Lead", name="LEAD-TEST", score=0, annual_revenue=0.0)
		branch = _execute_node(
			run,
			MagicMock(),
			{"id": "branch", "type": "condition.if_else", "config": {"condition": {"kind": "predicate", "field": "annual_revenue", "operator": "is_not_set"}}},
			record,
			record,
			{},
		)
		self.assertEqual((branch["handle"], branch["output"]["matched"]), ("true", True))
		named_branch = _execute_node(
			run,
			MagicMock(),
			{
				"id": "named-branch",
				"type": "condition.if_else",
				"type_version": 2,
				"config": {
					"branches": [
						{"handle": "positive", "name": "Positive revenue", "condition": {"kind": "predicate", "field": "annual_revenue", "operator": "gt", "value": 0}},
						{"handle": "blank", "name": "Blank revenue", "condition": {"kind": "predicate", "field": "annual_revenue", "operator": "is_not_set"}},
					]
				},
			},
			record,
			record,
			{},
		)
		self.assertEqual(
			(named_branch["handle"], named_branch["output"]["branch_name"], named_branch["output"]["matched"]),
			("blank", "Blank revenue", True),
		)
		random_node = {"id": "experiment", "type": "condition.random_split", "config": {"branches": [{"handle": "a", "name": "A", "percentage": 50}, {"handle": "b", "name": "B", "percentage": 50}]}}
		random_run = MagicMock()
		random_run.name = "RUN-STABLE"
		random_token = MagicMock()
		random_token.occurrence = 0
		first_split = _execute_node(random_run, random_token, random_node, record, record, {})
		second_split = _execute_node(random_run, random_token, random_node, record, record, {})
		self.assertEqual(first_split, second_split)
		self.assertIn(first_split["handle"], {"a", "b"})
		switch = _execute_node(run, MagicMock(), {"id": "switch", "type": "condition.switch", "config": {"field": "score", "cases": [{"value": "0", "handle": "zero"}]}}, record, record, {})
		self.assertEqual((switch["handle"], switch["output"]["value"]), ("zero", "0"))
		with patch.object(frappe.db, "exists", return_value="OTHER") as exists:
			dedup = _execute_node(run, MagicMock(), {"id": "dedup", "type": "condition.deduplicate", "config": {"match_field": "score"}}, record, record, {})
		self.assertEqual(dedup["handle"], "duplicate")
		exists.assert_called_once()
		concat = _execute_node(run, MagicMock(), {"id": "concat", "type": "transform.value", "config": {"operation": "concat", "separator": "|", "values": [{"kind": "literal", "value": 0}, {"kind": "literal", "value": False}]}}, record, record, {})
		self.assertEqual(concat["output"]["value"], "0|False")
		date_field = next(field.fieldname for field in frappe.get_meta("Lead").fields if field.fieldtype in {"Date", "Datetime"})
		record[date_field] = None
		with execution_principal("Administrator", {"trace_id": "date-test"}):
			with self.assertRaisesRegex(AutomationError, "has no date value"):
				_execute_node(run, frappe._dict(output_json=None, name="TOKEN"), {"id": "until", "type": "delay.until_date", "config": {"field": date_field}}, record, record, {})
		with patch.object(engine, "get_system_timezone", return_value="UTC"):
			state = _business_hours_state({"timezone": "Asia/Kolkata", "start_time": "09:00", "end_time": "17:00", "weekdays": [0, 1, 2, 3, 4]}, datetime(2026, 8, 14, 18, 0))
		self.assertEqual(state, {"released": False, "due_at": "2026-08-17 03:30:00", "timezone": "Asia/Kolkata"})

	def test_business_hours_state_rejects_an_empty_timezone_cleanly(self):
		from finbyzai.workflow_builder.errors import AutomationError

		with self.assertRaises(AutomationError):
			_business_hours_state({"timezone": "", "start_time": "09:00", "end_time": "17:00"}, datetime(2026, 8, 14, 18, 0))

	def test_overnight_business_hours_window(self):
		# Rule 4.5: 22:00-06:00 on Mon-Fri. Hours after midnight belong to the evening the window opened.
		config = {"timezone": "Europe/Zurich", "start_time": "22:00", "end_time": "06:00", "weekdays": [0, 1, 2, 3, 4]}
		with patch.object(engine, "get_system_timezone", return_value="Europe/Zurich"):
			friday_late = _business_hours_state(config, datetime(2026, 11, 20, 23, 0))
			saturday_early = _business_hours_state(config, datetime(2026, 11, 21, 3, 0))
			sunday_early = _business_hours_state(config, datetime(2026, 11, 22, 3, 0))
			wednesday_noon = _business_hours_state(config, datetime(2026, 11, 18, 12, 0))
		self.assertTrue(friday_late["released"])
		self.assertTrue(saturday_early["released"])
		self.assertFalse(sunday_early["released"])
		self.assertEqual(sunday_early["due_at"], "2026-11-23 22:00:00")
		self.assertFalse(wednesday_noon["released"])
		self.assertEqual(wednesday_noon["due_at"], "2026-11-18 22:00:00")

	def test_action_window_without_times_uses_the_shared_default_window(self):
		default = {"timezone": "Europe/Zurich", "start": "22:00:00", "end": "06:00:00", "weekdays": [0, 1, 2, 3, 4], "enabled": 1}
		with patch("finbyzreach.email_marketing.default_sending_window", return_value=default):
			settings, issues = validate_settings({"execution_window": {"enabled": 1}}, "Lead", "Administrator")
		window = settings["execution_window"]
		self.assertEqual((window["timezone"], window["start_time"], window["end_time"]), ("Europe/Zurich", "22:00", "06:00"))
		self.assertNotIn("INVALID_EXECUTION_WINDOW", {issue["code"] for issue in issues})

	def test_exit_conditions_are_normalised_and_validated(self):
		settings, issues = validate_settings({"exit_on_unsubscribe": ["Marketing E-Mails", "Marketing E-Mails", " "], "exit_when_leaves_segment": ["No Such Segment"]}, "Lead", "Administrator")
		self.assertEqual(settings["exit_on_unsubscribe"], ["Marketing E-Mails"])
		codes = {issue["code"] for issue in issues}
		self.assertIn("INVALID_EXIT_SEGMENT", codes)
		_settings, issues = validate_settings({"exit_on_unsubscribe": ["Not A Type"]}, "Lead", "Administrator")
		self.assertIn("INVALID_EXIT_MAILING_TYPE", {issue["code"] for issue in issues})

	def test_record_leaves_when_unsubscribed_from_a_chosen_mailing_type(self):
		record = frappe._dict(doctype="Lead", name="LEAD-1", email_id="Person@Example.com")
		settings = {"exit_on_unsubscribe": ["Marketing E-Mails"]}
		with patch.object(frappe, "get_all", return_value=["pref-1"]) as lookup:
			self.assertEqual(engine._evaluate_run_policy(settings, {}, record), ("ELIGIBILITY_LOST", "UNSUBSCRIBED_FROM_MAILING_TYPE"))
		self.assertEqual(lookup.call_args.kwargs["filters"]["email"], ["in", ["person@example.com"]])
		with patch.object(frappe, "get_all", return_value=[]):
			self.assertEqual(engine._evaluate_run_policy(settings, {}, record)[0], "NO_CHANGE")

	def test_record_leaves_when_no_longer_in_the_chosen_segment(self):
		record = frappe._dict(doctype="Lead", name="LEAD-1")
		settings = {"exit_when_leaves_segment": ["Trade fair leads"]}
		with patch("finbyzreach.segments.is_segment_member", return_value=False):
			self.assertEqual(engine._evaluate_run_policy(settings, {}, record), ("ELIGIBILITY_LOST", "LEFT_SEGMENT"))
		with patch("finbyzreach.segments.is_segment_member", return_value=True):
			self.assertEqual(engine._evaluate_run_policy(settings, {}, record)[0], "NO_CHANGE")

	def test_overnight_action_window_is_valid_but_equal_times_are_not(self):
		window = {"enabled": 1, "timezone": "Europe/Zurich", "start_time": "22:00", "end_time": "06:00", "weekdays": [0, 1, 2, 3, 4]}
		_settings, issues = validate_settings({"execution_window": window}, "Lead", "Administrator")
		self.assertNotIn("INVALID_EXECUTION_WINDOW", {issue["code"] for issue in issues})
		_settings, issues = validate_settings({"execution_window": {**window, "end_time": "22:00"}}, "Lead", "Administrator")
		self.assertIn("INVALID_EXECUTION_WINDOW", {issue["code"] for issue in issues})

	def test_workflow_action_window_settings_are_normalized_and_validated(self):
		settings, issues = validate_settings(
			{"execution_window": {"enabled": 1, "timezone": "Asia/Kolkata", "start_time": "09:00", "end_time": "17:00", "weekdays": [0, 1, 2, 3, 4]}},
			"Lead",
			"Administrator",
		)
		self.assertFalse(issues)
		self.assertTrue(settings["execution_window"]["enabled"])
		_invalid, issues = validate_settings(
			{"execution_window": {"enabled": 1, "timezone": "Not/AZone", "start_time": "09:00", "end_time": "09:00", "weekdays": []}},
			"Lead",
			"Administrator",
		)
		self.assertTrue({"INVALID_EXECUTION_WINDOW", "INVALID_EXECUTION_DAYS", "INVALID_EXECUTION_TIMEZONE"}.issubset({issue["code"] for issue in issues}))
		with patch.object(frappe.db, "exists", return_value="Outgoing"):
			communication, communication_issues = validate_settings(
				{
					"communication": {
						"default_sender_name": "Finbyz Sales",
						"default_sender_email": "sales@example.com",
						"default_sms_sender": "FINBYZ",
						"stop_on_response": 1,
						"mark_responses_read": 1,
					}
				},
				"Lead",
				"Administrator",
			)
		self.assertFalse(communication_issues)
		self.assertEqual(communication["communication"]["default_sender_email"], "sales@example.com")
		self.assertTrue(communication["communication"]["stop_on_response"])

	def test_action_window_holds_only_action_nodes_and_skips_after_timer_release(self):
		run = MagicMock(name="run")
		run.name = "RUN-WINDOW"
		token = MagicMock(name="token")
		token.name = "TOKEN-WINDOW"
		token.output_json = None
		settings = {"execution_window": {"enabled": True, "timezone": "UTC", "start_time": "09:00", "end_time": "17:00", "weekdays": [0, 1, 2, 3, 4]}}
		timer = MagicMock()
		with patch.object(engine, "_business_hours_state", return_value={"released": False, "due_at": "2026-08-21 09:00:00", "timezone": "UTC"}), patch.object(frappe, "get_doc", return_value=timer), patch.object(engine, "_finish_or_continue") as finish:
			self.assertTrue(_hold_for_execution_window(run, token, {"id": "send", "type": "action.send_email"}, {}, settings))
		timer.insert.assert_called_once_with(ignore_permissions=True)
		finish.assert_called_once()
		token.output_json = '{"execution_window": true, "released": true}'
		with patch.object(engine, "_business_hours_state") as state:
			self.assertFalse(_hold_for_execution_window(run, token, {"id": "send", "type": "action.send_email"}, {}, settings))
			state.assert_not_called()
		self.assertFalse(_hold_for_execution_window(run, token, {"id": "branch", "type": "condition.if_else"}, {}, settings))

	def test_round_robin_resolves_email_to_user_identity(self):
		email = frappe.db.get_value("User", "Administrator", "email")
		self.assertEqual(_enabled_user_names([email]), ["Administrator"])

	def test_round_robin_explicit_user_mode_never_guesses_a_user_group(self):
		with (
			patch.object(engine.frappe.db, "exists", return_value=True),
			patch.object(engine, "_enabled_user_names", return_value=["Administrator"]) as enabled_users,
			patch.object(engine.frappe, "get_list") as get_list,
		):
			users, assignment = _round_robin_users({"assignment_type": "users", "users": ["Administrator"], "group": "Administrator"})
		self.assertEqual(users, ["Administrator"])
		self.assertEqual(assignment["assignment_type"], "users")
		enabled_users.assert_called_once_with(["Administrator"])
		get_list.assert_not_called()

	def test_round_robin_validates_frappe_assignment_permissions_not_owner_field(self):
		graph = empty_graph("Lead")
		graph["nodes"].append({
			"id": "round-robin",
			"type": "action.round_robin",
			"type_version": 2,
			"config": {"group": "Administrator"},
		})
		graph["edges"] = [{"id": "edge-1", "source": "trigger-1", "source_handle": "default", "target": "round-robin"}]
		codes = {issue["code"] for issue in validate_bindings(graph, "Administrator")}
		self.assertNotIn("FIELD_PERMISSION", codes)
		self.assertNotIn("TODO_PERMISSION", codes)

	def test_sms_and_webhook_record_bindings_are_permission_checked(self):
		graph = empty_graph("Lead")
		graph["nodes"].extend([
			{"id": "sms", "type": "action.send_sms", "type_version": 1, "config": {"recipient": {"kind": "record_field", "field": "missing_private_field"}, "message": {"kind": "literal", "value": "Hello"}, "purpose": "workflow"}},
			{"id": "webhook", "type": "action.webhook", "type_version": 1, "config": {"integration_secret": "missing", "url": "https://example.com", "payload": {"secret": {"kind": "record_field", "field": "missing_private_field"}}}},
		])
		graph["edges"] = [
			{"id": "e1", "source": "trigger-1", "source_handle": "default", "target": "sms"},
			{"id": "e2", "source": "sms", "source_handle": "default", "target": "webhook"},
		]
		permission_paths = {issue["path"] for issue in validate_bindings(graph, "Administrator") if issue["code"] == "FIELD_PERMISSION"}
		self.assertIn("nodes.sms.config.recipient", permission_paths)
		self.assertIn("nodes.webhook.config.payload", permission_paths)

	def test_associated_record_checks_linked_document_permission(self):
		record = frappe._dict(doctype="Lead", name="LEAD-TEST", customer="CUST-TEST")
		linked_record = MagicMock()
		linked_record.get.return_value = "Acme"
		linked_record.doctype = "Customer"
		linked_record.name = "CUST-TEST"
		with (
			execution_principal("Administrator", {"trace_id": "associated-test"}),
			patch.object(frappe, "get_doc", return_value=linked_record),
			patch.object(frappe, "has_permission", return_value=True) as has_permission,
		):
			result = _execute_node(
				MagicMock(), MagicMock(),
				{"id": "associated", "type": "transform.associated_record", "config": {"reference_field": "customer", "fetch_field": "customer_name"}},
				record, record, {},
			)
		has_permission.assert_any_call("Customer", ptype="read", doc=linked_record, user="Administrator")
		self.assertEqual(result["output"]["value"], "Acme")

	def test_reenrollment_policy_keeps_occurrence_idempotency(self):
		lead = frappe.get_doc({"doctype": "Lead", "first_name": "Re-enrollment Test"}).insert()
		created = create_workflow_record("Re-enrollment policy", "Lead")
		publish_workflow(created["workflow"], 0, reenrollment="ALWAYS")
		first = enroll(created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="event-one")
		second = enroll(created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="event-two")
		duplicate = enroll(created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="event-one")
		self.assertIsNotNone(first)
		self.assertIsNotNone(second)
		self.assertIsNone(duplicate)
		self.assertEqual(
			frappe.db.count("Automation Enrollment Ledger", {"workflow": created["workflow"], "record_name": lead.name}),
			2,
		)

	def test_pause_resume_disable_state_contract(self):
		created = create_workflow_record("State test", "Lead")
		publish_workflow(created["workflow"], 0)
		self.assertEqual(change_workflow_state(created["workflow"], "PAUSED")["status"], "PAUSED")
		self.assertEqual(change_workflow_state(created["workflow"], "ACTIVE")["status"], "ACTIVE")
		self.assertEqual(change_workflow_state(created["workflow"], "DISABLED")["status"], "DISABLED")

	def test_invalid_published_version_is_quarantined_and_cannot_reactivate(self):
		created = create_workflow_record("Invalid active version", "Lead")
		published = publish_workflow(created["workflow"], 0)
		graph = frappe.parse_json(
			frappe.db.get_value("Automation Workflow Version", published["version"], "graph_json")
		)
		graph["nodes"][0]["type"] = "trigger.document_insert"
		graph["nodes"][0]["config"] = {
			"condition": {"kind": "predicate", "field": "first_name", "operator": "not_contains", "value": None}
		}
		frappe.db.set_value(
			"Automation Workflow Version", published["version"], "graph_json", frappe.as_json(graph), update_modified=False
		)

		validation = validate_published_version(created["workflow"], published["version"])
		self.assertFalse(validation["valid"])
		self.assertIn("MISSING_CONDITION_VALUE", {issue["code"] for issue in validation["issues"]})

		quarantine_invalid_active_versions()
		self.assertEqual(frappe.db.get_value("Automation Workflow", created["workflow"], "status"), "PAUSED")
		self.assertEqual(
			frappe.db.count("Automation Trigger Subscription", {"workflow": created["workflow"], "active": 1}), 0
		)
		with self.assertRaisesRegex(AutomationError, "no longer safe to activate"):
			change_workflow_state(created["workflow"], "ACTIVE")

	def test_missing_published_version_fails_closed_without_crashing(self):
		created = create_workflow_record("Missing version", "Lead")
		validation = validate_published_version(created["workflow"], "missing-version")
		self.assertFalse(validation["valid"])
		self.assertEqual(validation["issues"][0]["code"], "VERSION_NOT_FOUND")

	def test_disable_cancels_active_durable_timers(self):
		lead = frappe.get_doc({"doctype": "Lead", "first_name": "Disable Timer Test"}).insert()
		created = create_workflow_record("Disable timer state", "Lead")
		graph = created["graph"]
		graph["nodes"].extend(
			[
				{"id": "delay", "type": "delay.fixed", "type_version": 1, "config": {"seconds": 3600}},
				{"id": "end", "type": "end.complete", "type_version": 1, "config": {}},
			]
		)
		graph["edges"] = [
			{"id": "edge-1", "source": "trigger-1", "source_handle": "default", "target": "delay"},
			{"id": "edge-2", "source": "delay", "source_handle": "default", "target": "end"},
		]
		saved = save_workflow_draft(created["workflow"], 0, graph)
		publish_workflow(created["workflow"], saved["draft_revision"])
		run_name = enroll(created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="disable-timer")
		execute_token(frappe.db.get_value("Automation Run Token", {"run": run_name, "node_id": "trigger-1"}, "name"))
		execute_token(frappe.db.get_value("Automation Run Token", {"run": run_name, "node_id": "delay"}, "name"))
		self.assertEqual(frappe.db.get_value("Automation Timer", {"run": run_name}, "status"), "ACTIVE")

		change_workflow_state(created["workflow"], "DISABLED")

		self.assertEqual(frappe.db.get_value("Automation Run", run_name, "status"), "CANCELLED")
		self.assertEqual(frappe.db.get_value("Automation Run Token", {"run": run_name, "node_id": "delay"}, "status"), "CANCELLED")
		self.assertEqual(frappe.db.get_value("Automation Timer", {"run": run_name}, "status"), "CANCELLED")
		self.assertIsNotNone(frappe.db.get_value("Automation Run", run_name, "completed_at"))
		self.assertIsNotNone(
			frappe.db.get_value("Automation Run Token", {"run": run_name, "node_id": "delay"}, "completed_at")
		)
		self.assertIsNotNone(frappe.db.get_value("Automation Timer", {"run": run_name}, "released_at"))

	def test_safe_action_chain_and_duplicate_delivery(self):
		lead = frappe.get_doc({"doctype": "Lead", "first_name": "Action Chain"}).insert()
		created = create_workflow_record("Safe actions", "Lead")
		graph = created["graph"]
		graph["nodes"].extend(
			[
				{
					"id": "update",
					"type": "action.update_record",
					"type_version": 1,
					"config": {"assignments": [{"field": "company_name", "value": {"kind": "literal", "value": "Updated by automation"}}]},
				},
				{
					"id": "create",
					"type": "action.create_record",
					"type_version": 1,
					"config": {"target_doctype": "Contact", "assignments": [{"field": "first_name", "value": {"kind": "literal", "value": "Created by automation"}}]},
				},
				{"id": "todo", "type": "action.create_todo", "type_version": 1, "config": {"allocated_to": "Administrator", "description": "Review automated lead", "priority": "High"}},
				{"id": "comment", "type": "action.add_comment", "type_version": 1, "config": {"content": "Automation completed its safe action chain."}},
				{"id": "notify", "type": "action.notify_user", "type_version": 1, "config": {"for_user": "Administrator", "subject": "Automation test", "message": "Safe action chain completed."}},
				{"id": "end", "type": "end.complete", "type_version": 1, "config": {}},
			]
		)
		sequence = ["trigger-1", "update", "create", "todo", "comment", "notify", "end"]
		graph["edges"] = [
			{"id": f"edge-{index}", "source": source, "source_handle": "default", "target": target}
			for index, (source, target) in enumerate(zip(sequence, sequence[1:]), 1)
		]
		saved = save_workflow_draft(created["workflow"], 0, graph)
		self.assertTrue(saved["valid"])
		publish_workflow(created["workflow"], 1)
		run_name = enroll(created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="safe-actions")

		while token_name := frappe.db.get_value("Automation Run Token", {"run": run_name, "status": "READY"}, "name"):
			execute_token(token_name)
		notification_filters = {
			"for_user": "Administrator",
			"type": "Alert",
			"subject": "Automation test",
			"document_type": "Lead",
			"document_name": lead.name,
		}
		self.assertEqual(frappe.db.count("Notification Log", notification_filters), 1)
		self.assertEqual(
			frappe.db.get_value("Notification Log", notification_filters, "email_content"),
			"Safe action chain completed.",
		)

		# Re-delivering completed tokens is a no-op and cannot duplicate effects.
		first_action = frappe.db.get_value("Automation Run Token", {"run": run_name, "node_id": "update"}, "name")
		execute_token(first_action)
		notify_action = frappe.db.get_value("Automation Run Token", {"run": run_name, "node_id": "notify"}, "name")
		execute_token(notify_action)

		self.assertEqual(frappe.db.get_value("Lead", lead.name, "company_name"), "Updated by automation")
		self.assertTrue(frappe.db.exists("Contact", {"first_name": "Created by automation"}))
		self.assertTrue(frappe.db.exists("ToDo", {"reference_type": "Lead", "reference_name": lead.name}))
		self.assertTrue(frappe.db.exists("Comment", {"reference_doctype": "Lead", "reference_name": lead.name, "comment_type": "Comment"}))
		self.assertEqual(frappe.db.count("Notification Log", notification_filters), 1)
		self.assertEqual(frappe.db.count("Automation Effect Ledger", {"run": run_name, "status": "COMPLETED"}), 5)
		self.assertEqual(frappe.db.get_value("Automation Run", run_name, "status"), "COMPLETED")

	def test_mark_communications_read_updates_only_unread_inbound_records(self):
		lead = frappe.get_doc({"doctype": "Lead", "first_name": "Conversation State"}).insert()

		def communication(direction: str, seen: int, subject: str):
			return frappe.get_doc(
				{
					"doctype": "Communication",
					"subject": subject,
					"content": subject,
					"communication_medium": "Email",
					"communication_type": "Communication",
					"status": "Open",
					"sent_or_received": direction,
					"reference_doctype": "Lead",
					"reference_name": lead.name,
					"seen": seen,
				}
			).insert(ignore_permissions=True)

		unread_inbound = communication("Received", 0, "Unread inbound")
		read_inbound = communication("Received", 1, "Read inbound")
		unread_outbound = communication("Sent", 0, "Unread outbound")

		created = create_workflow_record("Mark real communications read", "Lead")
		graph = created["graph"]
		graph["nodes"].append(
			{"id": "mark-read", "type": "action.mark_communications_read", "type_version": 1, "config": {}}
		)
		graph["edges"] = [
			{"id": "edge-1", "source": "trigger-1", "source_handle": "default", "target": "mark-read"}
		]
		saved = save_workflow_draft(created["workflow"], 0, graph)
		self.assertTrue(saved["valid"])
		publish_workflow(created["workflow"], saved["draft_revision"])
		run_name = enroll(created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="mark-read")
		while token_name := frappe.db.get_value("Automation Run Token", {"run": run_name, "status": "READY"}, "name"):
			execute_token(token_name)

		self.assertEqual(frappe.db.get_value("Communication", unread_inbound.name, "seen"), 1)
		self.assertEqual(frappe.db.get_value("Communication", unread_inbound.name, "unread_notification_sent"), 1)
		self.assertEqual(frappe.db.get_value("Communication", read_inbound.name, "seen"), 1)
		self.assertEqual(frappe.db.get_value("Communication", unread_outbound.name, "seen"), 0)
		output = frappe.parse_json(
			frappe.db.get_value("Automation Run Token", {"run": run_name, "node_id": "mark-read"}, "output_json")
		)
		self.assertEqual(output["updated"], 1)
		self.assertEqual(frappe.db.get_value("Automation Run", run_name, "status"), "COMPLETED")

	def test_create_todo_notifies_a_real_nonself_assignee_without_rendering_failure(self):
		assignee = f"workflow-assignee-{frappe.generate_hash(length=8)}@example.invalid"
		frappe.get_doc(
			{
				"doctype": "User",
				"email": assignee,
				"first_name": "Workflow Assignee",
				"enabled": 1,
				"user_type": "System User",
				"send_welcome_email": 0,
				"roles": [{"role": "System Manager"}],
			}
		).insert(ignore_permissions=True)
		lead = frappe.get_doc({"doctype": "Lead", "first_name": "Nonself Assignment"}).insert()
		created = create_workflow_record("Notify nonself assignee", "Lead")
		graph = created["graph"]
		graph["nodes"].append(
			{
				"id": "todo",
				"type": "action.create_todo",
				"type_version": 1,
				"config": {
					"allocated_to": assignee,
					"description": "Real assignment notification certification",
					"priority": "High",
				},
			}
		)
		graph["edges"] = [
			{"id": "edge-1", "source": "trigger-1", "source_handle": "default", "target": "todo"}
		]
		saved = save_workflow_draft(created["workflow"], 0, graph)
		self.assertTrue(saved["valid"], saved["validation"])
		publish_workflow(created["workflow"], saved["draft_revision"])
		run_name = enroll(created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="assignee")
		while token_name := frappe.db.get_value("Automation Run Token", {"run": run_name, "status": "READY"}, "name"):
			execute_token(token_name)

		self.assertEqual(frappe.db.get_value("Automation Run", run_name, "status"), "COMPLETED")
		self.assertTrue(
			frappe.db.exists(
				"ToDo",
				{
					"reference_type": "Lead",
					"reference_name": lead.name,
					"allocated_to": assignee,
					"status": "Open",
				},
			)
		)
		self.assertTrue(
			frappe.db.exists(
				"Notification Log",
				{"for_user": assignee, "type": "Assignment", "document_type": "Lead", "document_name": lead.name},
			)
		)

	def test_complete_goal_records_marker_and_ends_path(self):
		lead = frappe.get_doc({"doctype": "Lead", "first_name": "Goal Marker"}).insert()
		created = create_workflow_record("Complete named goal", "Lead")
		graph = created["graph"]
		graph["nodes"].extend(
			[
				{
					"id": "goal",
					"type": "action.complete_goal",
					"type_version": 1,
					"config": {"goal": "Qualified by certification"},
				},
				{
					"id": "must-not-run",
					"type": "action.add_comment",
					"type_version": 1,
					"config": {"content": "This action must not execute after the goal."},
				},
			]
		)
		graph["edges"] = [
			{"id": "edge-1", "source": "trigger-1", "source_handle": "default", "target": "goal"},
			{"id": "edge-2", "source": "goal", "source_handle": "default", "target": "must-not-run"},
		]
		saved = save_workflow_draft(created["workflow"], 0, graph)
		self.assertTrue(saved["valid"])
		publish_workflow(created["workflow"], saved["draft_revision"])
		run_name = enroll(created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="goal")
		while token_name := frappe.db.get_value("Automation Run Token", {"run": run_name, "status": "READY"}, "name"):
			execute_token(token_name)

		self.assertEqual(frappe.db.get_value("Automation Run", run_name, "status"), "COMPLETED")
		self.assertFalse(frappe.db.exists("Automation Run Token", {"run": run_name, "node_id": "must-not-run"}))
		goal_output = frappe.parse_json(
			frappe.db.get_value("Automation Run Token", {"run": run_name, "node_id": "goal"}, "output_json")
		)
		self.assertEqual(goal_output, {"goal": "Qualified by certification", "terminate_path": True})
		event_payload = frappe.parse_json(
			frappe.db.get_value(
				"Automation Run Event",
				{"run": run_name, "event_type": "NODE_COMPLETED", "node_id": "goal"},
				"payload_json",
			)
		)
		self.assertEqual(event_payload["goal"], "Qualified by certification")

	def test_remove_from_workflow_cancels_waiting_run_and_closes_durable_state(self):
		lead = frappe.get_doc({"doctype": "Lead", "first_name": "Remove From Workflow"}).insert()
		target = create_workflow_record("Removal target", "Lead")
		target_graph = target["graph"]
		target_graph["nodes"].append(
			{"id": "delay", "type": "delay.fixed", "type_version": 1, "config": {"seconds": 3600}}
		)
		target_graph["edges"] = [
			{"id": "edge-1", "source": "trigger-1", "source_handle": "default", "target": "delay"}
		]
		target_saved = save_workflow_draft(target["workflow"], 0, target_graph)
		publish_workflow(target["workflow"], target_saved["draft_revision"])
		target_run = enroll(target["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="wait")
		for node_id in ("trigger-1", "delay"):
			execute_token(
				frappe.db.get_value("Automation Run Token", {"run": target_run, "node_id": node_id}, "name")
			)
		self.assertEqual(frappe.db.get_value("Automation Run", target_run, "status"), "WAITING")

		remover = create_workflow_record("Removal controller", "Lead")
		remover_graph = remover["graph"]
		remover_graph["nodes"].append(
			{
				"id": "remove",
				"type": "action.remove_from_workflow",
				"type_version": 1,
				"config": {"target_workflow": target["workflow"]},
			}
		)
		remover_graph["edges"] = [
			{"id": "edge-1", "source": "trigger-1", "source_handle": "default", "target": "remove"}
		]
		remover_saved = save_workflow_draft(remover["workflow"], 0, remover_graph)
		self.assertTrue(remover_saved["valid"])
		publish_workflow(remover["workflow"], remover_saved["draft_revision"])
		remover_run = enroll(remover["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="remove")
		while token_name := frappe.db.get_value("Automation Run Token", {"run": remover_run, "status": "READY"}, "name"):
			execute_token(token_name)

		target_state = frappe.db.get_value(
			"Automation Run", target_run, ["status", "completed_at", "error_code"], as_dict=True
		)
		self.assertEqual(target_state.status, "CANCELLED")
		self.assertIsNotNone(target_state.completed_at)
		self.assertEqual(target_state.error_code, "REMOVED_BY_WORKFLOW")
		delay_token = frappe.db.get_value(
			"Automation Run Token",
			{"run": target_run, "node_id": "delay"},
			["status", "completed_at", "lease_owner", "lease_until"],
			as_dict=True,
		)
		self.assertEqual(delay_token.status, "CANCELLED")
		self.assertIsNotNone(delay_token.completed_at)
		self.assertIsNone(delay_token.lease_owner)
		self.assertIsNone(delay_token.lease_until)
		timer = frappe.db.get_value(
			"Automation Timer", {"run": target_run}, ["status", "released_at"], as_dict=True
		)
		self.assertEqual(timer.status, "CANCELLED")
		self.assertIsNotNone(timer.released_at)
		remove_output = frappe.parse_json(
			frappe.db.get_value("Automation Run Token", {"run": remover_run, "node_id": "remove"}, "output_json")
		)
		self.assertEqual(remove_output["cancelled_runs"], 1)

	def test_advanced_internal_actions_execute_on_real_records_and_remain_idempotent(self):
		lead = frappe.get_doc({"doctype": "Lead", "first_name": "Advanced Action Certification"}).insert()
		created = create_workflow_record("Advanced internal actions", "Lead")
		graph = created["graph"]
		graph["nodes"].extend(
			[
				{
					"id": "note",
					"type": "action.create_note",
					"type_version": 1,
					"config": {"title": "Certified workflow note", "content": "Created from a real Lead."},
				},
				{"id": "copy", "type": "action.copy_record", "type_version": 1, "config": {}},
				{
					"id": "assign",
					"type": "action.create_todo",
					"type_version": 1,
					"config": {
						"allocated_to": "Administrator",
						"description": "Assignment closed by the next workflow action",
						"priority": "Medium",
					},
				},
				{"id": "unassign", "type": "action.unassign_record", "type_version": 1, "config": {}},
				{
					"id": "jump",
					"type": "action.go_to",
					"type_version": 1,
					"config": {"target_node_id": "final-comment"},
				},
				{
					"id": "final-comment",
					"type": "action.add_comment",
					"type_version": 1,
					"config": {"content": "Reached through Go to."},
				},
			]
		)
		sequence = ["trigger-1", "note", "copy", "assign", "unassign", "jump"]
		graph["edges"] = [
			{"id": f"edge-{index}", "source": source, "source_handle": "default", "target": target}
			for index, (source, target) in enumerate(zip(sequence, sequence[1:]), 1)
		]
		saved = save_workflow_draft(created["workflow"], 0, graph)
		self.assertTrue(saved["valid"], saved["validation"])
		publish_workflow(created["workflow"], saved["draft_revision"])
		lead_count_before = frappe.db.count("Lead", {"first_name": "Advanced Action Certification"})
		run_name = enroll(created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="advanced")
		while token_name := frappe.db.get_value("Automation Run Token", {"run": run_name, "status": "READY"}, "name"):
			execute_token(token_name)

		note_output = frappe.parse_json(
			frappe.db.get_value("Automation Run Token", {"run": run_name, "node_id": "note"}, "output_json")
		)
		self.assertTrue(frappe.db.exists("Note", note_output["note"]))
		self.assertIn(lead.name, frappe.db.get_value("Note", note_output["note"], "content"))
		copy_output = frappe.parse_json(
			frappe.db.get_value("Automation Run Token", {"run": run_name, "node_id": "copy"}, "output_json")
		)
		self.assertNotEqual(copy_output["name"], lead.name)
		self.assertTrue(frappe.db.exists("Lead", copy_output["name"]))
		self.assertEqual(
			frappe.db.count("Lead", {"first_name": "Advanced Action Certification"}),
			lead_count_before + 1,
		)
		self.assertFalse(
			frappe.db.exists(
				"ToDo",
				{"reference_type": "Lead", "reference_name": lead.name, "status": "Open"},
			)
		)
		self.assertTrue(frappe.db.exists("Automation Run Token", {"run": run_name, "node_id": "final-comment"}))

		# A duplicated worker delivery must reuse the completed effect instead of
		# creating another Lead or Note.
		execute_token(frappe.db.get_value("Automation Run Token", {"run": run_name, "node_id": "copy"}, "name"))
		self.assertEqual(
			frappe.db.count("Lead", {"first_name": "Advanced Action Certification"}),
			lead_count_before + 1,
		)
		self.assertEqual(frappe.db.get_value("Automation Run", run_name, "status"), "COMPLETED")

	def test_create_note_and_add_comment_escape_record_html(self):
		payload = "<img src=x onerror=alert(1)>"
		lead = frappe.get_doc({"doctype": "Lead", "first_name": "XSS Certification", "job_title": payload}).insert()
		created = create_workflow_record("XSS escaping check", "Lead")
		graph = created["graph"]
		graph["nodes"].extend(
			[
				{
					"id": "note",
					"type": "action.create_note",
					"type_version": 1,
					"config": {"title": "{{ doc.job_title }}", "content": "{{ doc.job_title }}"},
				},
				{
					"id": "comment",
					"type": "action.add_comment",
					"type_version": 1,
					"config": {"content": "{{ doc.job_title }}"},
				},
			]
		)
		graph["edges"] = [{"id": "edge-1", "source": "trigger-1", "source_handle": "default", "target": "note"}]
		graph["edges"].append({"id": "edge-2", "source": "note", "source_handle": "default", "target": "comment"})
		saved = save_workflow_draft(created["workflow"], 0, graph)
		self.assertTrue(saved["valid"], saved["validation"])
		publish_workflow(created["workflow"], saved["draft_revision"])
		run_name = enroll(created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="xss")
		while token_name := frappe.db.get_value("Automation Run Token", {"run": run_name, "status": "READY"}, "name"):
			execute_token(token_name)

		note_output = frappe.parse_json(
			frappe.db.get_value("Automation Run Token", {"run": run_name, "node_id": "note"}, "output_json")
		)
		note_content = frappe.db.get_value("Note", note_output["note"], "content")
		note_title = frappe.db.get_value("Note", note_output["note"], "title")
		self.assertNotIn("<img", note_content)
		self.assertIn("&lt;img", note_content)
		self.assertNotIn("<img", note_title)

		comment = frappe.get_all(
			"Comment",
			filters={"reference_doctype": "Lead", "reference_name": lead.name, "comment_type": "Comment"},
			fields=["content"],
		)
		self.assertTrue(comment)
		self.assertNotIn("<img", comment[0].content)
		self.assertIn("&lt;img", comment[0].content)

	def test_create_note_is_skipped_without_note_create_permission(self):
		lead = frappe.get_doc({"doctype": "Lead", "first_name": "Note Permission Certification"}).insert()
		created = create_workflow_record("Note permission check", "Lead")
		graph = created["graph"]
		graph["nodes"].append(
			{
				"id": "note",
				"type": "action.create_note",
				"type_version": 1,
				"config": {"title": "Blocked note", "content": "Should not be created."},
			}
		)
		graph["edges"] = [{"id": "edge-1", "source": "trigger-1", "source_handle": "default", "target": "note"}]
		saved = save_workflow_draft(created["workflow"], 0, graph)
		self.assertTrue(saved["valid"], saved["validation"])
		publish_workflow(created["workflow"], saved["draft_revision"])
		run_name = enroll(created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="note-denied")

		real_has_permission = frappe.has_permission

		def _deny_note_create(doctype, ptype=None, *args, **kwargs):
			if doctype == "Note" and ptype == "create":
				return False
			return real_has_permission(doctype, ptype, *args, **kwargs)

		notes_before = frappe.db.count("Note")
		with patch.object(frappe, "has_permission", side_effect=_deny_note_create):
			while token_name := frappe.db.get_value("Automation Run Token", {"run": run_name, "status": "READY"}, "name"):
				execute_token(token_name)

		self.assertEqual(frappe.db.count("Note"), notes_before)
		note_output = frappe.parse_json(
			frappe.db.get_value("Automation Run Token", {"run": run_name, "node_id": "note"}, "output_json")
		)
		self.assertIsNone(note_output["note"])
		self.assertEqual(note_output.get("skipped"), "no_create_permission")
		self.assertEqual(frappe.db.get_value("Automation Run", run_name, "status"), "COMPLETED")

	def test_stale_external_effect_requires_operator_reconciliation_without_resending(self):
		lead = frappe.get_doc(
			{"doctype": "Lead", "first_name": "External Recovery", "email_id": "recovery@example.com"}
		).insert()
		created = create_workflow_record("External recovery", "Lead")
		graph = created["graph"]
		graph["nodes"].append(
			{
				"id": "email",
				"type": "action.send_email",
				"type_version": 2,
				"config": {
					"content_mode": "inline",
					"recipient": {"kind": "record_field", "field": "email_id"},
					"subject": {"kind": "literal", "value": "Recovery check"},
					"subscription_topic": "Transactional",
					"message": {
						"kind": "literal",
						"value": "This job must not be resent automatically.",
					},
				},
			}
		)
		graph["edges"] = [
			{"id": "edge-email", "source": "trigger-1", "source_handle": "default", "target": "email"}
		]
		save_workflow_draft(created["workflow"], 0, graph)
		publish_workflow(created["workflow"], 1)
		with patch.object(frappe, "enqueue") as enqueue:
			run_name = enroll(
				created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="external-recovery"
			)
			while token_name := frappe.db.get_value(
				"Automation Run Token", {"run": run_name, "status": "READY"}, "name"
			):
				execute_token(token_name)
			enqueue.reset_mock()
			ledger_name = frappe.db.get_value(
				"Automation Effect Ledger", {"run": run_name, "status": "PENDING"}, "name"
			)
			frappe.db.set_value(
				"Automation Effect Ledger",
				ledger_name,
				"modified",
				frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-60),
				update_modified=False,
			)
			self.assertGreaterEqual(recover_stale_external_effects(), 1)
			enqueue.assert_called_once()
			self.assertEqual(
				frappe.db.get_value("Automation Effect Ledger", ledger_name, "status"), "PENDING"
			)

			# Once a worker has atomically claimed the provider call, a stale result
			# can no longer be retried safely and must require reconciliation.
			waiting_token = frappe.db.get_value(
				"Automation Run Token", {"run": run_name, "node_id": "email", "status": "WAITING"}, "name"
			)
			self.assertIsNotNone(engine._claim_external_effect_delivery(ledger_name, waiting_token))
			self.assertIsNone(engine._claim_external_effect_delivery(ledger_name, waiting_token))
			frappe.db.set_value(
				"Automation Effect Ledger",
				ledger_name,
				"modified",
				frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-60),
				update_modified=False,
			)
			enqueue.reset_mock()
			self.assertGreaterEqual(recover_stale_external_effects(), 1)
			enqueue.assert_not_called()

		self.assertEqual(
			frappe.db.get_value("Automation Effect Ledger", ledger_name, "status"), "UNKNOWN_COMMIT"
		)
		self.assertEqual(frappe.db.get_value("Automation Run", run_name, "status"), "WAITING")
		self.assertEqual(
			frappe.db.get_value(
				"Automation Action Attempt", {"run": run_name, "node_id": "email"}, "status"
			),
			"UNKNOWN_COMMIT",
		)
		self.assertTrue(
			frappe.db.exists(
				"Automation Dead Letter",
				{"source_type": "EXTERNAL", "source_name": ledger_name, "status": "OPEN"},
			)
		)
		self.assertEqual(recover_stale_external_effects(), 0)

	def test_paused_external_effect_is_held_and_resumes_without_losing_its_queue_state(self):
		lead = frappe.get_doc(
			{
				"doctype": "Lead",
				"first_name": "Paused External",
				"email_id": f"paused-{frappe.generate_hash(length=8)}@example.com",
			}
		).insert()
		created = create_workflow_record("Paused external effect", "Lead")
		graph = created["graph"]
		graph["nodes"].append(
			{
				"id": "email",
				"type": "action.send_email",
				"type_version": 2,
				"config": {
					"content_mode": "inline",
					"recipient": {"kind": "record_field", "field": "email_id"},
					"subject": {"kind": "literal", "value": "Pause check"},
					"subscription_topic": "Transactional",
					"message": {"kind": "literal", "value": "Resume safely."},
				},
			}
		)
		graph["edges"] = [
			{"id": "edge-email", "source": "trigger-1", "source_handle": "default", "target": "email"}
		]
		save_workflow_draft(created["workflow"], 0, graph)
		publish_workflow(created["workflow"], 1)
		with patch.object(frappe, "enqueue") as enqueue:
			run_name = enroll(
				created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="paused-external"
			)
			while token_name := frappe.db.get_value(
				"Automation Run Token", {"run": run_name, "status": "READY"}, "name"
			):
				execute_token(token_name)
			token_name = frappe.db.get_value(
				"Automation Run Token", {"run": run_name, "node_id": "email", "status": "WAITING"}, "name"
			)
			ledger_name = frappe.db.get_value(
				"Automation Effect Ledger", {"run": run_name, "status": "PENDING"}, "name"
			)
			change_workflow_state(created["workflow"], "PAUSED")
			engine.execute_external_effect(ledger_name, token_name)
			self.assertEqual(frappe.db.get_value("Automation Run Token", token_name, "status"), "HELD")
			self.assertEqual(frappe.db.get_value("Automation Effect Ledger", ledger_name, "status"), "PENDING")

			change_workflow_state(created["workflow"], "ACTIVE")
			self.assertEqual(engine.resume_held_tokens(created["workflow"]), 1)
			self.assertEqual(frappe.db.get_value("Automation Run Token", token_name, "status"), "READY")
			enqueue.assert_called()

	def test_timers_of_a_paused_workflow_do_not_starve_other_workflows(self):
		def waiting_run(title):
			lead = frappe.get_doc({"doctype": "Lead", "first_name": title}).insert()
			created = create_workflow_record(title, "Lead")
			graph = created["graph"]
			graph["nodes"].extend([
				{"id": "delay", "type": "delay.fixed", "type_version": 1, "config": {"seconds": 60}},
				{"id": "end", "type": "end.complete", "type_version": 1, "config": {}},
			])
			graph["edges"] = [
				{"id": "edge-1", "source": "trigger-1", "source_handle": "default", "target": "delay"},
				{"id": "edge-2", "source": "delay", "source_handle": "default", "target": "end"},
			]
			save_workflow_draft(created["workflow"], 0, graph)
			publish_workflow(created["workflow"], 1)
			run_name = enroll(created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key=title)
			for node in ("trigger-1", "delay"):
				execute_token(frappe.db.get_value("Automation Run Token", {"run": run_name, "node_id": node}, "name"))
			timer = frappe.db.get_value("Automation Timer", {"run": run_name, "status": "ACTIVE"}, "name")
			return created["workflow"], run_name, timer

		paused_workflow, _paused_run, paused_timer = waiting_run("Paused starve")
		_active_workflow, active_run, active_timer = waiting_run("Active starve")
		frappe.db.set_value("Automation Timer", paused_timer, "due_at", "2000-01-01 00:00:00")
		frappe.db.set_value("Automation Timer", active_timer, "due_at", "2000-01-02 00:00:00")
		frappe.db.set_value("Automation Workflow", paused_workflow, "status", "PAUSED")
		# Batch of one: the older paused timer used to take the only slot on every tick.
		with patch.object(engine, "int_setting", side_effect=lambda name, default: 1 if name == "timer_batch_size" else default):
			self.assertEqual(release_due_timers(), 1)
		self.assertEqual(frappe.db.get_value("Automation Timer", active_timer, "status"), "RELEASED")
		self.assertEqual(frappe.db.get_value("Automation Timer", paused_timer, "status"), "ACTIVE")

	def test_fixed_delay_uses_durable_timer(self):
		lead = frappe.get_doc({"doctype": "Lead", "first_name": "Timer Test"}).insert()
		created = create_workflow_record("Timer workflow", "Lead")
		graph = created["graph"]
		graph["nodes"].extend(
			[
				{"id": "delay", "type": "delay.fixed", "type_version": 1, "config": {"seconds": 60}},
				{"id": "end", "type": "end.complete", "type_version": 1, "config": {}},
			]
		)
		graph["edges"] = [
			{"id": "edge-1", "source": "trigger-1", "source_handle": "default", "target": "delay"},
			{"id": "edge-2", "source": "delay", "source_handle": "default", "target": "end"},
		]
		save_workflow_draft(created["workflow"], 0, graph)
		publish_workflow(created["workflow"], 1)
		run_name = enroll(created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="timer")
		execute_token(frappe.db.get_value("Automation Run Token", {"run": run_name, "node_id": "trigger-1"}, "name"))
		execute_token(frappe.db.get_value("Automation Run Token", {"run": run_name, "node_id": "delay"}, "name"))
		self.assertEqual(frappe.db.get_value("Automation Run", run_name, "status"), "WAITING")
		timer_name = frappe.db.get_value("Automation Timer", {"run": run_name, "status": "ACTIVE"}, "name")
		self.assertIsNotNone(timer_name)
		frappe.db.set_value("Automation Timer", timer_name, "due_at", "2000-01-01 00:00:00")
		self.assertEqual(release_due_timers(), 1)
		execute_token(frappe.db.get_value("Automation Run Token", {"run": run_name, "node_id": "delay"}, "name"))
		execute_token(frappe.db.get_value("Automation Run Token", {"run": run_name, "node_id": "end"}, "name"))
		self.assertEqual(frappe.db.get_value("Automation Run", run_name, "status"), "COMPLETED")

	def test_operator_cancellation_closes_waiting_token_and_timer_evidence(self):
		lead = frappe.get_doc({"doctype": "Lead", "first_name": "Operator Cancellation"}).insert()
		created = create_workflow_record("Operator cancellation", "Lead")
		graph = created["graph"]
		graph["nodes"].append(
			{"id": "delay", "type": "delay.fixed", "type_version": 1, "config": {"seconds": 3600}}
		)
		graph["edges"] = [
			{"id": "edge-1", "source": "trigger-1", "source_handle": "default", "target": "delay"}
		]
		saved = save_workflow_draft(created["workflow"], 0, graph)
		publish_workflow(created["workflow"], saved["draft_revision"])
		run_name = enroll(created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key="cancel")
		for node_id in ("trigger-1", "delay"):
			execute_token(frappe.db.get_value("Automation Run Token", {"run": run_name, "node_id": node_id}, "name"))

		self.assertEqual(cancel_run_record(run_name)["status"], "CANCELLED")
		token = frappe.db.get_value(
			"Automation Run Token",
			{"run": run_name, "node_id": "delay"},
			["status", "completed_at", "lease_owner", "lease_until"],
			as_dict=True,
		)
		self.assertEqual(token.status, "CANCELLED")
		self.assertIsNotNone(token.completed_at)
		self.assertIsNone(token.lease_owner)
		self.assertIsNone(token.lease_until)
		timer = frappe.db.get_value(
			"Automation Timer", {"run": run_name}, ["status", "released_at"], as_dict=True
		)
		self.assertEqual(timer.status, "CANCELLED")
		self.assertIsNotNone(timer.released_at)

	def test_event_wait_releases_to_event_branch_and_timeout_branch(self):
		def create_run(key: str):
			lead = frappe.get_doc({"doctype": "Lead", "first_name": f"Event Wait {key}"}).insert()
			created = create_workflow_record(f"Event wait {key}", "Lead")
			graph = created["graph"]
			graph["nodes"].extend([
				{"id": "wait", "type": "delay.until_event", "type_version": 1, "config": {"event_topic": "crm.lead.qualified", "event_filter": {"kind": "predicate", "field": "score", "operator": "gte", "value": 10}, "timeout_seconds": 3600}},
				{"id": "event-end", "type": "end.complete", "type_version": 1, "config": {}},
				{"id": "timeout-end", "type": "end.complete", "type_version": 1, "config": {}},
			])
			graph["edges"] = [
				{"id": "e1", "source": "trigger-1", "source_handle": "default", "target": "wait"},
				{"id": "e2", "source": "wait", "source_handle": "event", "target": "event-end"},
				{"id": "e3", "source": "wait", "source_handle": "timeout", "target": "timeout-end"},
			]
			self.assertTrue(save_workflow_draft(created["workflow"], 0, graph)["valid"])
			publish_workflow(created["workflow"], 1)
			run = enroll(created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key=key)
			execute_token(frappe.db.get_value("Automation Run Token", {"run": run, "node_id": "trigger-1"}, "name"))
			execute_token(frappe.db.get_value("Automation Run Token", {"run": run, "node_id": "wait"}, "name"))
			return run

		event_run = create_run("event")
		timer_state = frappe.db.get_value("Automation Timer", {"run": event_run}, ["name", "timer_type", "status", "token"], as_dict=True)
		self.assertEqual((timer_state.timer_type, timer_state.status, frappe.db.get_value("Automation Run Token", timer_state.token, "status")), ("TIMEOUT", "ACTIVE", "WAITING"))
		event_lead = frappe.db.get_value("Automation Run", event_run, "record_name")
		with patch.object(engine, "_queue_token"):
			self.assertEqual(release_event_waiters("crm.lead.qualified", {"score": 9}, record_doctype="Lead", record_name=event_lead), 0)
			self.assertEqual(release_event_waiters("crm.lead.qualified", {"score": 10}, record_doctype="Lead", record_name="OTHER"), 0)
			self.assertEqual(release_event_waiters("crm.lead.qualified", {"score": 10}, record_doctype="Lead", record_name=event_lead), 1)
		wait_token = frappe.get_doc("Automation Run Token", {"run": event_run, "node_id": "wait"})
		self.assertEqual(frappe.parse_json(wait_token.output_json)["event_payload"], {"score": 10})
		execute_token(wait_token.name)
		self.assertTrue(frappe.db.exists("Automation Run Token", {"run": event_run, "node_id": "event-end"}))

		timeout_run = create_run("timeout")
		frappe.db.set_value("Automation Timer", {"run": timeout_run}, "due_at", "2000-01-01 00:00:00")
		with patch.object(engine, "_queue_token"):
			self.assertEqual(release_due_timers(), 1)
		wait_token = frappe.get_doc("Automation Run Token", {"run": timeout_run, "node_id": "wait"})
		self.assertTrue(frappe.parse_json(wait_token.output_json)["timed_out"])
		execute_token(wait_token.name)
		self.assertTrue(frappe.db.exists("Automation Run Token", {"run": timeout_run, "node_id": "timeout-end"}))

	def test_event_wait_can_be_indefinite_and_a_late_event_cannot_beat_timeout(self):
		def create_run(key: str, *, indefinite: bool):
			lead = frappe.get_doc({"doctype": "Lead", "first_name": f"Modern event wait {key}"}).insert()
			created = create_workflow_record(f"Modern event wait {key}", "Lead")
			graph = created["graph"]
			config = {
				"data_source": "enrolled_record",
				"event_topic": "record.updated",
				"event_filter": None,
				"timeout_mode": "indefinite" if indefinite else "duration",
				"branch_on_timeout": 0 if indefinite else 1,
			}
			if not indefinite:
				config["timeout_seconds"] = 60
			graph["nodes"].extend([
				{"id": "wait", "type": "delay.until_event", "type_version": 2, "config": config},
				{"id": "event-end", "type": "end.complete", "type_version": 1, "config": {}},
			])
			graph["edges"] = [
				{"id": "e1", "source": "trigger-1", "source_handle": "default", "target": "wait"},
				{"id": "e2", "source": "wait", "source_handle": "default" if indefinite else "event", "target": "event-end"},
			]
			if not indefinite:
				graph["nodes"].append({"id": "timeout-end", "type": "end.complete", "type_version": 1, "config": {}})
				graph["edges"].append({"id": "e3", "source": "wait", "source_handle": "timeout", "target": "timeout-end"})
			self.assertTrue(save_workflow_draft(created["workflow"], 0, graph)["valid"])
			publish_workflow(created["workflow"], 1)
			run = enroll(created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key=key)
			execute_token(frappe.db.get_value("Automation Run Token", {"run": run, "node_id": "trigger-1"}, "name"))
			execute_token(frappe.db.get_value("Automation Run Token", {"run": run, "node_id": "wait"}, "name"))
			return lead, run

		lead, indefinite_run = create_run("indefinite", indefinite=True)
		timer = frappe.db.get_value("Automation Timer", {"run": indefinite_run}, ["timer_type", "due_at"], as_dict=True)
		self.assertEqual(timer.timer_type, "EVENT_WAIT")
		self.assertIsNone(timer.due_at)
		self.assertEqual(release_due_timers(), 0)
		with patch.object(engine, "_queue_token"):
			self.assertEqual(release_event_waiters("record.updated", {"changed_fields": ["status"]}, record_doctype="Lead", record_name=lead.name), 1)

		late_lead, late_run = create_run("late", indefinite=False)
		frappe.db.set_value("Automation Timer", {"run": late_run}, "due_at", "2000-01-01 00:00:00")
		with patch.object(engine, "_queue_token"):
			self.assertEqual(release_event_waiters("record.updated", {"changed_fields": ["status"]}, record_doctype="Lead", record_name=late_lead.name), 1)
		late_state = frappe.parse_json(frappe.db.get_value("Automation Run Token", {"run": late_run, "node_id": "wait"}, "output_json"))
		self.assertTrue(late_state["timed_out"])
		self.assertEqual(late_state["matched_handle"], "timeout")

		queued_lead, queued_run = create_run("queued-before-deadline", indefinite=False)
		queued_timer = frappe.db.get_value("Automation Timer", {"run": queued_run}, "name")
		created_at = frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-3)
		occurred_at = frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-2)
		due_at = frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-1)
		frappe.db.set_value("Automation Timer", queued_timer, {"creation": created_at, "due_at": due_at}, update_modified=False)
		with patch.object(engine, "_queue_token"):
			self.assertEqual(release_event_waiters(
				"record.updated",
				{"changed_fields": ["status"], "occurred_at": str(occurred_at)},
				record_doctype="Lead",
				record_name=queued_lead.name,
			), 1)
		queued_state = frappe.parse_json(frappe.db.get_value("Automation Run Token", {"run": queued_run, "node_id": "wait"}, "output_json"))
		self.assertFalse(queued_state["timed_out"])
		self.assertEqual(queued_state["matched_handle"], "event")
