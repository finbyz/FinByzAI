"""Turn a one-shot AI Agent (prompt, optional output schema) into a hub AI Function.

The agent's system messages become the prompt's system text and its human messages the
user template; LangChain `{name}` placeholders become Jinja `{{ name }}`. The function
keeps the agent's output schema, temperature, max tokens and model (the Flow Model named
after the agent's LLM). With `link`, the agent's "Runs as AI Function" is set, so
`AgentService(agent).invoke(...)` callers move over unchanged.

Agents with tools, a knowledge base, memory or image generation are refused: they become
Flow agents or Image functions by hand.
"""

from __future__ import annotations

import json
import re

import frappe
from frappe import _

from finbyzai.hub import flow_bridge
from finbyzai.hub.prompts import publish_text

# read left to right, as Python's str.format does: escaped braces or a placeholder
# The old URL tools. An agent that has only these, and runs a few steps at most, used them to
# read one page, so a function reads it first (hub page-text handlers, finbyz.tech hosts only).
URL_TOOLS = ("Extract main content from url", "Extract content from url")
MAX_STEPS_FOR_PAGE_READ = 3
# A tool the prompt only mentions. The Email Builder Copilot asks for an image as `src: "generate: ..."`
# and finbyzreach makes it afterwards (email_template_builder/ai.py), so the function loses nothing.
UNUSED_TOOLS = {"Email Builder Copilot": ("Generate Email Image",)}
# Agents with a function the hub or an app ships: link them, never convert.
BUILTIN_FUNCTIONS = {
	"Job Skills Extractor": "job_skills_extractor",
	"FAQs Agent": "faq_generator",
	"Related Links Finder Agent": "related_links",  # finbyzweb
}
# Old agents that became Flow agents in their owner app. Finbyz Bot is not listed: the website
# bot moves with chatforge onto the public API and widget (docs/hub/chatforge-migration.md).
FLOW_AGENTS = {
	"Chat Agent": "ai_crm/chat_agent",
	"Person Research": "ai_crm/person_research",
}
# "FAQ Generator" would take the name of the hub's faq_generator function.
FUNCTION_NAMES = {"FAQ Generator": "faq_generator_with_knowledge"}
CONVERTED_TIMEOUT = 180  # seconds; the old engine had no short limit
# Old FinByzAI Knowledge Base to the Flow knowledge base that took it in. finbyz_tech_ai was an
# older crawl of finbyz.tech. finbyz_marketing was the home page and a private brand persona PDF:
# that file must not go into the website base, which the public chatbot reads. An agent with a knowledge base converts only when that Flow base exists.
KNOWLEDGE_BASE_MAP = {
	"finbyz_tech_knowledge_base": "FinByz website",
	"company_website_kb": "FinByz website",
	"web_finbyz_tech_knowledge_base": "FinByz website",
	"finbyz_marketing_retriver": "FinByz website",
	"marketing_knowledge_base": "FinByz website",
	"finbyz_tech_ai_knowledge_base": "FinByz website",
}
TOKEN = re.compile(r"\{\{|\}\}|\{([A-Za-z_][A-Za-z0-9_]*)\}")


def convert_many(plan: dict[str, str], *, link: bool = False) -> dict[str, str]:
	"""`plan` maps agent name to owner app. Returns agent name to function name or error."""
	report = {}
	for agent, engine in plan.items():
		frappe.db.savepoint("finbyzai_convert")
		try:
			report[agent] = convert_agent(agent, engine=engine, link=link)
		except Exception as exc:
			frappe.db.rollback(save_point="finbyzai_convert")
			report[agent] = f"skipped: {exc}"
	return report


