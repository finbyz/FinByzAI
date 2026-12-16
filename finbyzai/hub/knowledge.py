"""Grounding on Flow knowledge bases: search, and the strict "answer only from sources" input."""

from __future__ import annotations

from typing import Any

import frappe

from finbyzai.hub import flow_bridge

STRICT_RULE = (
	"Answer only from the sources below. Cite the link of each source you use. "
	"If the sources do not answer the question, say that you do not know. Do not guess."
)
PREFER_RULE = "Prefer the sources below and cite their links. Say so when you answer from general knowledge."
DEFAULT_LIMIT = 8


def retrieve(kbs: list[str], query: str, limit: int = DEFAULT_LIMIT) -> list[dict[str, Any]]:
	"""Passages from Flow knowledge bases `kbs`, best first: text, score, title, url."""
	kbs = [kb for kb in kbs or [] if kb]
	if not kbs or not (query or "").strip():
		return []
	return flow_bridge.knowledge_search(kbs, query, limit)


def grounding_mode(agent: str) -> str:
	return frappe.db.get_value("AI Agent Profile", agent, "grounding_mode") or "Off"


def grounded_input(agent: str, question: str, *, limit: int = DEFAULT_LIMIT) -> str:
	"""The question with the agent's top passages and the rule for its grounding mode.
	Off returns the question unchanged. Strict with no passages still carries the rule,
	so the agent says it does not know."""
	mode = grounding_mode(agent)
	if mode == "Off":
		return question
	passages = retrieve(flow_bridge.agent_knowledge_bases(agent), question, limit)
	rule = STRICT_RULE if mode == "Strict" else PREFER_RULE
	return f"{rule}\n\nSources:\n{format_passages(passages) or '(no sources found)'}\n\nQuestion: {question}"


def format_passages(passages: list[dict[str, Any]]) -> str:
	"""Each passage under its link. Sources are not numbered: with numbers, models cite
	"[1]", which a reader (or the test judge) cannot follow. Measured on 16 Dec 2026: 12 of
	14 failed test questions cited only numbers."""
	blocks = []
	for passage in passages:
		url, title = passage.get("url") or "", passage.get("title") or ""
		head = f"Source: {url or title}"
		if url and title and title != url:
			head += f" ({title})"
		blocks.append(f"{head}\n{passage.get('text') or ''}")
	return "\n\n".join(blocks)
