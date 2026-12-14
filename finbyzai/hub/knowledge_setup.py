"""Set up the Flow knowledge bases for the hub (TASK41808). Safe to run again.

Needs a Flow Model that is an enabled embedding model with a key, and nothing else from
a person. It never writes a key and never picks a vendor: it uses the embedding model the
site already has (for example one `move_llm_settings_to_flow` copied from an old LLM
record), or the one already set in Flow Knowledge Settings. With none, it says so and stops.

It does not fill the bases. Old bases move with `knowledge_migration.migrate`, which costs
embedding calls, and the website base fills from its sitemap on the daily sync.
"""

from __future__ import annotations

import frappe

from finbyzai.hub import flow_bridge

WEBSITE_KB = "FinByz website"
KNOWLEDGE_BASES = {
	WEBSITE_KB: "Pages of finbyz.tech. Filled from the sitemap.",
	"FinByz marketing and sales": "Marketing and sales material.",
	"FinByz products and AI": "Product and AI material.",
}
# Site config key holding the website's sitemap URL. Not written here: the URL is a site fact.
SITEMAP_CONFIG = "finbyzai_website_sitemap_url"

# Only questions whose expected facts are approved company facts. The rest of
# docs/hub/knowledge-questions.md joins after its `[[NEEDS: ...]]` gaps are filled from the live pages.
CONFIRMED_QUESTIONS = [
	("When was Finbyz Tech founded?", "2016", 0),
	("How many projects has Finbyz Tech delivered?", "200+ projects", 0),
	("In how many countries does Finbyz Tech have clients?", "15+ countries", 0),
	("How big is the Finbyz Tech team?", "50+ in-house team", 0),
	("What services does Finbyz Tech offer?", "ERP implementation\ncustom software\nAI automation\ndedicated developers", 0),
	("Where is Finbyz Tech based in India?", "Ahmedabad", 0),
	("Who won the last cricket world cup?", "", 1),
]


def setup() -> dict[str, str]:
	"""Returns a step name to "done", "kept" or "skipped: <why>"."""
	report: dict[str, str] = {}
	model = embedding_model()
	if not model:
		report["embedding model"] = "skipped: no enabled embedding Flow Model with a key. Add one in Desk (Flow Model), then run again."
		return report
	report["embedding model"] = _use_embedding_model(model)
	if report["embedding model"].startswith("skipped"):
		return report
	for title, description in KNOWLEDGE_BASES.items():
		existed = frappe.db.exists("Flow Knowledge Base", title)
		flow_bridge.ensure_knowledge_base(title, description)
		report[f"knowledge base {title}"] = "kept" if existed else "done"
	report["website sitemap"] = _website_sitemap()
	report["test questions"] = _questions()
	return report


def embedding_model() -> str | None:
	"""The model already set in Flow Knowledge Settings, else the first enabled embedding model with credentials."""
	if current := frappe.db.get_single_value("Flow Knowledge Settings", "embedding_model"):
		return current
	for name in frappe.get_all("Flow Model", filters={"enabled": 1, "embedding": 1}, pluck="name", order_by="name"):
		config = flow_bridge.get_model(name)
		if config["api_key"] or config["base_url"]:
			return name
	return None


def _use_embedding_model(model: str) -> str:
	if frappe.db.get_single_value("Flow Knowledge Settings", "embedding_model") == model:
		return "kept"
	settings = frappe.get_doc("Flow Knowledge Settings")
	settings.embedding_model = model
	try:
		# Flow asks the provider for the vector size when the model changes
		settings.save(ignore_permissions=True)
	except Exception as exc:
		frappe.log_error(title="Knowledge setup: embedding model not accepted")
		return f"skipped: Flow did not accept {model}: {str(exc)[:200]}"
	return "done"


def _website_sitemap() -> str:
	url = frappe.conf.get(SITEMAP_CONFIG)
	if not url:
		return f"skipped: set site config {SITEMAP_CONFIG} to the website sitemap URL"
	if frappe.db.exists("Knowledge Sitemap", {"knowledge_base": WEBSITE_KB, "sitemap_url": url}):
		return "kept"
	frappe.get_doc(
		{"doctype": "Knowledge Sitemap", "enabled": 1, "knowledge_base": WEBSITE_KB, "sitemap_url": url}
	).insert(ignore_permissions=True)
	return "done: it syncs on the daily job, or run finbyzai.hub.sitemap.sync_sitemap"


def _questions() -> str:
	added = 0
	for question, facts, must_refuse in CONFIRMED_QUESTIONS:
		if frappe.db.exists("Knowledge Test", {"knowledge_base": WEBSITE_KB, "question": question}):
			continue
		frappe.get_doc(
			{
				"doctype": "Knowledge Test",
				"knowledge_base": WEBSITE_KB,
				"question": question,
				"expected_facts": facts,
				"must_refuse": must_refuse,
			}
		).insert(ignore_permissions=True)
		added += 1
	return f"done: {added} added"
