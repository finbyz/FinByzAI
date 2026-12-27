"""Agent Automations end to end (TASK41811): enable, fire once, write back, comment with
cost, run from a button, chain, and save a Flow Run as a draft workflow. The model is
faked; everything else is the real workflow engine on the test site."""

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.finbyzai_hub.doctype.agent_automation import agent_automation
from finbyzai.hub import agent_runtime
from finbyzai.workflow_builder import engine, flow_steps, hub_adapters
from finbyzai.workflow_builder.schema import validate_graph

# These tests run against the live site: keep the errors they raise on purpose out of the real Error Log.
_no_error_log = patch("frappe.log_error")


def setUpModule():
	_no_error_log.start()


def tearDownModule():
	_no_error_log.stop()


RUN_AS = "hub-automation-svc@example.com"
FUNCTION = "job_skills_extractor"  # any enabled AI Function: the call is faked


class AutomationTestCase(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("agent_runtime_test")
		self.addCleanup(frappe.db.rollback, save_point="agent_runtime_test")
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.db.set_single_value("Automation Settings", "enabled", 1)
		frappe.clear_document_cache("Automation Settings", "Automation Settings")
		self.addCleanup(frappe.clear_document_cache, "Automation Settings", "Automation Settings")
		if not frappe.db.exists("User", RUN_AS):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": RUN_AS,
					"first_name": "Automation Service",
					"send_welcome_email": 0,
					"roles": [{"role": "FinByzAI User"}, {"role": "Sales User"}],
				}
			).insert(ignore_permissions=True)
		self.fake = patch.object(
			hub_adapters, "run_function", return_value={"output": {"industry": "Energy"}, "confidence": 1, "ai_call": None}
		)
		self.fake.start()
		self.addCleanup(self.fake.stop)

	def automation(self, **values):
		doc = {
			"doctype": "Agent Automation",
			"title": values.pop("title", "Hub test automation"),
			"primary_doctype": "Lead",
			"run_as": RUN_AS,
			"ai_function": FUNCTION,
			"prompt_template": "{{ doc.company_name }}",
			"function_input": "description",
			"field_mapping": json.dumps({"industry": "industry"}),
			"then_json": json.dumps([{"type": "comment", "text": "Industry written back."}]),
			"show_buttons": 1,
			"enabled": 1,
			**values,
		}
		return frappe.get_doc(doc).insert()

	def lead(self, name="Hub Test Lead"):
		return frappe.get_doc({"doctype": "Lead", "first_name": name, "company_name": "Hub Test Co"}).insert(ignore_permissions=True)

	def drive(self, run_name: str, limit: int = 30) -> str:
		"""Run the engine's ready tokens, as workers would, until the run ends."""
		for _step in range(limit):
			status = frappe.db.get_value("Automation Run", run_name, "status")
			if status in ("COMPLETED", "FAILED", "CANCELLED"):
				return status
			tokens = frappe.get_all("Automation Run Token", filters={"run": run_name, "status": "READY"}, pluck="name")
			if not tokens:
				return status
			for token in tokens:
				engine.execute_token(token)
		return frappe.db.get_value("Automation Run", run_name, "status")

	def run_for(self, automation, lead):
		result = agent_runtime.run_for_records(automation.name, [lead.name])
		self.assertEqual(result["enrolled"], 1, result)
		return frappe.get_all("Automation Run", filters={"workflow": automation.workflow, "record_name": lead.name}, pluck="name")[0]


