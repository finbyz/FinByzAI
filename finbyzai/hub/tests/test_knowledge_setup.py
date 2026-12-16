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
			patch.object(frappe, "conf", frappe._dict()),
			patch.object(frappe.db, "get_value", return_value=None),
			patch.object(frappe, "get_all", return_value=["bare", "keyed"]),
			patch.object(knowledge_setup.flow_bridge, "get_model", side_effect=lambda n: {"api_key": "k" if n == "keyed" else None, "base_url": None}),
		):
			self.assertEqual(knowledge_setup.embedding_model(), "keyed")

	def test_several_ready_models_need_a_choice_in_site_config(self):
		keyed = {"api_key": "k", "base_url": None}
		with (
			patch.object(frappe.db, "get_single_value", return_value=None),
			patch.object(frappe, "conf", frappe._dict()),
			patch.object(frappe.db, "get_value", return_value=None),
			patch.object(frappe, "get_all", return_value=["a", "b"]),
			patch.object(knowledge_setup.flow_bridge, "get_model", return_value=keyed),
		):
			self.assertIsNone(knowledge_setup.embedding_model())
		with (
			patch.object(frappe.db, "get_single_value", return_value=None),
			patch.object(frappe, "conf", frappe._dict({knowledge_setup.EMBEDDING_MODEL_CONFIG: "b"})),
		):
			self.assertEqual(knowledge_setup.embedding_model(), "b")

	def test_the_gemini_embedding_model_wins_over_other_ready_models(self):
		with (
			patch.object(frappe.db, "get_single_value", return_value=None),
			patch.object(frappe, "conf", frappe._dict()),
			patch.object(frappe.db, "get_value", return_value=(1, 1)),
		):
			self.assertEqual(knowledge_setup.embedding_model(), knowledge_setup.PREFERRED_EMBEDDING_MODEL)
		with (
			patch.object(frappe.db, "get_single_value", return_value=None),
			patch.object(frappe, "conf", frappe._dict()),
			patch.object(frappe.db, "get_value", return_value=(1, 0)),  # enabled, but a chat model
			patch.object(frappe, "get_all", return_value=[]),
		):
			self.assertIsNone(knowledge_setup.embedding_model())

	def test_sitemap_needs_a_configured_url_and_is_not_added_twice(self):
		with patch.object(frappe, "conf", frappe._dict()):
			self.assertIn("finbyzai_website_sitemap_url", knowledge_setup._website_sitemap())
		conf = frappe._dict({knowledge_setup.SITEMAP_CONFIG: "https://example.test/sitemap.xml"})
		with patch.object(frappe, "conf", conf), patch.object(frappe.db, "exists", return_value=True):
			self.assertEqual(knowledge_setup._website_sitemap(), "kept")

	def test_the_30_questions_have_facts_and_pages_or_refuse(self):
		self.assertEqual(len(knowledge_setup.QUESTIONS), 30)
		for _group, question, facts, links, must_refuse in knowledge_setup.QUESTIONS:
			self.assertNotIn("NEEDS", facts + question)
			self.assertTrue(all(link.startswith("/") for link in links), question)
			if must_refuse:
				self.assertEqual((facts, links), ("", ()))
			else:
				self.assertTrue(facts, question)
		self.assertEqual(sum(q[4] for q in knowledge_setup.QUESTIONS), 3)

	def test_questions_load_once_with_their_pages(self):
		inserted = []
		with patch.object(frappe.db, "exists", return_value=False), patch.object(frappe, "get_doc", side_effect=lambda d: inserted.append(d) or MagicMock()):
			self.assertEqual(knowledge_setup._questions(), "done: 30 added, 0 updated")
		self.assertEqual({d["knowledge_base"] for d in inserted}, {knowledge_setup.WEBSITE_KB})
		# a fact on dozens of pages has no link; others list every page that states it
		self.assertIsNone(inserted[0]["expected_url"])
		dubai = next(d for d in inserted if "Dubai" in d["question"])
		self.assertEqual(dubai["expected_url"].splitlines()[:2], ["https://finbyz.tech/erpnext/services/erpnext-implementation-in-uae", "https://finbyz.tech/about-us"])
		self.assertIsNone(inserted[-1]["expected_url"])

	def test_questions_update_changed_facts_and_links(self):
		# no embedding model on the test site
		with patch("frappe.flow.doctype.flow_knowledge_settings.flow_knowledge_settings.require_embedding_model"):
			knowledge_setup.flow_bridge.ensure_knowledge_base(knowledge_setup.WEBSITE_KB)
		row = next(q for q in knowledge_setup.QUESTIONS if "Dubai" in q[1])
		name = frappe.get_doc(
			{"doctype": "Knowledge Test", "knowledge_base": knowledge_setup.WEBSITE_KB, "question": row[1], "expected_facts": "old", "expected_url": "https://finbyz.tech/x"}
		).insert(ignore_permissions=True).name
		with patch.object(knowledge_setup, "QUESTIONS", [row]):
			self.assertEqual(knowledge_setup._questions(), "done: 0 added, 1 updated")
			self.assertEqual(knowledge_setup._questions(), "done: 0 added, 0 updated")
		test = frappe.get_doc("Knowledge Test", name)
		self.assertEqual(test.expected_facts, row[2])
		self.assertIn("https://finbyz.tech/about-us", test.expected_url.splitlines())
