from contextlib import ExitStack
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.hub import flow_bridge, knowledge, knowledge_tests, ledger, sitemap
from finbyzai.hub.tests.test_functions import make_function, model_replies

KB = "hubtest-kb"
SITEMAP_URL = "https://site.test/sitemap.xml"


def sitemap_xml(pages: dict[str, str | None]) -> str:
	rows = "".join(
		f"<url><loc>{url}</loc>" + (f"<lastmod>{lastmod}</lastmod>" if lastmod else "") + "</url>"
		for url, lastmod in pages.items()
	)
	return f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{rows}</urlset>'


class FakeSite:
	"""fetch(url) for sitemap sync: a sitemap, page bodies and redirects."""

	def __init__(self, pages, bodies=None, redirects=None):
		self.pages, self.bodies, self.redirects = pages, bodies or {}, redirects or {}
		self.fetched = []

	def __call__(self, url):
		self.fetched.append(url)
		if url == SITEMAP_URL:
			return url, sitemap_xml(self.pages)
		return self.redirects.get(url, url), self.bodies.get(url, f"body of {url}")


class TestKnowledge(IntegrationTestCase):
	def setUp(self):
		self.stack = ExitStack()
		# no embedding model or ingestion worker on the test site
		self.stack.enter_context(
			patch("frappe.flow.doctype.flow_knowledge_settings.flow_knowledge_settings.require_embedding_model")
		)
		self.ingest = self.stack.enter_context(patch("frappe.flow.knowledge.ingest.enqueue_ingestion"))
		self.stack.enter_context(patch("frappe.flow.knowledge.ingest.purge_source"))
		self.addCleanup(self.stack.close)
		flow_bridge.ensure_knowledge_base(KB)
		frappe.db.set_single_value(ledger.SETTINGS, "kill_switch", 0)
		frappe.db.delete("AI Budget")

	def make_sitemap(self, **extra):
		return frappe.get_doc(
			{"doctype": "Knowledge Sitemap", "knowledge_base": KB, "sitemap_url": SITEMAP_URL, **extra}
		).insert().name

	def sources(self):
		return dict(frappe.get_all("Flow Knowledge Source", filters={"knowledge_base": KB}, fields=["url", "name"], as_list=True))

	def test_sitemap_add_update_remove(self):
		name = self.make_sitemap(exclude_patterns="/tag/*")
		site = FakeSite(
			{"https://site.test/a": "2026-11-01", "https://site.test/b": None, "https://site.test/tag/x": None},
			redirects={"https://site.test/b": "https://site.test/b/"},
		)
		counts = sitemap.sync_sitemap(name, fetch=site)
		self.assertEqual(counts["added"], 2)
		# Flow reads the address after the redirect
		self.assertEqual(set(self.sources()), {"https://site.test/a", "https://site.test/b/"})
		self.assertEqual(frappe.db.get_value("Knowledge Sitemap", name, "status"), "Synced")

		# same lastmod and same body: nothing to do
		counts = sitemap.sync_sitemap(name, fetch=site)
		self.assertEqual((counts["unchanged"], counts["updated"]), (2, 0))

		# a newer lastmod re-syncs the source in place; a dropped page is removed
		site.pages = {"https://site.test/a": "2026-12-01"}
		source_a = self.sources()["https://site.test/a"]
		self.ingest.reset_mock()
		counts = sitemap.sync_sitemap(name, fetch=site)
		self.assertEqual((counts["updated"], counts["removed"]), (1, 1))
		self.assertEqual(self.sources(), {"https://site.test/a": source_a})
		self.ingest.assert_called_once()

		# a page that now redirects gets a new source on the new address
		site.pages = {"https://site.test/a": "2026-12-02"}
		site.redirects = {"https://site.test/a": "https://site.test/a-new"}
		sitemap.sync_sitemap(name, fetch=site)
		self.assertEqual(set(self.sources()), {"https://site.test/a-new"})

	def test_sitemap_without_lastmod_uses_content_hash(self):
		name = self.make_sitemap()
		site = FakeSite({"https://site.test/c": None})
		sitemap.sync_sitemap(name, fetch=site)
		self.assertEqual(sitemap.sync_sitemap(name, fetch=site)["unchanged"], 1)
		site.bodies["https://site.test/c"] = "changed body"
		self.assertEqual(sitemap.sync_sitemap(name, fetch=site)["updated"], 1)

	def test_include_and_exclude_patterns(self):
		pages = {"https://x.test/erpnext/a": None, "https://x.test/blog/b": None, "https://x.test/erpnext/old/c": None}
		kept = sitemap.filter_pages(pages, "/erpnext/*", "/erpnext/old/*")
		self.assertEqual(list(kept), ["https://x.test/erpnext/a"])

	def test_strict_grounding_input(self):
		agent = frappe.db.get_value("Flow Agent", {}, "name")
		if not agent:
			self.skipTest("no Flow Agent on this site")
		self.assertEqual(knowledge.grounded_input(agent, "Q?"), "Q?")
		frappe.get_doc({"doctype": "AI Agent Profile", "agent": agent, "grounding_mode": "Strict"}).insert()
		self.stack.enter_context(patch.object(flow_bridge, "agent_knowledge_bases", return_value=[KB]))
		with patch.object(flow_bridge, "knowledge_search", return_value=[]):
			text = knowledge.grounded_input(agent, "Who founded it?")
		self.assertIn(knowledge.STRICT_RULE, text)
		self.assertIn("(no sources found)", text)
		passage = {"text": "FinByz was founded in 2016.", "title": "About", "url": "https://finbyz.tech/about"}
		with patch.object(flow_bridge, "knowledge_search", return_value=[passage]):
			text = knowledge.grounded_input(agent, "When was it founded?")
		self.assertIn("[1] About (https://finbyz.tech/about)", text)

	def test_knowledge_test_run_scores(self):
		make_function("grounded_answer", "Text")
		make_function("knowledge_judge", "JSON")
		for question, refuse in (("When founded?", 0), ("Price of X?", 1)):
			frappe.get_doc(
				{"doctype": "Knowledge Test", "knowledge_base": KB, "question": question, "must_refuse": refuse}
			).insert()
		run = frappe.get_doc({"doctype": "Knowledge Test Run", "knowledge_base": KB, "status": "Running"}).insert()
		with (
			patch.object(flow_bridge, "knowledge_search", return_value=[]),
			model_replies(
				"Founded in 2016.",
				'{"passed": true, "reason": "fact present"}',
				"Founded in 2016.",
				'{"passed": false, "reason": "did not refuse"}',
			),
		):
			knowledge_tests.execute_run(run.name)
		run.reload()
		self.assertEqual((run.status, run.total, run.passed, run.pass_rate), ("Done", 2, 1, 50))
		self.assertEqual(run.results[1].reason, "did not refuse")
