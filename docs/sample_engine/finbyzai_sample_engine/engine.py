"""Everything the sample engine adds. Each function is named in hooks.py."""

from __future__ import annotations

from typing import Annotated, Any

import frappe
from frappe import _
from frappe.flow import Agent, Trigger, tool

from finbyzai.hub.engines import ensure_service_user

APP = "finbyzai_sample_engine"
SETTINGS = "Sample Engine Settings"
# the roles its automations need, and no more: Flow User to use Flow agents (Flow refuses
# a trigger whose user lacks it), FinByzAI User for AI Functions. A System User also gets
# Desk User, which reads Notes.
SERVICE_ROLES = ["Flow User", "FinByzAI User"]


def service_user() -> str:
	return ensure_service_user(APP, SERVICE_ROLES)


def after_install() -> None:
	service_user()


def _settings():
	return frappe.get_cached_doc(SETTINGS)


# --- Flow: a tool, an agent, a trigger --------------------------------------------------


@tool
def note_word_count(note: Annotated[str, "The name of the Note"], *, ctx) -> dict:
	"""Count the words in a Note the user can read."""
	doc = frappe.get_doc("Note", note)
	doc.check_permission("read")
	text = frappe.utils.strip_html(doc.content or "")
	return {"note": note, "title": doc.title, "words": len(text.split())}


def agents() -> list:
	model = _settings().model or frappe.db.get_value("Flow Model", {"enabled": 1, "embedding": 0}, "name")
	if not model:
		return []  # Flow keeps the agent it synced before; a later migrate adds it
	return [
		Agent(
			name="note_helper",
			model=model,
			description="Answers questions about Notes.",
			instructions="You help with Notes. Use note_word_count when asked about a Note's length. Be brief.",
			tools=[note_word_count],
			max_iterations=5,
		)
	]


def triggers() -> list:
	tag = _settings().note_tag or "[sample]"
	return [
		Trigger(
			title="summarise_tagged_note",
			agent="note_helper",
			doctype="Note",
			doc_event="after_insert",
			condition=f"doc.title and doc.title.startswith({tag!r})",
			prompt="Count the words in Note {{ doc.name }} and say it in one sentence.",
			# never Administrator: the engine's own user with only its roles
			run_as=service_user(),
		)
	]


# --- a workflow step -------------------------------------------------------------------


def workflow_nodes() -> list[dict[str, Any]]:
	return [
		{
			"type": f"action.{APP}.word_count",
			"label": "Count words",
			"description": "Count the words in a text built from the record.",
			"category": "Sample Engine",
			"executor": f"{APP}.engine.run_word_count",
			"default_config": {"text": "{{ doc.name }}"},
			"authoring_schema": {"required": ["text"]},
			"output_paths": ["words"],
		}
	]


def run_word_count(run, token, node, record, value_record, outputs) -> dict:
	"""Workflow executor: called with the run, the step, the record and earlier outputs."""
	template = (node.get("config") or {}).get("text") or ""
	# the workflow author wrote this template; Frappe renders it in a sandbox
	text = frappe.render_template(template, {"doc": value_record, "outputs": outputs})  # nosemgrep: frappe-ssti
	return {"status": "COMPLETE", "output": {"words": len(text.split())}}


# --- an AI Function and its prompt ------------------------------------------------------


def prompts() -> list[dict[str, Any]]:
	return [
		{
			"name": "sample_note_title",
			"category": "Sample Engine",
			"system": "You write short titles. Reply with the title only, at most eight words.",
			"user": "Write a title for this note:\n\n{{ text }}",
		}
	]


def functions() -> list[dict[str, Any]]:
	return [
		{
			"name": "sample_note_title",
			"kind": "Text",
			"prompt": "sample_note_title",
			"description": "A short title for a note. Sample Engine.",
			"models": ["anthropic/claude-haiku-5-5"],
			"temperature": 0.2,
			"max_tokens": 40,
			"timeout": 20,
		}
	]


@frappe.whitelist(methods=["POST"])
def suggest_title(note: str) -> str:
	"""Used by the Studio page. Runs the AI Function, which writes an AI Call."""
	from finbyzai.hub.functions import run_function

	doc = frappe.get_doc("Note", note)
	doc.check_permission("read")
	result = run_function("sample_note_title", {"text": frappe.utils.strip_html(doc.content or "")[:4000]}, reference_doctype="Note", reference_name=note)
	return result.get("output") or ""


@frappe.whitelist(methods=["GET"])
def note_stats() -> list[dict[str, Any]]:
	"""Used by the Studio page: the user's latest Notes with word counts."""
	notes = frappe.get_list("Note", fields=["name", "title", "content"], order_by="modified desc", limit=10)
	return [{"name": n.name, "title": n.title, "words": len(frappe.utils.strip_html(n.content or "").split())} for n in notes]