class TestAgentAutomationFlow(AutomationTestCase):
	def test_enable_publishes_runs_writes_back_and_comments_with_cost(self):
		automation = self.automation()
		self.assertEqual(automation.status, "Active")
		self.assertEqual(frappe.db.get_value("Automation Workflow", automation.workflow, "status"), "ACTIVE")
		lead = self.lead()
		run = self.run_for(automation, lead)
		status = self.drive(run)
		events = frappe.get_all("Automation Run Event", filters={"run": run}, fields=["event_type", "node_id"], order_by="creation asc")
		self.assertEqual(status, "COMPLETED", events)
		self.assertEqual(frappe.db.get_value("Lead", lead.name, "industry"), "Energy", events)
		comments = frappe.get_all("Comment", filters={"reference_doctype": "Lead", "reference_name": lead.name}, pluck="content")
		self.assertTrue([text for text in comments if "Hub test automation" in text and "Cost" in text and run in text], comments)
		self.assertTrue([text for text in comments if "Industry written back." in text])

	def test_a_second_run_for_the_same_record_while_open_is_not_started(self):
		automation = self.automation(title="Hub test once")
		lead = self.lead("Hub Once")
		first = agent_runtime.run_for_records(automation.name, [lead.name])
		second = agent_runtime.run_for_records(automation.name, [lead.name])
		self.assertEqual((first["enrolled"], second["enrolled"]), (1, 0))
		self.assertEqual(second["skipped_count"], 1)

	def test_switching_off_pauses_the_workflow(self):
		automation = self.automation(title="Hub test pause")
		automation.enabled = 0
		automation.save()
		self.assertEqual(frappe.db.get_value("Agent Automation", automation.name, "status"), "Paused")
		self.assertEqual(frappe.db.get_value("Automation Workflow", automation.workflow, "status"), "PAUSED")
		with self.assertRaises(frappe.PermissionError):
			agent_runtime.run_for_records(automation.name, ["x"])

	def test_administrator_cannot_be_the_run_as_user(self):
		with self.assertRaises(frappe.PermissionError):
			self.automation(title="Hub test admin", run_as="Administrator")

	def test_a_failed_function_ends_on_a_failure_note(self):
		self.fake.stop()
		self.addCleanup(self.fake.start)
		automation = self.automation(title="Hub test failure")
		lead = self.lead("Hub Fail")
		run = self.run_for(automation, lead)
		with patch.object(hub_adapters, "run_function", side_effect=Exception("model down")):
			status = self.drive(run)
		self.assertIn(status, ("COMPLETED", "FAILED"))
		comments = frappe.get_all("Comment", filters={"reference_doctype": "Lead", "reference_name": lead.name}, pluck="content")
		self.assertTrue([text for text in comments if "could not finish" in text or "Agent automation" in text], comments)