def convert_agent(agent: str, *, engine: str, link: bool = False, name: str | None = None) -> str:
	doc = frappe.get_doc("AI Agent", agent)
	_check_one_shot(doc)
	name = name or FUNCTION_NAMES.get(agent) or frappe.scrub(agent)
	system = "\n\n".join(m.content or "" for m in doc.messages if m.type == "system")
	user = "\n\n".join(m.content or "" for m in doc.messages if m.type == "human" and not _is_image_input(m))
	has_image = any(_is_image_input(m) for m in doc.messages)
	if has_image and not user.strip():
		user = "Read the image and return the result."
	if _schema(doc.output_schema):
		# the AI Function enforces the schema, so the old format text has nothing left to say
		system, user = (text.replace("{format_instructions}", "") for text in (system, user))
	if not user.strip():
		user = "{query}"
	# the old engine also sent `query` as a last message when the prompt did not name it
	add_query = "{query}" not in system + user
	reads_page = _reads_page_only(doc)
	prepare_inputs = None
	if reads_page:
		# a prompt that has {content} gets it filled from the page URL when empty; any other
		# prompt gets the page text appended
		if "{content}" in system + user:
			prepare_inputs = "finbyzai.hub.builtin_functions.add_page_content"
		else:
			user += "\n\nPage text:\n{page_text}"
			prepare_inputs = "finbyzai.hub.builtin_functions.add_page_text"
	system, user = to_jinja(system), to_jinja(user)
	if add_query:
		user += "{% if query %}\n\n{{ query }}{% endif %}"

	if not frappe.db.exists("AI Prompt", name):
		frappe.get_doc(
			{
				"doctype": "AI Prompt",
				"prompt_name": name,
				"engine": engine,
				"category": "Converted Agent",
				"description": _("Converted from AI Agent {0}").format(agent),
			}
		).insert(ignore_permissions=True)
	publish_text(name, system, user)

	schema = _schema(doc.output_schema)
	values = {
		"kind": "JSON" if schema else "Text",
		"prompt": name,
		"engine": engine,
		"model": _model(doc.llm),
		"output_schema": json.dumps(schema, indent=1) if schema else None,
		"temperature": doc.temperature,
		"max_tokens": doc.max_tokens or None,
		"description": _("Converted from AI Agent {0}").format(agent),
		"prepare_inputs": prepare_inputs,
	}
	if frappe.db.exists("AI Function", name):
		function = frappe.get_doc("AI Function", name)
		function.update(values)
		function.save(ignore_permissions=True)
	else:
		frappe.get_doc({"doctype": "AI Function", "function_name": name, "enabled": 1, **values}).insert(
			ignore_permissions=True
		)
	if doc.knowledge_base:
		_ground_on_flow_knowledge(name, doc.knowledge_base)
	if link:
		frappe.db.set_value("AI Agent", agent, "ai_function", name)
	return name


def _is_image_input(message) -> bool:
	"""The one image the old agents took: the caller's `image_url` input, which AI Functions pass on."""
	return message.content_type == "image" and (message.content or "").strip() in ("image_url:{image_url}", "{image_url}")


def _tools(doc) -> list[str]:
	"""The agent's tools, without ones its prompt only mentions."""
	return [row.tool for row in doc.tools or [] if row.tool not in UNUSED_TOOLS.get(doc.name, ())]


def _reads_page_only(doc) -> bool:
	tools = _tools(doc)
	return bool(tools) and all(tool in URL_TOOLS for tool in tools) and (doc.max_iterations or 0) <= MAX_STEPS_FOR_PAGE_READ


def _flow_knowledge_base(old: str | None) -> str | None:
	title = KNOWLEDGE_BASE_MAP.get(old or "")
	# an empty base would ground the function on nothing, so it counts only once it has sources
	if title and frappe.db.exists("Flow Knowledge Source", {"knowledge_base": title}):
		return title
	return None


def _ground_on_flow_knowledge(function: str, old: str) -> None:
	"""The function searches the Flow knowledge base that took in the agent's old one."""
	doc = frappe.get_doc("AI Function", function)
	doc.set("knowledge_bases", [{"knowledge_base": _flow_knowledge_base(old)}])
	doc.save(ignore_permissions=True)


def convert_existing(*, dry_run: bool = False, only=None) -> dict[str, str]:
	"""Convert every agent of this site that can move without changing what it does. The rest
	stay on the old engine. Returns agent name to "converted: <function>" or "skipped: <why>".
	`only`, a test on the agent doc, limits the run to the agents it accepts.

	Preview: bench --site SITE execute finbyzai.hub.agent_conversion.convert_existing --kwargs "{'dry_run': 1}"
	"""
	from finbyzai.workflow_builder.ai_agents import WORKFLOW_AI_AGENTS

	# the authoring agents are converted by the workflow builder's own after_migrate
	own = {seed["name"] for seed in WORKFLOW_AI_AGENTS}
	filters = {"disabled": 0, "ai_function": ("is", "not set"), "flow_agent": ("is", "not set")}
	report = {}
	for agent in frappe.get_all("AI Agent", filters=filters, pluck="name", order_by="name"):
		if agent in own or agent in BUILTIN_FUNCTIONS or agent in FLOW_AGENTS:
			continue
		doc = frappe.get_doc("AI Agent", agent)
		if only and not only(doc):
			continue
		frappe.db.savepoint("finbyzai_convert")
		try:
			_check_safe(doc)
			name = convert_agent(agent, engine="finbyzai", link=True)
			frappe.db.set_value("AI Function", name, "timeout", CONVERTED_TIMEOUT)
			report[agent] = f"converted: {name}"
			if dry_run:
				frappe.db.rollback(save_point="finbyzai_convert")
		except Exception as exc:
			frappe.db.rollback(save_point="finbyzai_convert")
			report[agent] = f"skipped: {exc}"
	frappe.clear_messages()
	return report


