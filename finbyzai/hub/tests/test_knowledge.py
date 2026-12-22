from contextlib import ExitStack
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.hub import flow_bridge, flow_tasks, knowledge, knowledge_tests, ledger, sitemap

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
		# the sitemap sync queues one embedding job per batch
		self.batches = self.stack.enter_context(patch.object(sitemap.frappe, "enqueue"))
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
		# one batch job for both pages, none of Flow's per-page jobs
		self.assertEqual(self.batch_names(), [{self.sources()[url] for url in ("https://site.test/a", "https://site.test/b/")}])
		self.ingest.assert_not_called()
		# Flow reads the address after the redirect
		self.assertEqual(set(self.sources()), {"https://site.test/a", "https://site.test/b/"})
		self.assertEqual(frappe.db.get_value("Knowledge Sitemap", name, "status"), "Synced")

		# same lastmod and same body: nothing to do
		counts = sitemap.sync_sitemap(name, fetch=site)
		self.assertEqual((counts["unchanged"], counts["updated"]), (2, 0))

		# a newer lastmod with new text re-syncs the source in place; a dropped page is removed
		site.pages = {"https://site.test/a": "2026-12-01"}
		site.bodies["https://site.test/a"] = "new text of a"
		source_a = self.sources()["https://site.test/a"]
		self.batches.reset_mock()
		counts = sitemap.sync_sitemap(name, fetch=site)
		self.assertEqual((counts["updated"], counts["removed"]), (1, 1))
		self.assertEqual(self.sources(), {"https://site.test/a": source_a})
		self.assertEqual(self.batch_names(), [{source_a}])
		self.assertEqual(frappe.db.get_value("Flow Knowledge Source", source_a, "status"), "Pending")
		self.ingest.assert_not_called()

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

	def test_sitemap_pages_become_text_sources_without_site_chrome(self):
		name = self.make_sitemap()
		page = (
			"<html><head><title>Contact Us</title><meta name='description' content='Reach FinByz'></head><body>"
			"<nav>About Services Careers</nav><div><p>Email</p><a>info@example.com</a></div>"
			"<footer>Talk to us footer@example.com</footer><script>var x = 1</script></body></html>"
		)
		site = FakeSite({"https://site.test/contact": None}, bodies={"https://site.test/contact": page})
		sitemap.sync_sitemap(name, fetch=site)
		source = frappe.get_doc("Flow Knowledge Source", self.sources()["https://site.test/contact"])
		self.assertEqual(source.source_type, "Text")
		self.assertTrue(source.content.startswith("Contact Us\nhttps://site.test/contact\nReach FinByz\n\n"))
		self.assertIn("info@example.com", source.content)
		for chrome in ("footer@example.com", "Careers", "var x"):
			self.assertNotIn(chrome, source.content)

	def test_page_content_keeps_main_its_header_and_sections_outside_it(self):
		page = (
			"<html><body><header>Site menu</header><main><header><h1>Productify</h1></header>"
			"<nav>Breadcrumb</nav><p>Timesheets for teams</p></main><section>FAQ: runs on Windows</section>"
			"<footer>Since 2016</footer></body></html>"
		)
		text = sitemap.page_content(page, "https://site.test/p")
		self.assertIn("Productify", text)
		self.assertIn("Timesheets for teams", text)
		self.assertIn("FAQ: runs on Windows", text)
		for chrome in ("Site menu", "Breadcrumb", "Since 2016"):
			self.assertNotIn(chrome, text)

	def test_sitemap_skips_unchanged_text_and_replaces_url_sources(self):
		name = self.make_sitemap()
		site = FakeSite({"https://site.test/d": "2026-11-01"})
		sitemap.sync_sitemap(name, fetch=site)
		source = self.sources()["https://site.test/d"]
		# a new lastmod with the same text embeds nothing
		site.pages = {"https://site.test/d": "2026-11-02"}
		self.batches.reset_mock()
		self.assertEqual(sitemap.sync_sitemap(name, fetch=site)["unchanged"], 1)
		self.batches.assert_not_called()
		self.assertEqual(frappe.db.get_value("Knowledge Sitemap Page", {"sitemap": name}, "lastmod"), "2026-11-02")
		# a source from before pages became Text sources is replaced, even with the same lastmod
		frappe.db.set_value("Flow Knowledge Source", source, "source_type", "URL")
		self.assertEqual(sitemap.sync_sitemap(name, fetch=site)["updated"], 1)
		new_source = self.sources()["https://site.test/d"]
		self.assertNotEqual(new_source, source)
		self.assertEqual(frappe.db.get_value("Flow Knowledge Source", new_source, "source_type"), "Text")

	def test_sitemap_page_failure_keeps_the_others(self):
		name = self.make_sitemap()

		class BrokenSite(FakeSite):
			def __call__(self, url):
				if url.endswith("/bad"):
					raise ValueError("timed out")
				return super().__call__(url)

		site = BrokenSite({"https://site.test/ok": None, "https://site.test/bad": None})
		counts = sitemap.sync_sitemap(name, fetch=site)
		self.assertEqual((counts["added"], counts["failed"]), (1, 1))
		self.assertIn("https://site.test/ok", self.sources())
		self.assertNotIn("https://site.test/bad", self.sources())
		doc = frappe.get_doc("Knowledge Sitemap", name)
		self.assertEqual(doc.status, "Synced")
		self.assertIn("https://site.test/bad: timed out", doc.last_result)

	def test_ingest_sources_runs_each_skips_missing_and_goes_on_after_a_failure(self):
		kb = flow_bridge.ensure_knowledge_base("hubtest-kb-ingest")
		first, second = (flow_bridge.add_source(kb, "Text", title, ingest=False, content=title) for title in ("e", "f"))
		with patch("frappe.flow.knowledge.ingest.ingest_source", side_effect=[RuntimeError("provider down"), None]) as ingest:
			flow_bridge.ingest_sources([first, "no-such-source", second])
		self.assertEqual([c.args[0] for c in ingest.call_args_list], [first, second])

	def batch_names(self) -> list[set]:
		return [
			set(c.kwargs["names"])
			for c in self.batches.call_args_list
			if c.args and c.args[0] == "finbyzai.hub.flow_bridge.ingest_sources"
		]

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
		self.assertIn("Source: https://finbyz.tech/about (About)\nFinByz was founded in 2016.", text)
		self.assertNotIn("[1]", text)  # numbered sources get cited as numbers, not links
		page = {"text": "Call us.", "title": "https://finbyz.tech/contact", "url": "https://finbyz.tech/contact"}
		self.assertEqual(knowledge.format_passages([page]), "Source: https://finbyz.tech/contact\nCall us.")

	def test_knowledge_test_run_scores(self):
		for question, refuse in (("When founded?", 0), ("Price of X?", 1)):
			frappe.get_doc(
				{"doctype": "Knowledge Test", "knowledge_base": KB, "question": question, "must_refuse": refuse}
			).insert()
		run = frappe.get_doc({"doctype": "Knowledge Test Run", "knowledge_base": KB, "status": "Running"}).insert()
		replies = (
			"Founded in 2016.",
			'{"passed": true, "reason": "fact present"}',
			"Founded in 2016.",
			'{"passed": false, "reason": "did not refuse"}',
		)
		with (
			patch.object(flow_bridge, "knowledge_search", return_value=[]),
			patch.object(flow_tasks, "run_as_user", return_value="flow@example.com"),
			patch.object(flow_bridge, "new_job_session", return_value="s1"),
			patch.object(
				flow_bridge, "run_and_wait", side_effect=[frappe._dict(session="s1", output=text) for text in replies]
			),
		):
			knowledge_tests.execute_run(run.name)
		run.reload()
		self.assertEqual((run.status, run.total, run.passed, run.pass_rate), ("Done", 2, 1, 50))
		self.assertEqual(run.results[1].reason, "did not refuse")