class TestButtons(AutomationTestCase):
	def test_button_list_shows_only_runnable_automations(self):
		automation = self.automation(title="Hub test button")
		self.assertIn(automation.name, [row["name"] for row in agent_runtime.button_automations("Lead")])
		frappe.db.set_value("Agent Automation", automation.name, "show_buttons", 0)
		self.assertNotIn(automation.name, [row["name"] for row in agent_runtime.button_automations("Lead")])

	def test_many_records_go_to_the_background_with_progress(self):
		automation = self.automation(title="Hub test bulk")
		leads = [self.lead(f"Hub Bulk {index}").name for index in range(7)]
		with patch.object(frappe, "enqueue") as enqueue:
			result = agent_runtime.run_for_records(automation.name, leads)
		self.assertTrue(result["queued"])
		enqueue.assert_called_once()
		self.assertEqual(agent_runtime.bulk_status(result["key"])["finished"], False)
		with patch.object(frappe.db, "commit"), patch.object(frappe, "publish_progress"):
			agent_runtime.run_in_background(automation.name, leads, result["key"], frappe.session.user)
		state = agent_runtime.bulk_status(result["key"])
		self.assertEqual((state["finished"], state["total"], state["done"], state["enrolled"]), (True, 7, 7, 7), state)
		self.assertNotIn("user", state)  # the owner is never handed back to the caller

	def test_bulk_status_is_scoped_to_the_user_who_started_it(self):
		automation = self.automation(title="Hub test bulk ownership")
		leads = [self.lead(f"Hub Bulk Owner {index}").name for index in range(7)]
		other = "hub-bulk-other@example.com"
		if not frappe.db.exists("User", other):
			frappe.get_doc(
				{"doctype": "User", "email": other, "first_name": "Other", "send_welcome_email": 0, "roles": [{"role": "FinByzAI User"}]}
			).insert(ignore_permissions=True)
		with patch.object(frappe, "enqueue"):
			result = agent_runtime.run_for_records(automation.name, leads)
		frappe.set_user(other)
		with self.assertRaises(frappe.PermissionError):
			agent_runtime.bulk_status(result["key"])
		frappe.set_user("Administrator")  # a System Manager may still read any user's progress
		agent_runtime.bulk_status(result["key"])  # must not raise

	def test_idempotency_keys_are_scoped_per_user(self):
		automation = self.automation(title="Hub test bulk idempotency scope")
		leads = [self.lead(f"Hub Bulk Idem {index}").name for index in range(7)]
		other = "hub-bulk-idem-other@example.com"
		if not frappe.db.exists("User", other):
			frappe.get_doc(
				{"doctype": "User", "email": other, "first_name": "Idem Other", "send_welcome_email": 0, "roles": [{"role": "FinByzAI User"}]}
			).insert(ignore_permissions=True)
		with patch.object(frappe, "enqueue"):
			mine = agent_runtime.run_for_records(automation.name, leads, idempotency_key="shared-key")
			frappe.set_user(other)
			theirs = agent_runtime.run_for_records(automation.name, leads, idempotency_key="shared-key")
		self.assertNotEqual(mine["key"], theirs["key"])

	def test_occurrence_keys_do_not_collide_after_truncation(self):
		long_a = "A" * 150
		long_b = "B" * 150
		self.assertNotEqual(
			agent_runtime._occurrence_key("some-key", long_a), agent_runtime._occurrence_key("some-key", long_b)
		)

	def test_an_automation_disabled_after_queueing_is_not_run_in_the_background(self):
		automation = self.automation(title="Hub test disabled toctou")
		leads = [self.lead(f"Hub Disabled {index}").name for index in range(7)]
		with patch.object(frappe, "enqueue"):
			result = agent_runtime.run_for_records(automation.name, leads)
		frappe.db.set_value("Agent Automation", automation.name, "enabled", 0)
		with patch.object(frappe.db, "commit"), patch.object(frappe, "publish_progress"):
			agent_runtime.run_in_background(automation.name, leads, result["key"], frappe.session.user)
		self.assertEqual(
			frappe.get_all("Automation Run", filters={"workflow": automation.workflow}, pluck="name"), []
		)
		state = agent_runtime.bulk_status(result["key"])
		self.assertTrue(state["finished"])
		self.assertEqual(state["enrolled"], 0)

	def test_an_enroll_failure_does_not_leak_the_raw_exception(self):
		automation = self.automation(title="Hub test safe error")
		lead = self.lead("Hub Safe Error")
		with patch.object(engine, "enroll", side_effect=RuntimeError("super secret internal detail")):
			result = agent_runtime.run_for_records(automation.name, [lead.name])
		self.assertEqual(result["skipped_count"], 1)
		self.assertNotIn("super secret internal detail", result["skipped"][0]["reason"])

	def test_a_user_who_may_not_use_the_agent_cannot_run_it(self):
		automation = self.automation(title="Hub test perm")
		with patch.object(frappe, "has_permission", return_value=False):
			self.assertEqual(agent_runtime.button_automations("Lead"), [])
			with self.assertRaises(frappe.PermissionError):
				agent_runtime.run_for_records(automation.name, ["x"])