def convert_image_agents() -> dict[str, str]:
	"""Convert the agents that read the caller's image. The first run (7 Dec 2026) refused them,
	before AI Functions passed `image_url` on as an image. Other agents are left as they are."""
	return convert_existing(only=lambda doc: any(_is_image_input(m) for m in doc.messages))


def _check_safe(doc) -> None:
	"""What an automatic conversion must not do, beyond `_check_one_shot`."""
	_check_one_shot(doc)
	if doc.get("agent_type") == "Gemini Cache Agent":
		frappe.throw(_("It uses a Gemini cache."))
	if doc.get("thinking_level") not in (None, "", "Default"):
		frappe.throw(_("It sets a thinking level, which AI Functions do not have."))
	if not _schema(doc.output_schema) and any("{format_instructions}" in (m.content or "") for m in doc.messages):
		frappe.throw(_("Its prompt uses format_instructions but it has no output schema."))
	name = FUNCTION_NAMES.get(doc.name) or frappe.scrub(doc.name)
	# never write over a function or prompt that something else made
	for doctype in ("AI Function", "AI Prompt"):
		if frappe.db.exists(doctype, name):
			frappe.throw(_("{0} {1} already exists.").format(doctype, name))
	model = flow_bridge.get_model(_model(doc.llm))
	if not model["enabled"] or not (model["api_key"] or model["base_url"]):
		frappe.throw(_("Flow Model {0} is disabled or has no API key.").format(doc.llm))


def relink_converted() -> list[str]:
	"""Link agents again to the functions converted from them. Another app's fixtures can ship an
	agent without its link, and a migrate then puts it back on the old engine. Only a function
	with the converter's name and its "Converted from" note is linked. Returns the agents linked."""
	linked = []
	for agent in frappe.get_all("AI Agent", filters={"ai_function": ("is", "not set"), "flow_agent": ("is", "not set")}, pluck="name"):
		if flow_agent := FLOW_AGENTS.get(agent):
			# the Flow run needs a user with the roles its tools use, never the caller's session
			run_as = frappe.db.get_value("AI Agent", agent, "flow_run_as") or frappe.conf.get("finbyzai_flow_run_as")
			if run_as and frappe.db.exists("Flow Agent", flow_agent):
				values = {"flow_agent": flow_agent, "flow_run_as": run_as}
				frappe.db.set_value("AI Agent", agent, values, update_modified=False)
				linked.append(agent)
			continue
		if function := BUILTIN_FUNCTIONS.get(agent):
			if frappe.db.exists("AI Function", function):
				frappe.db.set_value("AI Agent", agent, "ai_function", function, update_modified=False)
				linked.append(agent)
			continue
		name = FUNCTION_NAMES.get(agent) or frappe.scrub(agent)
		description = frappe.db.get_value("AI Function", name, "description")
		if description in (f"Converted from AI Agent {agent}", _("Converted from AI Agent {0}").format(agent)):
			frappe.db.set_value("AI Agent", agent, "ai_function", name, update_modified=False)
			linked.append(agent)
	return linked


def to_jinja(template: str) -> str:
	"""LangChain f-string template to Jinja. `{{` and `}}` are literal braces there."""

	def swap(match: re.Match) -> str:
		if match.group(1):
			return "{{ " + match.group(1) + " }}"
		return "{{ '{' }}" if match.group(0) == "{{" else "{{ '}' }}"

	return TOKEN.sub(swap, template or "")


def _check_one_shot(doc) -> None:
	reasons = []
	if _tools(doc) and not _reads_page_only(doc):
		reasons.append(_("it has tools"))
	if doc.knowledge_base and not _flow_knowledge_base(doc.knowledge_base):
		reasons.append(_("its knowledge base {0} has no filled Flow knowledge base yet").format(doc.knowledge_base))
	if doc.get("enable_memory"):
		reasons.append(_("it keeps memory"))
	if doc.agent_type == "Image Generation Agent":
		reasons.append(_("it generates images"))
	if any(m.type not in ("system", "human") for m in doc.messages):
		reasons.append(_("it has messages other than system and human"))
	if any((m.content_type or "text") != "text" and not _is_image_input(m) for m in doc.messages):
		reasons.append(_("it sends an image, audio or file"))  # the conversion would drop it
	if reasons:
		frappe.throw(_("{0} is not one-shot: {1}.").format(doc.name, ", ".join(reasons)))


def _schema(value) -> dict | None:
	if not value:
		return None
	schema = json.loads(value) if isinstance(value, str) else value
	return schema or None


def _model(llm: str | None) -> str:
	"""The Flow Model made from the agent's LLM. No silent switch to another model."""
	if llm and frappe.db.exists("Flow Model", llm):
		return llm
	frappe.throw(_("LLM {0} has no Flow Model. Add one, then convert.").format(llm or "-"))
