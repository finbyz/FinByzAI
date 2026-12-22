from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.hub import flow_bridge, flow_tasks
from finbyzai.hub.functions import FunctionError

SCHEMA = {"type": "object", "properties": {"size": {"type": "string"}}, "required": ["size"], "additionalProperties": False}
TASK = flow_tasks.FlowTask(
	app="ai_crm", name="sample", description="Sample", model="anthropic/claude-haiku-5-5",
	instructions="Size it.", template="Company: {{ company }}", schema=SCHEMA,
)


class TestFlowTask(IntegrationTestCase):
	def run_with(self, *outputs):
		runs = [frappe._dict(name=f"r{i}", session="s1", output=text) for i, text in enumerate(outputs)]
		with (
			patch.object(flow_tasks, "run_as_user", return_value="flow@example.com"),
			patch.object(flow_bridge, "new_job_session", return_value="s1") as session,
			patch.object(flow_bridge, "run_and_wait", side_effect=runs) as run,
		):
			return TASK.run({"company": "Acme"}, reference_doctype="Lead", reference_name="L1"), session, run

	def test_agent_belongs_to_the_declaring_app(self):
		agent = TASK.agent()
		self.assertEqual((agent.app, agent.name), ("ai_crm", "ai_crm/sample"))
		self.assertIn('"size"', agent.instructions)

	def test_answer_has_attributes_and_the_record_is_passed(self):
		answer, session, run = self.run_with('{"size": "small"}')
		self.assertEqual(answer.size, "small")
		self.assertEqual(run.call_args.args[1], "Company: Acme")
		self.assertEqual(run.call_args.kwargs["reference_name"], "L1")
		self.assertEqual(session.call_args.args[1], "sample: L1")

	def test_a_bad_answer_is_repaired_once_in_the_same_session(self):
		answer, _session, run = self.run_with("no", '{"size": "big"}')
		self.assertEqual(answer.size, "big")
		self.assertEqual(run.call_args.kwargs["session"], "s1")
		with self.assertRaises(FunctionError):
			self.run_with("no", "still no")

	def test_the_service_user_must_be_set(self):
		for value in (None, "Administrator", "missing@example.com"):
			with patch.dict(frappe.local.conf, {flow_tasks.RUN_AS_KEY: value}), self.assertRaises(frappe.ValidationError):
				flow_tasks.run_as_user()
