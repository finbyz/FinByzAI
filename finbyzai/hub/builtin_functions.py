"""Prompts and AI Functions that finbyzai itself ships.

`classify` serves the workflow "AI choice" step. The others replace three one-shot
agents (TASK41807): Job Skills Extractor, FAQs Agent and Meeting MOM Generation Agent.
"""

from __future__ import annotations

from typing import Any

import frappe

FETCH_TIMEOUT = 15
# site config `finbyzai_page_fetch_hosts` replaces this list
DEFAULT_FETCH_HOSTS = ["finbyz.tech", "www.finbyz.tech"]
PAGE_TEXT_LIMIT = 30000

SKILLS_SYSTEM = """You extract skills from job descriptions.
Extract all relevant skills, explicit and implied: technical skills, soft skills, tools,
technologies, domain expertise and other competencies the role needs.
Read all four sections. Remove duplicates. Do not invent skills: extract only what
can be inferred from the text."""

SKILLS_USER = """1. Designation: {{ designation }}

2. Small Description: {{ small_description }}

3. Full Description: {{ description }}

4. Skills Section: {{ skills }}"""

FAQ_SYSTEM = """You write clear, SEO-friendly FAQs for a company website.
Use the page text below, not menus, headers or footers. Find the key topics, products,
services and the questions a buyer would search for. Write 5 to 10 FAQs that are clear,
short, natural for search, and useful to a potential customer. Answer only from the page."""

FAQ_USER = """Page URL: {{ url }}

Page text:
{{ page_text }}"""

MOM_SYSTEM = """You write Minutes of Meeting (MOM) for a technology consulting firm. Leads,
clients and stakeholders read them directly, so write them as a sharp person would right
after the call: plain, direct sentences in active voice, no filler such as "it was
discussed that", no repetition across sections, and bold only for key terms, decisions,
owners or critical statuses.

Let the structure follow the conversation. Include only the sections that apply:
1. Header: Meeting (purpose or title), Date and Time, Attendees. Split Company Team and
   Client Team only when both took part.
2. Overview: one or two sentences on the objective and status.
3. Key Discussion and Decisions, grouped by topic in the order discussed.
4. Client / External Expectations, only when an outside party must act.
5. Action Items as a Markdown table | # | Action Item | Owner | Target Date |, only when
   items with owners exist. Never invent dates; write "To be decided".
6. Next Steps, only when discussed.

Never invent attendees, decisions, commitments, deadlines or client presence. Treat
participants as internal unless an outside party is clear. Omit empty sections; never
write "N/A".

Return subject, mom and actionables. Keep a non-empty Subject unchanged, else write a plain
subject of up to 140 characters. Put the full MOM in mom as Markdown. List every concrete
action item in actionables: actionable (up to 140 characters), responsible (a name if
known), expected_completion_date as YYYY-MM-DD only when agreed (else empty), and
responsible_user only when it is an exact User ID from the company representatives (else
empty). Use an empty list when there are no action items."""

MOM_USER = """Subject: {{ subject }}
Meeting ID/Name: {{ name }}
Purpose: {{ purpose }}
Posting Date: {{ posting_date }}
Meeting From: {{ meeting_from }}
Meeting To: {{ meeting_to }}
Organization: {{ organization }}
Party Type: {{ party_type }}
Party: {{ party }}
Project: {{ project }}
Task: {{ task }}
Arranged By: {{ meeting_arranged_by }}

Company Attendees:
{{ company_representatives }}

External Party Attendees:
{{ party_representatives }}

Discussion / Call Transcript:
{{ description }}"""

GROUNDED_SYSTEM = "You answer questions for FinByz Tech. Follow the rule given with the question."
GROUNDED_USER = "{{ question }}"

JUDGE_SYSTEM = """You check an answer from a knowledge base test.
If must_refuse is true, the answer passes only when it says it does not know (or cannot
answer from its sources) and invents nothing.
Otherwise the answer passes only when it states every expected fact (same meaning is
enough, wording may differ) and, when expected links are given, cites at least one of them.
Reply with JSON: {"passed": true or false, "reason": "<one short sentence>"}."""

