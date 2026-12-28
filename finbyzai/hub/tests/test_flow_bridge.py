import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.ai.doctype.llm.llm import model_credentials
from finbyzai.hub import flow_bridge, probe
from finbyzai.hub.model_migration import _is_canonical, move_llm_settings_to_flow

GATEWAY = "Hub Test Gateway"
GATEWAY_MODEL = "openai/hub-test-gateway-model"
MODEL = "hub-test-model"


class FakeDaemon:
	"""Answers `entries` like the flow server does."""

	def __init__(self, entries):
		self._entries = entries
		self.calls = []

	def entries(self, sid, *, since=0, path="active"):
		self.calls.append((sid, since, path))
		return {"entries": [row for row in self._entries if row["seq"] > since]}


def make_model(name=MODEL, **fields):
	if frappe.db.exists("Flow Model", name):
		frappe.delete_doc("Flow Model", name, force=True, ignore_permissions=True)
	return frappe.get_doc(
		{
			"doctype": "Flow Model",
			"title": name,
			"model_id": "openai/gpt-4o-mini",
			"api_key": "sk-hub-test",
			"base_url": "https://gateway.example.test/v1",
			"extra_params": '{"temperature": 0}',
			"enabled": 1,
			**fields,
		}
	).insert(ignore_permissions=True)


def make_gateway():
	if not frappe.db.exists("LLM Provider", GATEWAY):
		frappe.get_doc(
			{"doctype": "LLM Provider", "provider": GATEWAY, "api_key": "sk-gateway", "api_base": "https://gw.example.test/v1"}
		).insert(ignore_permissions=True)
	if not frappe.db.exists("LLM", GATEWAY_MODEL):
		doc = frappe.new_doc("LLM")
		doc.update({"provider": GATEWAY, "title": "Hub test gateway model", "enabled": 1})
		doc.insert(ignore_permissions=True, set_name=GATEWAY_MODEL)


class TestFlowBridge(IntegrationTestCase):
	def test_flow_version_ok(self):
		self.assertTrue(flow_bridge.flow_version_ok())
		self.assertEqual(flow_bridge._version_tuple("16.62.2"), (16, 62))
		self.assertLess(flow_bridge._version_tuple("16.5.0-dev"), flow_bridge.MIN_FRAPPE_VERSION)

	def test_flow_names_come_through_the_bridge(self):
		from frappe.flow import Agent

		self.assertIs(flow_bridge.Agent, Agent)
		with self.assertRaises(AttributeError):
			flow_bridge.NotAFlowName  # noqa: B018

	def test_read_usage_returns_usage_rows_only(self):
		daemon = FakeDaemon(
			[
				{"seq": 1, "type": "user_message", "content": "hi"},
				{"seq": 2, "type": "usage", "input_tokens": 100, "output_tokens": 20, "cache_read_tokens": 50, "cost": 0.01},
				{"seq": 3, "type": "assistant_message", "content": []},
				{"seq": 4, "type": "usage", "input_tokens": 7, "output_tokens": 3, "purpose": "title", "subagent_id": "s1"},
			]
		)
		rows = flow_bridge.read_usage("no-such-session", client=daemon)
		self.assertEqual([row["seq"] for row in rows], [2, 4])
		self.assertEqual(sum(row["input_tokens"] for row in rows), 107)
		self.assertEqual(rows[0]["cache_write_tokens"], 0)
		self.assertEqual(rows[1]["purpose"], "title")
		self.assertEqual(rows[1]["subagent_id"], "s1")
		self.assertEqual(daemon.calls, [("no-such-session", 0, "all")])
		self.assertEqual([row["seq"] for row in flow_bridge.read_usage("no-such-session", 2, client=daemon)], [4])

	def test_read_usage_checks_permission_unless_the_collector_asks(self):
		daemon = FakeDaemon([{"seq": 1, "type": "usage", "input_tokens": 5, "output_tokens": 1}])
		frappe.set_user("Guest")
		try:
			# refused either way: no read right, or (for a missing session) not found
			with self.assertRaises((frappe.PermissionError, frappe.DoesNotExistError)):
				flow_bridge.read_usage("no-such-session", client=daemon)
			# a guest chat's run ends as Guest, and its spend is still logged
			rows = flow_bridge.read_usage("no-such-session", client=daemon, check_permission=False)
			self.assertEqual([row["seq"] for row in rows], [1])
		finally:
			frappe.set_user("Administrator")

	def test_get_model_and_litellm_kwargs(self):
		make_model()
		config = flow_bridge.get_model(MODEL)
		self.assertEqual(config["model_id"], "openai/gpt-4o-mini")
		self.assertEqual(config["api_key"], "sk-hub-test")
		self.assertEqual(
			flow_bridge.litellm_kwargs(MODEL),
			{
				"model": "openai/gpt-4o-mini",
				"api_key": "sk-hub-test",
				"api_base": "https://gateway.example.test/v1",
				"temperature": 0,
			},
		)

	def test_routes_for_litellm_without_flow_route(self):
		gateway = "https://gw.example.test/"
		self.assertEqual(
			flow_bridge._grove_route("grove/anthropic/claude-x", gateway),
			("anthropic/anthropic/claude-x", "https://gw.example.test/anthropic"),
		)
		self.assertEqual(
			flow_bridge._grove_route("grove/openai/gpt-x", gateway),
			("openai/openai/gpt-x", "https://gw.example.test/openai/v1"),
		)
		self.assertEqual(flow_bridge._custom_route("openai/gpt-x", None, None), ("openai/gpt-x", None))
		self.assertEqual(
			flow_bridge._custom_route("acme/llama-x", "chat_completions", gateway), ("openai/llama-x", gateway)
		)
		self.assertEqual(
			flow_bridge._custom_route("acme/claude-x", "anthropic_messages", gateway), ("anthropic/claude-x", gateway)
		)

	def test_litellm_kwargs_refuses_disabled_model(self):
		make_model(enabled=0)
		with self.assertRaises(frappe.ValidationError):
			flow_bridge.litellm_kwargs(MODEL)

	def test_start_agent_run_needs_an_existing_agent(self):
		with self.assertRaises(frappe.DoesNotExistError):
			flow_bridge.start_agent_run("finbyzai/no-such-agent", "hello")

	def test_start_agent_run_refuses_disabled_run_as(self):
		make_model()
		agent = frappe.get_doc(
			{"doctype": "Flow Agent", "title": "hub-test-agent", "model": MODEL, "instructions": "Test."}
		).insert(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError):
			flow_bridge.start_agent_run(agent.name, "hello", run_as="no-such-user@example.com")