class TestChaining(AutomationTestCase):
	def chain(self, **second):
		first = self.automation(title="Hub chain one")
		follower = self.automation(
			title="Hub chain two",
			chain_after=first.name,
			prompt_template="{{ outputs['chain-input'].previous.industry }}",
			field_mapping="{}",
			then_json=json.dumps([{"type": "comment", "text": "Chained."}]),
			**second,
		)
		return first, follower

	def test_the_second_automation_runs_after_the_first_and_gets_its_output(self):
		first, follower = self.chain()
		lead = self.lead("Hub Chain")
		run = self.run_for(first, lead)
		self.assertEqual(self.drive(run), "COMPLETED")
		second = frappe.get_all(
			"Automation Run", filters={"workflow": follower.workflow, "record_name": lead.name}, fields=["name", "source"]
		)
		self.assertEqual(len(second), 1)
		self.assertEqual(second[0].source, f"CHAIN:{run}")
		self.assertEqual(self.drive(second[0].name), "COMPLETED")
		call = hub_adapters.run_function.call_args_list[-1]
		self.assertEqual(call.args[1], {"description": "Energy"})
		self.assertEqual(agent_runtime._chain(second[0].name), [second[0].name, run])

	def test_the_chain_stops_at_its_cost_limit(self):
		first, follower = self.chain(chain_max_cost=0.5)
		lead = self.lead("Hub Chain Cost")
		run = self.run_for(first, lead)
		with patch.object(agent_runtime, "run_cost", return_value=(1.0, 3)):
			self.drive(run)
		self.assertFalse(frappe.db.exists("Automation Run", {"workflow": follower.workflow, "record_name": lead.name}))
		notes = frappe.get_all("Comment", filters={"reference_doctype": "Lead", "reference_name": lead.name}, pluck="content")
		self.assertTrue([text for text in notes if "did not start" in text], notes)

	def test_loops_and_other_record_types_are_refused(self):
		first, follower = self.chain()
		first.chain_after = follower.name
		with self.assertRaisesRegex(frappe.ValidationError, "loops"):
			first.save()
		other = frappe.get_doc(
			{
				"doctype": "Agent Automation",
				"title": "Hub other type",
				"primary_doctype": "Contact",
				"run_as": RUN_AS,
				"ai_function": FUNCTION,
				"prompt_template": "x",
				"chain_after": first.name,
			}
		)
		with self.assertRaisesRegex(frappe.ValidationError, "same record type"):
			other.insert()


class TestGraphAndSaveRun(AutomationTestCase):
	def doc(self, chain_after=None, **values):
		return frappe._dict(
			name="AA-1",
			title="t",
			primary_doctype="Lead",
			run_as=RUN_AS,
			agent="finbyzai/company_research",
			prompt_template="Research {{ doc.website }}",
			when_json=[{"type": "trigger.document_insert", "config": {}}],
			field_mapping={"industry": "industry"},
			then_json=[
				{"type": "comment", "text": "Done"},
				{"type": "notify", "users": ["a@example.com"], "subject": "s", "message": "m"},
				{"type": "todo", "allocated_to": "a@example.com", "description": "Check"},
			],
			chain_after=chain_after,
			**values,
		)

	def test_an_agent_graph_is_publishable(self):
		graph = agent_automation._graph(self.doc())
		result = validate_graph(graph, primary_doctype="Lead", publish=True)
		self.assertTrue(result["valid"], result["issues"])
		handles = {edge["source_handle"] for edge in graph["edges"] if edge["source"] == "agent-action"}
		self.assertEqual(handles, {"success", "failed", "denied", "timed_out"})

	def test_a_chained_graph_starts_with_the_input_step(self):
		graph = agent_automation._graph(self.doc(chain_after="AA-0"))
		self.assertEqual(graph["nodes"][1]["type"], agent_automation.INPUT_NODE_TYPE)
		self.assertTrue(validate_graph(graph, primary_doctype="Lead", publish=True)["valid"])

	def test_bad_then_steps_are_refused(self):
		for steps in ([{"type": "email"}], [{"type": "comment"}], "not json", [{"type": "comment", "text": "x"}] * 11):
			with self.assertRaises(frappe.ValidationError, msg=steps):
				agent_automation._then(steps)

	def test_a_flow_run_becomes_a_draft_workflow(self):
		calls = [
			{"id": "1", "name": "mcp_hub_srv_get_weather", "arguments": {"city": "Pune"}},
			{"id": "2", "name": "finbyzai_unknown_tool", "arguments": {"a": 1}},
		]
		tool = frappe._dict(parent="hub-srv", tool_name="get_weather")
		real = frappe.db.get_value

		def get_value(doctype, filters=None, *args, **kwargs):
			if doctype == "MCP Server Tool":
				return tool if filters.get("flow_tool") == "mcp_hub_srv_get_weather" else None
			return real(doctype, filters, *args, **kwargs)

		with patch.object(frappe.db, "get_value", side_effect=get_value):
			graph, unmapped = agent_runtime._graph_from_calls(calls, "Lead", RUN_AS)
		self.assertEqual([node["type"] for node in graph["nodes"]], ["trigger.manual", "action.mcp_tool", "action.add_comment"])
		self.assertEqual(graph["nodes"][1]["config"]["arguments"], {"city": "Pune"})
		self.assertEqual(unmapped, ["finbyzai_unknown_tool"])
		self.assertEqual([(e["source"], e["source_handle"]) for e in graph["edges"]], [("trigger-1", "default"), ("step-1", "success")])


