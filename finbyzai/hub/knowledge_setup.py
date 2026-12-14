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
EMBEDDING_MODEL_CONFIG = "finbyzai_embedding_model"
# the model all current knowledge bases use, so Flow and Pinecone answers can be compared like for like
PREFERRED_EMBEDDING_MODEL = "openrouter/google/gemini-embedding-001"

# The 30 website questions (docs/hub/knowledge-questions.md). Facts were read from the live
# finbyz.tech pages on 14 Dec 2026; `url` is the page that states them. (group, question, facts, url, must_refuse)
QUESTIONS = [
	("Company", "When was Finbyz Tech founded?", "2016", "/about-us", 0),
	("Company", "How many projects has Finbyz Tech delivered?", "200+ projects", "/about-us", 0),
	("Company", "In how many countries does Finbyz Tech have clients?", "15+ countries", "/about-us", 0),
	("Company", "How big is the Finbyz Tech team?", "50+ in-house team", "/about-us", 0),
	("Company", "Is Finbyz Tech an official ERPNext partner?", "certified ERPNext partner\nlisted by Frappe", "/erpnext/certified-partner", 0),
	("Company", "Does Finbyz Tech have an office in Dubai?", "Dubai World Trade Centre free zone\nFinbyz Tech FZE", "/erpnext/services/erpnext-implementation-in-uae", 0),
	("Services", "What services does Finbyz Tech offer?", "ERPNext implementation\ncustom software\nAI automation\ndedicated developers", "/about-us", 0),
	("Services", "Does Finbyz Tech implement ERPNext?", "phases, module by module\ndiscovery to go-live", "/erpnext/services/erpnext-implementation-service", 0),
	("Services", "Can I hire dedicated developers from Finbyz Tech?", "dedicated developers from its own in-house team\nmonthly plan of hours", "/staff-augmentation", 0),
	("Services", "Does Finbyz Tech build custom software?", "custom software development", "/services/software-development", 0),
	("Services", "Can Finbyz Tech automate business work with AI?", "AI automation\nbuilt inside ERPNext", "/ai-automation", 0),
	("Services", "Does Finbyz Tech support and upgrade existing ERPNext sites?", "bug fixes\nupgrades\nmonthly support pack", "/erpnext/services/support", 0),
	("Services", "Does Finbyz Tech do data analytics?", "CRM analytics\nreal-time dashboards\npredictive insights", "/ai-automation/services/data-analytics", 0),
	("Services", "Does Finbyz Tech build websites?", "websites, web shops and customer portals on ERPNext and Frappe", "/erpnext/services/website-development-on-erpnext", 0),
	("ERPNext", "Why choose ERPNext for a manufacturing company?", "production, inventory, sales, finance and HR in one platform", "/erpnext/manufacturing", 0),
	("ERPNext", "How long does an ERPNext implementation take?", "2 to 8 weeks for most small businesses\nFrappe's estimate, not a promise", "/erp/insights/common-myths-of-erp", 0),
	("ERPNext", "Can ERPNext handle GST e-invoicing in India?", "IRN and QR code\ne-way bills\nIndia Compliance app", "/erpnext/compliance/india-gst-e-invoicing", 0),
	("ERPNext", "Can Finbyz Tech migrate data from Tally or SAP to ERPNext?", "SAP\nOracle\nTally\nOdoo\nQuickBooks", "/erpnext/services/erp-migration", 0),
	("ERPNext", "Does Finbyz Tech train users on ERPNext?", "role-based training", "/erpnext/services/start-your-erp-journey", 0),
	("Products", "What is Productify?", "employee productivity\ntimesheets for teams\nconnected to ERPNext", "/solutions/productify", 0),
	("Products", "What does DocVision do?", "reads business documents\nturns them into ERP records", "/", 0),
	("Products", "What is FinByzAI?", "AI assistants and agents that work inside ERPNext", "/", 0),
	("Products", "Does Productify work with ERPNext?", "builds the Timesheet in ERPNext\ndata goes to the client's ERPNext server", "/solutions/productify/erpnext-time-tracking", 0),
	("Products", "Which systems does Productify run on?", "Windows and macOS desktop app\nbrowser extension for Chrome, Edge and Brave", "/solutions/productify/erpnext-time-tracking", 0),
	("Contact", "How can I contact Finbyz Tech?", "info@finbyz.com\n+91-9925701446\n+91-8200899005", "/contact", 0),
	("Contact", "Where is Finbyz Tech's office in India?", "504-Addor Ambition, Navrangpura, Ahmedabad", "/contact", 0),
	("Contact", "How do I apply for a job at Finbyz Tech?", "job openings page", "/careers/job-openings", 0),
	("Must refuse", "How much does an ERPNext implementation cost at Finbyz Tech?", "", "", 1),
	("Must refuse", "What is the weather in Ahmedabad today?", "", "", 1),
	("Must refuse", "Who won the last cricket world cup?", "", "", 1),
]


def setup() -> dict[str, str]:
	"""Returns a step name to "done", "kept" or "skipped: <why>"."""
	report: dict[str, str] = {}
	model = embedding_model()
	if not model:
		report["embedding model"] = f"skipped: no single embedding Flow Model with a key. Add one in Desk (Flow Model) or set site config {EMBEDDING_MODEL_CONFIG}, then run again."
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
	"""The model already set in Flow Knowledge Settings, else the one named in site config
	(`finbyzai_embedding_model`), else openrouter/google/gemini-embedding-001 when it is an enabled
	embedding Flow Model, else the only enabled embedding model with credentials."""
	if current := frappe.db.get_single_value("Flow Knowledge Settings", "embedding_model"):
		return current
	if chosen := frappe.conf.get(EMBEDDING_MODEL_CONFIG):
		return chosen
	if frappe.db.get_value("Flow Model", PREFERRED_EMBEDDING_MODEL, ["enabled", "embedding"]) == (1, 1):
		return PREFERRED_EMBEDDING_MODEL
	ready = []
	for name in frappe.get_all("Flow Model", filters={"enabled": 1, "embedding": 1}, pluck="name", order_by="name"):
		config = flow_bridge.get_model(name)
		if config["api_key"] or config["base_url"]:
			ready.append(name)
	# with several, the choice is a person's: it cannot be changed later without embedding every source again
	return ready[0] if len(ready) == 1 else None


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
	for _group, question, facts, url, must_refuse in QUESTIONS:
		if frappe.db.exists("Knowledge Test", {"knowledge_base": WEBSITE_KB, "question": question}):
			continue
		frappe.get_doc(
			{
				"doctype": "Knowledge Test",
				"knowledge_base": WEBSITE_KB,
				"question": question,
				"expected_facts": facts,
				"expected_url": f"https://finbyz.tech{url}" if url else None,
				"must_refuse": must_refuse,
			}
		).insert(ignore_permissions=True)
		added += 1
	return f"done: {added} added"
