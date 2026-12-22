import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import nowdate

from finbyzai.hub import flow_bridge, ledger, usage
from finbyzai.hub.tests.test_flow_bridge import FakeDaemon, make_model

PRICED = "hubtest/priced-model"
AGENT = "hub-ledger-test-agent"


def make_agent():
	make_model()
	if not frappe.db.exists("Flow Agent", AGENT):
		frappe.get_doc(
			{"doctype": "Flow Agent", "title": AGENT, "model": "hub-test-model", "instructions": "Test."}
		).insert(ignore_permissions=True)
	return AGENT


def make_session_and_run(usage_rows):
	agent = make_agent()
	session = frappe.get_doc({"doctype": "Flow Session", "agent": agent}).insert(ignore_permissions=True)
	total = {}
	for row in usage_rows:
		for key in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "cost"):
			total[key] = total.get(key, 0) + row.get(key, 0)
	run = frappe.get_doc(
		{
			"doctype": "Flow Run",
			"session": session.name,
			"status": "Completed",
			"usage": json.dumps(total),
			"reference_doctype": "User",
			"reference_name": "Administrator",
		}
	).insert(ignore_permissions=True)
	return session, run, total


def set_kill_switch(on):
	frappe.db.set_single_value(ledger.SETTINGS, "kill_switch", int(on))


class TestLedger(IntegrationTestCase):
	def setUp(self):
		set_kill_switch(False)
		frappe.db.delete("AI Budget")

	def test_provider_cost_wins(self):
		call = ledger.log_call(source="Other", model="openai/gpt-4o-mini", input_tokens=10, output_tokens=5, cost=0.5)
		self.assertEqual((call.cost, call.cost_source, call.total_tokens), (0.5, "Provider", 15))

	def test_provider_cost_of_zero_for_real_tokens_is_no_price(self):
		tokens = {"input_tokens": 1000, "output_tokens": 1000, "cache_read_tokens": 0, "cache_write_tokens": 0}
		cost, source = ledger.price_call("openrouter/openai/gpt-4.1-mini", tokens, 0.0)
		self.assertEqual(source, "LiteLLM table")
		self.assertGreater(cost, 0)
		self.assertEqual(ledger.price_call("openrouter/zz/unknown-model", tokens, 0.0), (None, "Unknown"))
		self.assertEqual(ledger.price_call("x", dict.fromkeys(tokens, 0), 0.0), (0.0, "Provider"))

	def test_custom_price_then_litellm_then_unknown(self):
		frappe.get_doc(
			{
				"doctype": "AI Model Price",
				"model": PRICED,
				"valid_from": "2020-01-01",
				"input_per_million": 2,
				"output_per_million": 10,
				"cache_read_per_million": 0.5,
			}
		).insert(ignore_permissions=True)
		call = ledger.log_call(
			source="Other", model=PRICED, input_tokens=1_000_000, output_tokens=100_000, cache_read_tokens=1_000_000
		)
		# cache write has no price of its own and no tokens here
		self.assertEqual(call.cost_source, "Custom price")
		self.assertAlmostEqual(call.cost, 2 + 1 + 0.5)

		call = ledger.log_call(source="Other", model="openrouter/openai/gpt-4o-mini", input_tokens=1000)
		self.assertEqual(call.cost_source, "LiteLLM table")
		self.assertGreater(call.cost, 0)

		call = ledger.log_call(source="Other", model="hubtest/no-price", input_tokens=1000)
		self.assertEqual(call.cost_source, "Unknown")
		self.assertIsNone(call.cost)

	def test_stop_budget_blocks_next_call(self):
		user = "hub-budget-test@example.com"
		frappe.get_doc(
			{"doctype": "AI Budget", "scope": "User", "target": user, "limit_cost": 0.001, "action": "Stop"}
		).insert(ignore_permissions=True)
		ledger.check_budget(user=user)
		ledger.log_call(source="Other", model="x/y", input_tokens=1, cost=0.01, user=user)
		with self.assertRaises(ledger.BudgetExceeded):
			ledger.check_budget(user=user)
		# another user is not in that budget's scope
		ledger.check_budget(user="hub-other-test@example.com")

	def test_kill_switch_blocks_everything(self):
		set_kill_switch(True)
		with self.assertRaises(ledger.BudgetExceeded):
			ledger.check_budget()
		with self.assertRaises(ledger.BudgetExceeded):
			flow_bridge.start_agent_run(make_agent(), "hello")

	def test_ai_context_stamps_records_and_calls(self):
		self.assertIsNone(ledger.current_context())
		with ledger.ai_context(workflow_run="WR-1"):
			with ledger.ai_context(flow_run="FR-1"):
				self.assertEqual(ledger.source_label(ledger.current_context()), "Flow Run: FR-1")
				call = ledger.log_call(source="Other", model="x/y")
			self.assertEqual(ledger.source_label(ledger.current_context()), "Workflow Run: WR-1")
		self.assertEqual(call.flow_run, "FR-1")
		self.assertIsNone(ledger.current_context())

	def test_stamp_sets_ai_source_only_inside_a_context(self):
		# adding a real custom field alters a table, which commits; a stand-in doc is enough here
		doc = frappe._dict(doctype="ToDo", meta=frappe._dict(has_field=lambda name: name == "ai_source"))
		doc.set = doc.__setitem__
		ledger.stamp_ai_source(doc)
		self.assertNotIn("ai_source", doc)
		with ledger.ai_context(flow_run="FR-9"):
			ledger.stamp_ai_source(doc)
		self.assertEqual(doc.ai_source, "Flow Run: FR-9")


