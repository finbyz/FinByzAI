from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.hub import knowledge_setup


class TestKnowledgeSetup(IntegrationTestCase):
	def test_without_an_embedding_model_it_stops_and_says_why(self):
		with patch.object(knowledge_setup, "embedding_model", return_value=None), patch.object(knowledge_setup.flow_bridge, "ensure_knowledge_base") as ensure:
			report = knowledge_setup.setup()
		self.assertEqual(list(report), ["embedding model"])
		self.assertTrue(report["embedding model"].startswith("skipped"))
		ensure.assert_not_called()

	def test_with_a_model_it_makes_the_three_bases_once(self):
		def exists(doctype, *args, **kwargs):
			return knowledge_setup.WEBSITE_KB if args and args[0] == knowledge_setup.WEBSITE_KB else None

		with (
			patch.object(knowledge_setup, "embedding_model", return_value="m"),
			patch.object(knowledge_setup, "_use_embedding_model", return_value="kept"),
			patch.object(knowledge_setup, "_website_sitemap", return_value="skipped: x"),
			patch.object(knowledge_setup, "_questions", return_value="done: 0 added"),
			patch.object(knowledge_setup.flow_bridge, "ensure_knowledge_base") as ensure,
			patch.object(frappe.db, "exists", side_effect=exists),
		):
			report = knowledge_setup.setup()
		self.assertEqual(ensure.call_count, 3)
		self.assertEqual(report["knowledge base FinByz website"], "kept")
		self.assertEqual(report["knowledge base FinByz products and AI"], "done")

	def test_a_model_without_credentials_is_not_picked(self):
		with (
			patch.object(frappe.db, "get_single_value", return_value=None),
			patch.object(frappe, "get_all", return_value=["bare", "keyed"]),
			patch.object(knowledge_setup.flow_bridge, "get_model", side_effect=lambda n: {"api_key": "k" if n == "keyed" else None, "base_url": None}),
		):
			self.assertEqual(knowledge_setup.embedding_model(), "keyed")

	def test_sitemap_needs_a_configured_url_and_is_not_added_twice(self):
		with patch.object(frappe, "conf", frappe._dict()):
			self.assertIn("finbyzai_website_sitemap_url", knowledge_setup._website_sitemap())
		conf = frappe._dict({knowledge_setup.SITEMAP_CONFIG: "https://example.test/sitemap.xml"})
		with patch.object(frappe, "conf", conf), patch.object(frappe.db, "exists", return_value=True):
			self.assertEqual(knowledge_setup._website_sitemap(), "kept")

	def test_only_questions_with_approved_facts_are_loaded(self):
		self.assertEqual(len(knowledge_setup.CONFIRMED_QUESTIONS), 7)
		for _question, facts, must_refuse in knowledge_setup.CONFIRMED_QUESTIONS:
			self.assertNotIn("NEEDS", facts)
			self.assertTrue(facts or must_refuse)
		inserted = []
		with patch.object(frappe.db, "exists", return_value=False), patch.object(frappe, "get_doc", side_effect=lambda d: inserted.append(d) or MagicMock()):
			self.assertEqual(knowledge_setup._questions(), "done: 7 added")
		self.assertEqual({d["knowledge_base"] for d in inserted}, {knowledge_setup.WEBSITE_KB})
