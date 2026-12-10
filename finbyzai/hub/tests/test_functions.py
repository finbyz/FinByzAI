import json
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.hub import builtin_functions, functions, ledger, registry
from finbyzai.hub.prompts import publish_text
from finbyzai.hub.tests.test_flow_bridge import MODEL, make_model

SCHEMA = {"type": "object", "properties": {"skills": {"type": "array", "items": {"type": "string"}}}, "required": ["skills"]}


def reply(text, prompt_tokens=100, completion_tokens=20, cost=0.001):
	return SimpleNamespace(
		choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
		usage=SimpleNamespace(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens, prompt_tokens_details=None, cache_creation_input_tokens=0),
		_hidden_params={"response_cost": cost},
	)


def model_replies(*texts):
	"""Patch litellm.completion to answer with `texts` in turn; returns the mock."""
	return patch("litellm.completion", side_effect=[reply(text) for text in texts])


def make_function(name, kind, **extra):
	make_model()
	registry.sync_prompt("finbyzai", {"name": name, "system": "You help.", "user": "{{ text }}"})
	registry.sync_function("finbyzai", {"name": name, "kind": kind, "prompt": name, "models": [MODEL], **extra})
	frappe.db.set_value("AI Function", name, "model", MODEL)
	frappe.clear_document_cache("AI Function", name)
	return name


class TestFunctions(IntegrationTestCase):
	def setUp(self):
		frappe.db.set_single_value(ledger.SETTINGS, "kill_switch", 0)
		frappe.db.delete("AI Budget")

	def test_json_repair_retry_and_logging(self):
		name = make_function("hubtest_extract", "Extract", output_schema=SCHEMA)
		with model_replies("not json at all", '```json\n{"skills": ["Python", "SQL"]}\n```') as completion:
			result = functions.run_function(name, {"text": "Python and SQL developer"})
		self.assertEqual(result["output"], {"skills": ["Python", "SQL"]})
		self.assertEqual(completion.call_count, 2)
		calls = frappe.get_all("AI Call", filters={"prompt_version": ("like", "hubtest_extract-v%")}, fields=["cost", "source", "cost_source", "input_tokens"])
		self.assertEqual(len(calls), 2)
		self.assertTrue(all(c.source == "AI Function" and c.cost_source == "Provider" and c.cost == 0.001 for c in calls))
		# the key and model come from the Flow Model
		self.assertEqual(completion.call_args.kwargs["api_key"], "sk-hub-test")

	def test_invalid_json_after_repair_fails(self):
		name = make_function("hubtest_extract_bad", "Extract", output_schema=SCHEMA)
		with model_replies('{"skills": "not a list"}', '{"wrong": 1}'):
			with self.assertRaises(functions.FunctionError):
				functions.run_function(name, {"text": "x"})

	def test_classify_unknown_label_is_uncertain(self):
		name = make_function("hubtest_classify", "Classify", allowed_labels=["hot", "cold"], confidence_threshold=0.6)
		with model_replies('{"label": "warm", "confidence": 0.9}'):
			self.assertEqual(functions.run_function(name, {"text": "x"})["output"], "uncertain")
		with model_replies('{"label": "hot", "confidence": 0.3}'):
			self.assertEqual(functions.run_function(name, {"text": "x"})["output"], "uncertain")
		with model_replies('{"label": "hot", "confidence": 0.95}'):
			result = functions.run_function(name, {"text": "x"})
		self.assertEqual((result["output"], result["confidence"]), ("hot", 0.95))
		# labels may come from the inputs, as the workflow AI choice step sends them
		with model_replies('{"label": "path_b", "confidence": 0.8}'):
			result = functions.run_function(name, {"text": "x", "options": [{"name": "path_b", "description": "B"}]})
		self.assertEqual(result["output"], "path_b")

	def test_budget_stops_before_the_call(self):
		name = make_function("hubtest_text", "Text")
		frappe.db.set_single_value(ledger.SETTINGS, "kill_switch", 1)
		with model_replies("hello") as completion:
			with self.assertRaises(ledger.BudgetExceeded):
				functions.run_function(name, {"text": "x"})
		completion.assert_not_called()

	def test_prompt_versions_and_rollback(self):
		name = make_function("hubtest_versions", "Text")
		first = frappe.db.get_value("AI Prompt", name, "published_version")
		with model_replies("one"):
			call_one = functions.run_function(name, {"text": "x"})["ai_call"]
		second = publish_text(name, "You help a lot.", "{{ text }}")
		self.assertNotEqual(first, second)
		self.assertEqual(frappe.db.get_value("AI Prompt Version", first, "status"), "Retired")
		# a logged run keeps the version it ran with
		self.assertEqual(frappe.db.get_value("AI Call", call_one, "prompt_version"), first)
		# a published text is fixed
		version = frappe.get_doc("AI Prompt Version", second)
		version.system_text = "changed"
		with self.assertRaises(frappe.ValidationError):
			version.save()
		# rollback: publish the older version again
		from finbyzai.finbyzai_hub.doctype.ai_prompt_version.ai_prompt_version import publish_version

		publish_version(first)
		self.assertEqual(frappe.db.get_value("AI Prompt", name, "published_version"), first)
		self.assertEqual(frappe.db.get_value("AI Prompt Version", second, "status"), "Retired")

	def test_app_function_is_locked_except_model_and_switch(self):
		name = make_function("hubtest_locked", "Text")
		doc = frappe.get_doc("AI Function", name)
		doc.enabled = 0
		doc.save()
		doc.reload()
		doc.temperature = 0.9
		with self.assertRaises(frappe.ValidationError):
			doc.save()

	def test_agent_shim_returns_attributes(self):
		make_function("hubtest_faqs", "JSON")
		agent = frappe.get_doc("AI Agent", "FAQs Agent") if frappe.db.exists("AI Agent", "FAQs Agent") else None
		if not agent:
			self.skipTest("FAQs Agent is not on this site")
		agent.db_set("ai_function", "hubtest_faqs")
		from finbyzai.ai.agent.agent_service import AgentService

		with model_replies(json.dumps({"faqs": [{"question": "Q?", "answer": "A."}]})):
			result = AgentService("FAQs Agent").invoke(text="page")
		self.assertEqual(result.faqs[0].question, "Q?")

	def test_page_fetch_is_limited_to_allowed_hosts(self):
		with self.assertRaises(frappe.ValidationError):
			builtin_functions.page_text("http://127.0.0.1:8000/private")
		with self.assertRaises(frappe.ValidationError):
			builtin_functions.page_text("file:///etc/passwd")

	def test_builtin_definitions_sync(self):
		registry.sync()
		for name in ("classify", "job_skills_extractor", "faq_generator", "meeting_mom"):
			self.assertTrue(frappe.db.get_value("AI Prompt", name, "published_version"), name)
			self.assertEqual(frappe.db.get_value("AI Function", name, "is_system_generated"), 1)

	def test_a_function_with_no_model_configured_raises_a_clean_error(self):
		"""AI-L4: with no model/fallback_model, _with_models must raise FunctionError, not TypeError
		from `raise None`."""
		name = make_function("hubtest_no_model", "JSON")
		frappe.db.set_value("AI Function", name, {"model": None, "fallback_model": None})
		frappe.clear_document_cache("AI Function", name)
		with self.assertRaises(functions.FunctionError):
			functions.run_function(name, {"text": "anything"})