class TestModelMove(IntegrationTestCase):
	def test_canonical_provider_names(self):
		self.assertTrue(_is_canonical("Google", "gemini"))
		self.assertTrue(_is_canonical("OpenAI", "openai"))
		self.assertTrue(_is_canonical("litellm_proxy", "litellm_proxy"))
		self.assertFalse(_is_canonical("Finbyz Gateway", "openai"))
		self.assertFalse(_is_canonical(None, "openai"))

	def test_gateway_model_keeps_its_key_on_the_flow_model(self):
		make_gateway()
		if frappe.db.exists("Flow Model", GATEWAY_MODEL):
			frappe.delete_doc("Flow Model", GATEWAY_MODEL, force=True, ignore_permissions=True)
		move_llm_settings_to_flow()
		model = frappe.get_doc("Flow Model", GATEWAY_MODEL)
		self.assertFalse(model.provider)
		self.assertEqual(model.get_password("api_key"), "sk-gateway")
		self.assertEqual(model.base_url, "https://gw.example.test/v1")
		# running it again changes nothing
		move_llm_settings_to_flow()
		self.assertEqual(frappe.db.count("Flow Model", {"title": GATEWAY_MODEL}), 1)

	def test_llm_reads_keys_from_flow_model(self):
		make_gateway()
		make_model(GATEWAY_MODEL, model_id=GATEWAY_MODEL, api_key="sk-from-flow", base_url="https://flow.example.test")
		self.assertEqual(
			model_credentials(GATEWAY_MODEL, GATEWAY), ("sk-from-flow", "https://flow.example.test")
		)
		frappe.db.set_value("Flow Model", GATEWAY_MODEL, "enabled", 0)
		self.assertEqual(model_credentials(GATEWAY_MODEL, GATEWAY), ("sk-gateway", "https://gw.example.test/v1"))


class TestRuntimeTools(IntegrationTestCase):
	def test_runtime_tool_imports_and_runs(self):
		from frappe.flow.lib.tool import Tool, ToolContext

		name = flow_bridge.register_runtime_tool(probe.RUNTIME_TOOL, "Count the words in a text.")
		row = frappe.get_doc("Flow Tool", name)
		self.assertEqual(row.type, "Imported")
		tool = frappe.get_attr(row.import_path)
		self.assertIsInstance(tool, Tool)
		self.assertEqual(tool.parameters["required"], ["text"])
		ctx = ToolContext(session_id="s", agent="a", user="Administrator")
		self.assertEqual(tool(text="one two three", ctx=ctx), {"words": 3})
		# Flow builds the same runtime tool from the row
		self.assertEqual(row.to_tool().name, "finbyzai__hub_probe_word_count")

	def test_unknown_runtime_tool_is_an_attribute_error(self):
		from finbyzai.hub import runtime_tools

		with self.assertRaises(AttributeError):
			runtime_tools.no_such_tool  # noqa: B018
