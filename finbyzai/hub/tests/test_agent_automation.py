from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.finbyzai_hub.doctype.agent_automation import agent_automation
from finbyzai.workflow_builder.engine import _agent_automation_limit_hit
from finbyzai.workflow_builder.schema import validate_graph


class TestAgentAutomation(IntegrationTestCase):
	def test_flow_draft_reuses_workflow_trigger_and_bindings(self):
		doc = frappe._dict(
			primary_doctype="Lead",
			agent="finbyzai/company_research",
			run_as="service@example.test",
			prompt_template="Research {{ doc.website }}",
			when_json=[
				{"type": "trigger.document_insert", "config": {}},
				{"type": "trigger.document_change", "config": {"watch_fields": ["website"]}},
			],
			field_mapping={"industry": "industry"},
		)
		graph = agent_automation._graph(doc)
		self.assertEqual(graph["nodes"][0]["type"], "trigger.any")
		self.assertEqual(graph["nodes"][0]["config"]["triggers"][1]["config"]["watch_fields"], ["website"])
		self.assertEqual(graph["nodes"][1]["config"]["output_schema"], {"type": "object"})
		self.assertEqual(graph["nodes"][2]["config"]["assignments"][0]["value"]["path"], "answer.industry")
		result = validate_graph(graph, primary_doctype="Lead")
		self.assertTrue(result["valid"], result["issues"])

	def test_ai_function_draft_uses_configured_input(self):
		doc = frappe._dict(
			primary_doctype="Lead",
			ai_function="classify",
			run_as="service@example.test",
			function_input="description",
			prompt_template="{{ doc.company_name }}",
		)
		graph = agent_automation._graph(doc)
		self.assertEqual(graph["nodes"][0]["type"], "trigger.manual")
		self.assertEqual(graph["nodes"][1]["config"]["inputs"], {"description": "{{ doc.company_name }}"})

	def test_administrator_is_refused_before_draft_creation(self):
		doc = frappe._dict(run_as="Administrator", agent="finbyzai/company_research")
		with self.assertRaises(frappe.PermissionError):
			agent_automation._check_definition(doc)

	def test_existing_draft_is_returned_without_overwriting_editor_changes(self):
		doc = frappe._dict(workflow="AWF-1", check_permission=lambda _perm: None)
		with (
			patch.object(agent_automation.registry, "require_builder"),
			patch.object(frappe, "get_doc", return_value=doc),
			patch.object(agent_automation.authoring, "save_workflow_draft") as save,
		):
			self.assertEqual(agent_automation.open_workflow_draft("agent-config"), {"workflow": "AWF-1"})
		save.assert_not_called()

	def test_debounce_checks_only_the_enrolled_record(self):
		with patch.object(frappe, "get_all", return_value=["run-1"]) as get_runs:
			self.assertEqual(
				_agent_automation_limit_hit("workflow", "lead-1", {"debounce_seconds": 60}),
				"AUTOMATION_DEBOUNCED",
			)
		self.assertEqual(get_runs.call_args.kwargs["filters"]["record_key"], "lead-1")
		self.assertNotIn("for_update", get_runs.call_args.kwargs)  # frappe.get_all rejects it

	def test_rate_limit_counts_across_all_records(self):
		with patch.object(frappe, "get_all", return_value=["run-1", "run-2"]) as get_runs:
			self.assertEqual(
				_agent_automation_limit_hit("workflow", "lead-1", {"max_runs_per_hour": 2}),
				"AUTOMATION_RATE_LIMIT",
			)
		self.assertNotIn("record_key", get_runs.call_args.kwargs["filters"])
		self.assertEqual(get_runs.call_args.kwargs["limit_page_length"], 2)
