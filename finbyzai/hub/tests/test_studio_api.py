"""Server side of Studio (TASK41816): agents, models, knowledge, tools, skills, prompts, search."""

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.hub import api
from finbyzai.hub.tests.test_flow_bridge import MODEL, make_model

PLAIN_USER = "studio-plain@example.com"


class StudioTestCase(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("studio_test")
		self.addCleanup(frappe.db.rollback, save_point="studio_test")
		self.addCleanup(frappe.set_user, "Administrator")
		make_model()

	def existing_kb(self):
		name = frappe.db.get_value("Flow Knowledge Base", {})
		if not name:
			self.skipTest("this site has no Flow Knowledge Base and no embedding model to make one")
		return frappe._dict(name=name)

	def create_agent(self, **values):
		data = {"title": "studio-test-agent", "model": MODEL, "instructions": "Be brief.", "enabled": 1, **values}
		return api.save_agent(json.dumps(data))


class TestAgents(StudioTestCase):
	def test_create_with_grounding_budget_knowledge_and_see_it_in_desk(self):
		kb = self.existing_kb()
		agent = self.create_agent(
			knowledge_bases=[kb.name],
			grounding_mode="Strict",
			budget={"limit_cost": 5, "action": "Stop"},
		)
		desk = frappe.get_doc("Flow Agent", agent["name"])  # the same agent in Desk
		self.assertEqual(desk.title, "studio-test-agent")
		self.assertEqual([r.knowledge_base for r in desk.knowledge_bases], [kb.name])
		self.assertEqual(agent["profile"]["grounding_mode"], "Strict")
		self.assertEqual(agent["budget"]["limit_cost"], 5)
		self.assertEqual(frappe.db.get_value("AI Budget", {"scope": "Agent", "target": agent["name"]}, "action"), "Stop")

	def test_update_changes_one_record_set(self):
		agent = self.create_agent()
		updated = api.save_agent(json.dumps({"description": "New text", "grounding_mode": "Prefer", "budget": {"limit_cost": 2}}), name=agent["name"])
		self.assertEqual(updated["description"], "New text")
		self.assertEqual(updated["profile"]["grounding_mode"], "Prefer")
		api.save_agent(json.dumps({"budget": {}}), name=agent["name"])  # no limit removes the budget
		self.assertFalse(frappe.db.exists("AI Budget", {"scope": "Agent", "target": agent["name"]}))

	def test_an_agent_needs_a_title(self):
		with self.assertRaises(frappe.ValidationError):
			api.save_agent(json.dumps({"model": MODEL}))

	def test_a_code_declared_agent_changes_only_enabled_and_model(self):
		agent = self.create_agent()
		frappe.db.set_value("Flow Agent", agent["name"], "is_system_generated", 1)
		self.assertTrue(api.get_agent(agent["name"])["locked"])
		api.save_agent(json.dumps({"enabled": 0}), name=agent["name"])
		self.assertEqual(frappe.db.get_value("Flow Agent", agent["name"], "enabled"), 0)
		with self.assertRaises(frappe.PermissionError):
			api.save_agent(json.dumps({"instructions": "Changed."}), name=agent["name"])

	def test_the_list_has_search_filters_and_badges(self):
		self.create_agent(title="studio-test-agent")
		self.create_agent(title="studio-other-bot", enabled=0)
		names = {a.title: a for a in api.list_agents(search="studio-")}
		self.assertEqual(set(names), {"studio-test-agent", "studio-other-bot"})
		self.assertIn("Chat", names["studio-test-agent"].badges)
		self.assertEqual([a.title for a in api.list_agents(search="studio-", status="Disabled")], ["studio-other-bot"])
		self.assertEqual(api.list_agents(search="no-such-agent-xyz"), [])

	def test_open_chat_returns_the_flow_chat_address(self):
		agent = self.create_agent()
		with patch("finbyzai.hub.flow_bridge.new_chat_session", return_value="SESSION-1") as new:
			result = api.open_chat(agent["name"])
		self.assertEqual(result, {"session": "SESSION-1", "url": "/flow/s/SESSION-1"})
		new.assert_called_once_with(agent["name"])

	def test_a_user_without_the_hub_role_is_refused(self):
		if not frappe.db.exists("User", PLAIN_USER):
			frappe.get_doc({"doctype": "User", "email": PLAIN_USER, "first_name": "Plain", "send_welcome_email": 0, "roles": [{"role": "Website Manager"}]}).insert(ignore_permissions=True)
		frappe.set_user(PLAIN_USER)
		for call in (api.list_agents, api.studio_home, api.list_tools, api.list_models):
			with self.assertRaises(frappe.PermissionError):
				call()


class TestModels(StudioTestCase):
	def test_keys_are_write_only(self):
		provider = next((p for p in ("groq", "mistral", "cohere", "deepseek", "xai") if not frappe.db.exists("Flow Provider", p)), None)
		if not provider:
			self.skipTest("every candidate provider already exists on this site")
		saved = api.save_provider(json.dumps({"provider": provider, "enabled": 1, "api_key": "sk-test-secret-123"}))
		self.assertTrue(saved["has_key"])
		listing = api.list_models()
		self.assertNotIn("sk-test-secret-123", json.dumps(listing, default=str))
		provider = next(p for p in listing["providers"] if p.name == saved["name"])
		self.assertTrue(provider["has_key"])
		self.assertNotIn("api_key", provider)
		api.save_provider(json.dumps({"enabled": 0, "api_key": ""}), name=saved["name"])  # empty keeps the key
		self.assertTrue(next(p for p in api.list_models()["providers"] if p.name == saved["name"])["has_key"])

	def test_a_model_is_saved_and_listed(self):
		models = api.list_models()["models"]
		self.assertIn(MODEL, [m.name for m in models])

	def test_the_test_button_logs_the_call(self):
		class Usage:
			prompt_tokens, completion_tokens = 5, 1

		class Message:
			content = "OK"

		class Choice:
			message = Message()

		class Response:
			usage = Usage()
			choices = [Choice()]

		with patch("litellm.completion", return_value=Response()), patch("finbyzai.hub.flow_bridge.litellm_kwargs", return_value={"model": "openai/test"}):
			before = frappe.db.count("AI Call", {"model": "openai/test"})
			result = api.test_model(MODEL)
		self.assertTrue(result["ok"])
		self.assertEqual(frappe.db.count("AI Call", {"model": "openai/test"}), before + 1)
		with patch("litellm.completion", side_effect=RuntimeError("bad key")), patch("finbyzai.hub.flow_bridge.litellm_kwargs", return_value={"model": "openai/test"}):
			self.assertFalse(api.test_model(MODEL)["ok"])


class TestKnowledge(StudioTestCase):
	def test_list_and_add_a_text_source(self):
		kb = self.existing_kb()
		before = next(b for b in api.list_knowledge_bases() if b.name == kb.name).sources
		with patch("finbyzai.hub.flow_bridge.add_source", return_value="SRC-1") as add:
			self.assertEqual(api.add_knowledge_source(kb.name, "Text", "Opening hours", json.dumps({"content": "We open at 9.", "bogus": 1})), "SRC-1")
		self.assertEqual(add.call_args.args, (kb.name, "Text", "Opening hours"))
		self.assertEqual(add.call_args.kwargs, {"content": "We open at 9."})  # unknown fields are dropped
		with self.assertRaises(frappe.ValidationError):
			api.add_knowledge_source(kb.name, "Sitemap", "x")
		self.assertEqual(len(api.get_knowledge_base(kb.name)["sources"]), before)


	def test_a_base_lists_everything_that_reads_it(self):
		kb = self.existing_kb()
		agent = self.create_agent(knowledge_bases=[kb.name])
		app = [{"knowledge_base": kb.name, "title": "Test bot", "kind": "Website chatbot", "enabled": 1}]
		with patch("finbyzai.hub.api.studio._app_knowledge_users", return_value=app):
			listed = next(b for b in api.list_knowledge_bases() if b.name == kb.name).used_by
			detail = api.get_knowledge_base(kb.name)
		self.assertIn(("Agent", agent["name"]), [(u["kind"], u["name"]) for u in listed])
		self.assertIn(("Website chatbot", "Test bot"), [(u["kind"], u["name"]) for u in listed])
		self.assertEqual(detail["used_by"], listed)
		self.assertFalse(detail["can_delete"])

	def test_an_app_that_fails_does_not_break_the_list(self):
		with patch.object(frappe, "get_hooks", return_value=["finbyzai.no_such.function"]), patch.object(frappe, "log_error") as log:
			from finbyzai.hub.api import studio

			self.assertEqual(studio._app_knowledge_users(), [])
		log.assert_called_once()

	def test_only_an_empty_unused_base_can_be_removed(self):
		self.existing_kb()
		name = frappe.get_doc({"doctype": "Flow Knowledge Base", "title": "studio-test-empty"}).insert().name
		agent = self.create_agent(knowledge_bases=[name])
		with self.assertRaises(frappe.ValidationError):
			api.delete_knowledge_base(name)
		api.save_agent(json.dumps({"knowledge_bases": []}), name=agent["name"])
		with patch("finbyzai.hub.api.studio.frappe.db.exists", return_value="SRC-1"), self.assertRaises(frappe.ValidationError):
			api.delete_knowledge_base(name)
		self.assertTrue(api.get_knowledge_base(name)["can_delete"])
		self.assertEqual(api.delete_knowledge_base(name), {"deleted": name})
		self.assertFalse(frappe.db.exists("Flow Knowledge Base", name))


class TestFunctions(StudioTestCase):
	def test_functions_show_use_and_old_agents(self):
		result = api.list_functions()
		self.assertTrue(result["functions"])
		self.assertTrue(all("runs" in f and "old_names" in f for f in result["functions"]))
		self.assertTrue(all("used_by" in a for a in result["old_agents"] + result["functions"]))

	def test_home_counts_the_agents_the_page_lists(self):
		listed = api.list_functions()
		counts = api.studio_home()["agents"]
		self.assertEqual(counts["chat"], len(api.list_agents()))
		self.assertEqual(counts["task"], len(listed["functions"]))
		self.assertEqual(counts["old"], len(listed["old_agents"]))
		self.assertEqual(counts["total"], counts["chat"] + counts["task"] + counts["old"])

	def test_an_old_agent_shows_the_settings_page_that_chooses_it(self):
		from finbyzai.hub.api import studio

		name = next((a["name"] for a in api.list_functions()["old_agents"]), None)
		if not name:
			self.skipTest("no AI Agent on the old engine on this site")
		frappe.db.set_single_value("Automation Settings", "ai_authoring_agent", name)
		self.assertIn("Automation Settings", studio._agent_settings()[name])
		self.assertIn("Automation Settings", next(a for a in api.list_functions()["old_agents"] if a["name"] == name)["used_by"])


class TestTools(StudioTestCase):
	def test_a_system_manager_who_is_not_administrator_can_list_tools(self):
		"""MCP Server Tool is a child table: Frappe checks it through its parent for everyone but Administrator."""
		user = "studio-manager@example.com"
		if not frappe.db.exists("User", user):
			frappe.get_doc({"doctype": "User", "email": user, "first_name": "Studio Manager", "send_welcome_email": 0, "roles": [{"role": "System Manager"}]}).insert(ignore_permissions=True)
		frappe.set_user(user)
		self.assertIn("mcp", api.list_tools())

	def test_tools_are_grouped_and_show_their_agents(self):
		tools = api.list_tools()
		self.assertIn("groups", tools)
		self.assertIn("mcp", tools)
		self.assertTrue(all("agents" in t for g in tools["groups"] for t in g["tools"]))

	def test_a_code_declared_tool_keeps_its_approval_setting(self):
		tool = frappe.db.get_value("Flow Tool", {"is_system_generated": 1})
		if not tool:
			self.skipTest("no code-declared Flow Tool on this site")
		with self.assertRaises(frappe.PermissionError):
			api.set_tool_approval(tool, 1)

	def test_approval_can_be_set_on_a_desk_tool(self):
		tool = frappe.db.get_value("Flow Tool", {"is_system_generated": 0})
		if not tool:
			self.skipTest("no Desk-made Flow Tool on this site")
		self.assertEqual(api.set_tool_approval(tool, 1)["requires_confirmation"], 1)


class TestSkillsAndPrompts(StudioTestCase):
	def test_skill_create_and_edit(self):
		saved = api.save_skill(json.dumps({"title": "studio-test-skill", "description": "A test skill.", "instructions": "# Steps\n1. Do it.", "enabled": 1}))
		self.assertEqual(saved["instructions"], "# Steps\n1. Do it.")
		again = api.save_skill(json.dumps({"description": "Short"}), name=saved["name"])
		self.assertEqual(again["description"], "Short")
		self.assertIn(saved["name"], [s.name for s in api.list_skills()])
		frappe.db.set_value("Flow Skill", saved["name"], "is_system_generated", 1)
		with self.assertRaises(frappe.PermissionError):
			api.save_skill(json.dumps({"description": "No"}), name=saved["name"])

	def test_prompt_draft_publish_and_compare(self):
		prompt = frappe.get_doc({"doctype": "AI Prompt", "prompt_name": "studio-test-prompt"}).insert()
		first = api.save_prompt_draft(prompt.name, "You are brief.", "Say {{ topic }}.")
		self.assertEqual((first["version"], first["status"]), (1, "Draft"))
		second = api.save_prompt_draft(prompt.name, "You are very brief.", "Say {{ topic }}.")
		api.publish_prompt_version(first["name"])
		self.assertEqual(api.publish_prompt_version(second["name"])["status"], "Published")
		detail = api.get_prompt(prompt.name)
		self.assertEqual([v.status for v in detail["versions"]], ["Published", "Retired"])  # newest first
		self.assertEqual(detail["versions"][1].system_text, "You are brief.")  # both texts, for the compare view
		self.assertIn(prompt.name, [p.name for p in api.list_prompts()])


class TestHomeAndSearch(StudioTestCase):
	def test_home_numbers(self):
		home = api.studio_home()
		for key in ("spend_today", "spend_month", "runs", "top_agents", "engines"):
			self.assertIn(key, home)
		self.assertIsInstance(home["spend_month"], float)

	def test_search_finds_agents_and_ignores_short_queries(self):
		self.create_agent(title="studio-searchable-agent")
		hits = api.studio_search("searchable")
		self.assertTrue(any(h["type"] == "Flow Agent" and h["route"].startswith("/ai/agents/") for h in hits))
		self.assertEqual(api.studio_search("ab"), [])