class TestFlowUsage(IntegrationTestCase):
	def setUp(self):
		set_kill_switch(False)
		frappe.db.delete("AI Budget")

	def test_rows_add_up_to_flow_run_usage_once(self):
		rows = [
			{"seq": 3, "type": "usage", "input_tokens": 1200, "output_tokens": 90, "cache_read_tokens": 800, "cache_write_tokens": 100, "cost": 0.0123},
			{"seq": 5, "type": "usage", "input_tokens": 300, "output_tokens": 40, "cost": 0.002, "subagent_id": "sub1"},
			{"seq": 6, "type": "usage", "input_tokens": 50, "output_tokens": 8, "cost": 0.0001, "purpose": "title"},
		]
		session, run, total = make_session_and_run(rows)
		daemon = FakeDaemon([{"seq": 1, "type": "user_message"}, *rows])
		self.assertEqual(usage.collect_session_usage(session.name, run.name, client=daemon), 3)
		# a second collection finds nothing new
		self.assertEqual(usage.collect_session_usage(session.name, run.name, client=daemon), 0)

		calls = frappe.get_all("AI Call", filters={"flow_session": session.name}, fields=["*"])
		self.assertEqual(len(calls), 3)
		# Flow counts cached text inside input_tokens, the ledger only once
		total["input_tokens"] -= total["cache_read_tokens"] + total["cache_write_tokens"]
		for key in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"):
			self.assertEqual(sum(call[key] for call in calls), total[key])
		self.assertAlmostEqual(sum(call.cost for call in calls), total["cost"])
		self.assertEqual({call.purpose for call in calls}, {"main", "sub-agent", "title"})
		self.assertTrue(all(call.agent == AGENT and call.flow_run == run.name for call in calls))
		self.assertEqual(calls[0].reference_doctype, "User")

	def test_unique_key_refuses_double_count(self):
		# the key comes from after_migrate (hub.setup); adding it here would commit
		ledger.log_call(source="Flow", model="x/y", flow_session="S-dup", flow_seq=4)
		with self.assertRaises(frappe.UniqueValidationError):
			ledger.log_call(source="Flow", model="x/y", flow_session="S-dup", flow_seq=4)

	def test_agent_budget_stop_switches_off_its_triggers(self):
		agent = make_agent()
		trigger = frappe.get_doc(
			{
				"doctype": "Flow Trigger",
				"title": "hub-ledger-test-trigger",
				"agent": agent,
				"enabled": 1,
				"event": "Scheduled",
				"cron_expression": "0 0 1 1 *",
				"prompt_template": "Hello",
			}
		).insert(ignore_permissions=True)
		frappe.get_doc(
			{"doctype": "AI Budget", "scope": "Agent", "target": agent, "limit_tokens": 100, "action": "Stop"}
		).insert(ignore_permissions=True)
		session, run, _total = make_session_and_run([])
		daemon = FakeDaemon([{"seq": 2, "type": "usage", "input_tokens": 500, "output_tokens": 10, "cost": 0.01}])
		usage.collect_session_usage(session.name, run.name, client=daemon)
		self.assertEqual(frappe.db.get_value("Flow Trigger", trigger.name, "enabled"), 0)
		with self.assertRaises(ledger.BudgetExceeded):
			flow_bridge.start_agent_run(agent, "hello")

	def test_daily_rollup(self):
		ledger.log_call(source="Other", model="rollup/model", input_tokens=10, cost=0.1, engine="hubtest")
		ledger.log_call(source="Other", model="rollup/model", input_tokens=5, cost=0.2, engine="hubtest")
		usage.rebuild_daily()
		row = frappe.get_all(
			"AI Usage Daily",
			filters={"date": nowdate(), "engine": "hubtest", "model": "rollup/model"},
			fields=["calls", "input_tokens", "cost"],
		)[0]
		self.assertEqual((row.calls, row.input_tokens), (2, 15))
		self.assertAlmostEqual(row.cost, 0.3)


class TestMissedUsage(IntegrationTestCase):
	def test_sweeper_collects_each_ended_session_once(self):
		agent = make_agent()
		session = frappe.get_doc({"doctype": "Flow Session", "agent": agent}).insert(ignore_permissions=True)
		frappe.get_doc(
			{"doctype": "Flow Run", "session": session.name, "status": "Completed", "input": "x"}
		).insert(ignore_permissions=True)
		# The sweeper commits after each session; keep this test's rows out of the site database.
		# Other ended sessions on the site count 0, so only this one is measured.
		usage._set_missed_usage_cursor(None, "")
		with (
			patch.object(frappe.db, "commit"),
			patch.object(
				usage, "collect_session_usage", side_effect=lambda name: 2 if name == session.name else 0
			) as collect,
		):
			self.assertEqual(usage.collect_missed_usage(limit=10000), 2)
		self.assertEqual([c.args for c in collect.call_args_list].count((session.name,)), 1)