JUDGE_USER = """Question: {{ question }}
must_refuse: {{ must_refuse }}
Expected facts (one per line):
{{ expected_facts }}
Expected links (one per line, any one is enough):
{{ expected_url }}

Answer to check:
{{ answer }}"""

CLASSIFY_SYSTEM = "You sort a text into one of the given labels. Pick the label that fits best."
CLASSIFY_USER = "{{ text }}"

# Workflow "Understand with AI" keeps its own prompt text; these functions only pass it through,
# so a site can move that step onto AI Functions (site config finbyzai_ai_generate_via_functions).
PASS_THROUGH_SYSTEM = "{{ system }}"
PASS_THROUGH_USER = "{{ prompt }}"
WORKFLOW_TEXT_FUNCTIONS = {
	"summarize": "Summarize or extract text for the workflow step Understand with AI.",
	"draft": "Draft a reply for the workflow step Understand with AI.",
	"answer": "Answer a question for the workflow step Understand with AI.",
}


def prompts() -> list[dict[str, Any]]:
	return [
		{"name": "classify", "category": "Workflow", "system": CLASSIFY_SYSTEM, "user": CLASSIFY_USER},
		*(
			{"name": name, "category": "Workflow", "system": PASS_THROUGH_SYSTEM, "user": PASS_THROUGH_USER}
			for name in WORKFLOW_TEXT_FUNCTIONS
		),
		{"name": "job_skills_extractor", "category": "HR", "system": SKILLS_SYSTEM, "user": SKILLS_USER},
		{"name": "faq_generator", "category": "Website", "system": FAQ_SYSTEM, "user": FAQ_USER},
		{"name": "meeting_mom", "category": "Meetings", "system": MOM_SYSTEM, "user": MOM_USER},
		{"name": "grounded_answer", "category": "Knowledge", "system": GROUNDED_SYSTEM, "user": GROUNDED_USER},
		{"name": "knowledge_judge", "category": "Knowledge", "system": JUDGE_SYSTEM, "user": JUDGE_USER},
	]


def functions() -> list[dict[str, Any]]:
	return knowledge_functions() + [
		{
			"name": "classify",
			"kind": "Classify",
			"prompt": "classify",
			"description": "Pick one of the labels in inputs.options for inputs.text.",
			"models": ["anthropic/claude-haiku-5-5", "openrouter/anthropic/claude-haiku-5.5"],
			"confidence_threshold": 0.7,
			"temperature": 0,
			"timeout": 20,
		},
		*(
			{
				"name": name,
				"kind": "Text",
				"prompt": name,
				"description": description,
				"models": ["anthropic/claude-sonnet-5-5", "anthropic/claude-haiku-5-5"],
				"timeout": 60,
			}
			for name, description in WORKFLOW_TEXT_FUNCTIONS.items()
		),
		{
			"name": "job_skills_extractor",
			"kind": "Extract",
			"prompt": "job_skills_extractor",
			"description": "Skills from a Job Opening. Replaces the Job Skills Extractor agent.",
			"models": ["anthropic/claude-haiku-5-5", "openrouter/google/gemini-3.1-flash-lite"],
			"output_schema": {
				"type": "object",
				"properties": {"skills": {"type": "array", "items": {"type": "string"}}},
				"required": ["skills"],
			},
			"timeout": 20,
		},
		{
			"name": "faq_generator",
			"kind": "JSON",
			"prompt": "faq_generator",
			"description": "FAQs for a published web page. Replaces the FAQs Agent.",
			"models": ["anthropic/claude-haiku-5-5", "openai/gpt-4.1-mini"],
			"prepare_inputs": "finbyzai.hub.builtin_functions.add_page_text",
			"output_schema": {
				"type": "object",
				"properties": {
					"faqs": {
						"type": "array",
						"items": {
							"type": "object",
							"properties": {"question": {"type": "string"}, "answer": {"type": "string"}},
							"required": ["question", "answer"],
						},
					}
				},
				"required": ["faqs"],
			},
			"temperature": 0.7,
			"timeout": 20,
		},
		{
			"name": "meeting_mom",
			"kind": "JSON",
			"prompt": "meeting_mom",
			"description": "Minutes of Meeting with action items. Replaces the Meeting MOM Generation Agent.",
			"models": ["anthropic/claude-sonnet-5-5", "openrouter/deepseek/deepseek-v4-flash-0731"],
			"output_schema": {
				"type": "object",
				"properties": {
					"subject": {"type": "string", "minLength": 1, "maxLength": 140},
					"mom": {"type": "string", "minLength": 1},
					"actionables": {
						"type": "array",
						"items": {
							"type": "object",
							"properties": {
								"actionable": {"type": "string", "minLength": 1, "maxLength": 140},
								"responsible": {"type": "string", "maxLength": 140},
								"expected_completion_date": {"type": "string"},
								"responsible_user": {"type": "string"},
							},
							"required": ["actionable", "responsible", "expected_completion_date", "responsible_user"],
						},
					},
				},
				"required": ["subject", "mom", "actionables"],
			},
			"timeout": 120,
		},
	]


