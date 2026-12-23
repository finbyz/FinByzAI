"""Server side of Studio part 2 (TASK41817): automations, runs, usage, approvals, connect, engines."""

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.hub import api, ledger
from finbyzai.hub.api import studio_monitor as monitor
from finbyzai.hub.tests.test_agent_runtime import FUNCTION, RUN_AS

PLAIN_USER = "studio2-plain@example.com"


class Studio2TestCase(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("studio2_test")
		self.addCleanup(frappe.db.rollback, save_point="studio2_test")
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.db.set_single_value("Automation Settings", "enabled", 1)
		frappe.clear_document_cache("Automation Settings", "Automation Settings")
		self.addCleanup(frappe.clear_document_cache, "Automation Settings", "Automation Settings")
		if not frappe.db.exists("User", RUN_AS):
			frappe.get_doc(
				{"doctype": "User", "email": RUN_AS, "first_name": "Automation Service", "send_welcome_email": 0,
				 "roles": [{"role": "FinByzAI User"}, {"role": "Sales User"}]}
			).insert(ignore_permissions=True)

	def values(self, **extra):
		return {
			"title": "Studio test automation",
			"primary_doctype": "Lead",
			"run_as": RUN_AS,
			"ai_function": FUNCTION,
			"function_input": "description",
			"prompt_template": "Company: {{ doc.company_name }}",
			"when_json": [{"type": "trigger.document_insert", "config": {}}],
			"field_mapping": {"industry": "industry"},
			"then_json": [{"type": "comment", "text": "Done."}],
			**extra,
		}

	def lead(self):
		return frappe.get_doc({"doctype": "Lead", "first_name": "Studio Lead", "company_name": "Studio Co"}).insert(ignore_permissions=True)

	def plain_user(self):
		if not frappe.db.exists("User", PLAIN_USER):
			frappe.get_doc({"doctype": "User", "email": PLAIN_USER, "first_name": "Plain", "send_welcome_email": 0, "roles": [{"role": "Sales User"}]}).insert(ignore_permissions=True)
		return PLAIN_USER


class TestAutomations(Studio2TestCase):
	def test_save_is_off_then_listed_with_its_when_and_target(self):
		saved = api.save_automation(json.dumps(self.values()))
		self.assertEqual(saved["enabled"], 0)
		self.assertEqual(saved["when_json"][0]["type"], "trigger.document_insert")
		rows = {row["name"]: row for row in api.list_automations()}
		self.assertEqual(rows[saved["name"]]["when"], "A record is created")
		self.assertEqual(rows[saved["name"]]["target"], FUNCTION)

	def test_a_bad_definition_is_refused_with_the_form_check(self):
		with self.assertRaises(frappe.ValidationError):
			api.save_automation(json.dumps(self.values(prompt_template="  ")))
		with self.assertRaises(frappe.PermissionError):
			api.save_automation(json.dumps(self.values(run_as="Administrator")))

	def test_preview_prompt_renders_one_record(self):
		lead = self.lead()
		out = api.preview_prompt("Lead", lead.name, "Company: {{ doc.company_name }}")
		self.assertEqual(out["prompt"], "Company: Studio Co")

	def test_dry_run_shows_prompt_and_path_without_writing(self):
		lead = self.lead()
		before = frappe.db.count("Comment", {"reference_name": lead.name})
		out = api.test_automation(json.dumps(self.values()), lead.name)
		self.assertTrue(out["valid"], out)
		self.assertEqual(out["prompt"], "Company: Studio Co")
		self.assertTrue(out["path"])
		self.assertEqual(frappe.db.count("Comment", {"reference_name": lead.name}), before)
		self.assertIsNone(frappe.db.exists("Agent Automation", {"title": "Studio test automation"}))

	def test_enabling_works_after_the_test_and_a_changed_definition_switches_it_off(self):
		name = api.save_automation(json.dumps(self.values()))["name"]
		self.assertEqual(api.set_automation_enabled(name, 1)["status"], "Active")
		changed = api.save_automation(json.dumps(self.values(when_json=[{"type": "trigger.document_change", "config": {}}])), name)
		self.assertEqual(changed["enabled"], 0)

	def test_options_list_agents_functions_and_service_users(self):
		options = api.automation_options()
		self.assertTrue(any(user["name"] == RUN_AS for user in options["users"]))
		self.assertNotIn("Administrator", [user["name"] for user in options["users"]])
		managers = set(frappe.get_all("Has Role", filters={"parenttype": "User", "role": "System Manager"}, pluck="parent"))
		self.assertFalse(managers & {user["name"] for user in options["users"]})


class TestMonitor(Studio2TestCase):
	def test_timeline_merges_function_calls_and_filters_by_status(self):
		ledger.log_call(source="AI Function", model="m", status="Success", engine="finbyzai", cost=0.01)
		ledger.log_call(source="AI Function", model="m", status="Failed", engine="finbyzai", cost=0, error="boom")
		everything = api.monitor_runs(kind="function", engine="finbyzai")["rows"]
		self.assertTrue({"Success", "Failed"} <= {row["status"] for row in everything})
		failed = api.monitor_runs(kind="function", status="Failed")["rows"]
		self.assertTrue(failed and all(row["status"] == "Failed" for row in failed))
		detail = api.monitor_run("function", failed[0]["name"])
		self.assertEqual(detail["error"], "boom")
		self.assertEqual(detail["agent"], failed[0]["agent"])

	def test_function_run_names_its_agent(self):
		named = frappe._dict(agent="finbyz/meeting_mom", prompt_version="old-v1")
		self.assertEqual(monitor._function_agent(named), "finbyz/meeting_mom")
		self.assertEqual(monitor._function_agent(frappe._dict(prompt_version="page_placement_agent-v1")), "page_placement_agent")
		self.assertIsNone(monitor._function_agent(frappe._dict()))

	def test_unknown_kind_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			api.monitor_runs(kind="nope")

	def test_user_without_call_permission_sees_no_function_rows(self):
		ledger.log_call(source="AI Function", model="m", status="Success", engine="finbyzai", cost=0.01)
		frappe.set_user(self.plain_user())
		with self.assertRaises(frappe.PermissionError):
			api.monitor_runs()  # Studio needs the hub role first

	def test_workflow_run_detail_has_effects_and_links(self):
		run = frappe.db.get_value("Automation Run", {})
		if not run:
			self.skipTest("no Automation Run on this site")
		detail = api.monitor_run("workflow", run)
		self.assertIn("canvas", detail["links"])


class TestUsage(Studio2TestCase):
	def test_summary_groups_and_rejects_unknown_groupings(self):
		frappe.get_doc({"doctype": "AI Usage Daily", "date": frappe.utils.nowdate(), "engine": "studio2-engine", "agent": "a", "user": "u", "model": "m", "calls": 2, "total_tokens": 30, "cost": 0.5}).insert(ignore_permissions=True)
		out = api.usage_summary(7, "engine")
		self.assertIn("studio2-engine", [group["label"] for group in out["groups"]])
		self.assertTrue(out["per_day"])
		with self.assertRaises(frappe.ValidationError):
			api.usage_summary(7, "cost; drop table")

	def test_budget_progress_and_kill_switch_needs_confirmation(self):
		frappe.get_doc({"doctype": "AI Budget", "scope": "Engine", "target": "studio2-engine", "period": "Month", "enabled": 1, "limit_cost": 10, "warn_at_percent": 80, "action": "Warn"}).insert(ignore_permissions=True)
		budgets = api.usage_summary(30, "engine")["budgets"]
		mine = next(b for b in budgets if b["target"] == "studio2-engine")
		self.assertEqual(mine["used"], 0)
		with self.assertRaises(frappe.ValidationError):
			api.set_kill_switch(1)
		self.assertTrue(api.set_kill_switch(1, "test", 1)["kill_switch"])
		self.assertTrue(ledger.kill_switch_on())
		self.assertFalse(api.set_kill_switch(0)["kill_switch"])


class TestApprovals(Studio2TestCase):
	def test_inbox_lists_paused_flow_runs_and_rejects_a_bad_decision(self):
		inbox = api.approvals_inbox()
		self.assertIn("rows", inbox)
		with self.assertRaises(frappe.ValidationError):
			api.decide_approval("none", "maybe")


class TestConnect(Studio2TestCase):
	def test_engine_pages_come_with_a_module_under_the_engines_assets(self):
		for page in api.studio_pages():
			self.assertTrue(page["module"].startswith(f"/assets/{page['engine']}/"), page)
		frappe.set_user(self.plain_user())
		with self.assertRaises(frappe.PermissionError):
			api.studio_pages()

	def test_api_key_is_shown_once_listed_without_secret_and_revoked(self):
		made = api.create_api_key(json.dumps({"label": "studio2 key", "key_type": "Secret", "scope_run_function": 1}))
		self.assertTrue(made["key"].startswith(made["key_id"] + "."))
		listed = next(k for k in api.list_api_keys() if k["name"] == made["name"])
		self.assertNotIn("secret_hash", listed)
		self.assertNotIn(made["key"].split(".", 1)[1], json.dumps(api.list_api_keys()))
		self.assertEqual(api.revoke_api_key(made["name"])["enabled"], 0)
		self.assertEqual(frappe.db.get_value("AI API Key", made["name"], "enabled"), 0)

	def test_embed_snippet_only_for_public_keys(self):
		secret = api.create_api_key(json.dumps({"label": "studio2 secret", "key_type": "Secret"}))
		with self.assertRaises(frappe.ValidationError):
			api.embed_snippet(secret["name"], "any")

	def test_channels_explain_adapters_and_list_gateways(self):
		out = api.list_channels()
		self.assertIn("gateways", out)
		self.assertIsInstance(out["adapters"], list)

	def test_mcp_server_key_is_write_only(self):
		with patch("finbyzai.hub.mcp_client.check_url", return_value="https://mcp.example.com/mcp"):  # no DNS in tests
			made = api.save_mcp_server(json.dumps({"title": "studio2 mcp", "url": "https://mcp.example.com/mcp", "auth_type": "Bearer Token", "api_key": "super-secret-token-123"}))
		rows = api.list_mcp_servers()
		mine = next(r for r in rows if r["name"] == made["name"])
		self.assertTrue(mine["has_key"])
		self.assertNotIn("super-secret-token-123", json.dumps(rows))
		with self.assertRaises(frappe.DoesNotExistError):
			api.set_mcp_tool(made["name"], "nothing", requires_approval=1)

	def test_engine_overview_lists_engines_with_pages(self):
		rows = api.engine_overview()
		self.assertTrue(all("studio_pages" in row for row in rows))