class TestGuardsOnButtons(AutomationTestCase):
	def test_a_button_run_skips_the_concurrency_cap_but_not_the_hourly_limit(self):
		automation = self.automation(title="Hub test caps", max_concurrent_runs=1, max_runs_per_hour=3)
		leads = [self.lead(f"Hub Cap {index}").name for index in range(4)]
		result = agent_runtime.run_for_records(automation.name, leads[:4])
		self.assertEqual(result["enrolled"], 3)
		self.assertEqual(result["skipped_count"], 1)
		self.assertIn("hourly run limit", result["skipped"][0]["reason"])

	def test_an_event_enrolment_still_obeys_the_concurrency_cap(self):
		automation = self.automation(title="Hub test event cap", max_concurrent_runs=1)
		first, second = self.lead("Hub Event 1"), self.lead("Hub Event 2")
		self.assertTrue(engine.enroll(automation.workflow, "Lead", first.name, source="MANUAL", occurrence_key="e1"))
		self.assertIsNone(engine.enroll(automation.workflow, "Lead", second.name, source="MANUAL", occurrence_key="e2"))


class TestEventTrigger(AutomationTestCase):
	def dispatch(self):
		"""Claim the outbox events and process them here, as the queue would."""
		from finbyzai.workflow_builder import events

		with patch.object(frappe, "enqueue") as enqueue:
			events.dispatch_pending_outbox()
		for call in enqueue.call_args_list:
			if call.args and call.args[0].endswith("process_claimed_outbox_event"):
				events.process_claimed_outbox_event(call.kwargs["event_name"], call.kwargs["lease_owner"])

	def test_a_new_lead_fires_the_automation_once_and_logs_cost(self):
		automation = self.automation(
			title="Hub test on insert",
			when_json=json.dumps([{"type": "trigger.document_insert", "config": {}}]),
			show_buttons=0,
		)
		lead = self.lead("Hub Event Lead")
		self.dispatch()
		runs = frappe.get_all("Automation Run", filters={"workflow": automation.workflow, "record_name": lead.name}, pluck="name")
		self.assertEqual(len(runs), 1)
		self.dispatch()  # a second dispatch must not fire it again
		self.assertEqual(frappe.db.count("Automation Run", {"workflow": automation.workflow, "record_name": lead.name}), 1)
		self.assertEqual(self.drive(runs[0]), "COMPLETED")
		self.assertEqual(frappe.db.get_value("Lead", lead.name, "industry"), "Energy")
		# saving the lead again does not fire an insert trigger again
		lead.reload()
		lead.company_name = "Hub Event Co 2"
		lead.save(ignore_permissions=True)
		self.dispatch()
		self.assertEqual(frappe.db.count("Automation Run", {"workflow": automation.workflow, "record_name": lead.name}), 1)