def knowledge_functions() -> list[dict[str, Any]]:
	return [
		{
			"name": "grounded_answer",
			"kind": "Text",
			"prompt": "grounded_answer",
			"description": "Answer a question from the sources given with it (knowledge tests, strict mode).",
			"models": ["anthropic/claude-haiku-5-5", "openrouter/anthropic/claude-haiku-5.5"],
			"temperature": 0,
			"timeout": 60,
		},
		{
			"name": "knowledge_judge",
			"kind": "JSON",
			"prompt": "knowledge_judge",
			"description": "Judge a knowledge test answer: expected facts, link, or refusal.",
			"models": ["anthropic/claude-sonnet-5-5", "openrouter/anthropic/claude-sonnet-5.5"],
			"output_schema": {
				"type": "object",
				"properties": {"passed": {"type": "boolean"}, "reason": {"type": "string"}},
				"required": ["passed", "reason"],
			},
			"temperature": 0,
			"timeout": 60,
		},
	]


def add_page_text(inputs: dict[str, Any]) -> dict[str, Any]:
	"""The FAQs Agent read the page itself through a tool; a function gets the text first."""
	url = inputs.get("url") or _url_in(inputs.get("query"))
	if inputs.get("page_text") or not url:
		return inputs
	inputs["page_text"] = page_text(url)
	return inputs


def _url_in(text) -> str | None:
	"""The old agents let the model pick the URL from the query text."""
	import re

	match = re.search(r"https?://[^\s<>\"')]+", text or "")
	return match.group(0) if match else None


def add_page_content(inputs: dict[str, Any]) -> dict[str, Any]:
	"""Converted agents whose prompt has {content} and a page URL: the old agent read the page
	with its URL tool when content was empty. Same host allow-list as `page_text`."""
	if inputs.get("content"):
		return inputs
	if url := inputs.get("page_url") or inputs.get("url") or _url_in(inputs.get("query")):
		inputs["content"] = page_text(url)
	return inputs


def page_text(url: str) -> str:
	import requests
	from bs4 import BeautifulSoup

	from urllib.parse import urljoin, urlparse

	allowed = frappe.conf.get("finbyzai_page_fetch_hosts") or DEFAULT_FETCH_HOSTS
	# redirects are followed by hand so that every hop stays on an allowed host
	for _hop in range(4):
		parsed = urlparse(url)
		if parsed.scheme not in ("http", "https") or parsed.hostname not in allowed:
			frappe.throw(frappe._("Pages can be read only from: {0}.").format(", ".join(allowed)))
		response = requests.get(url, timeout=FETCH_TIMEOUT, headers={"User-Agent": "FinByzAI"}, allow_redirects=False)
		if not response.is_redirect:
			break
		url = urljoin(url, response.headers.get("Location", ""))
	else:
		frappe.throw(frappe._("The page redirects too many times."))
	response.raise_for_status()
	soup = BeautifulSoup(response.text, "html.parser")
	for tag in soup(["script", "style", "nav", "header", "footer", "noscript"]):
		tag.decompose()
	return " ".join(soup.get_text(" ").split())[:PAGE_TEXT_LIMIT]
