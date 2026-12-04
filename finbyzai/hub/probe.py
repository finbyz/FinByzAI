"""Dev-only probe that proves Flow's code hooks work for FinByzAI (TASK41805 spike).

The agent and trigger sync only on a site with `finbyzai_hub_probe: 1` in site config.
The two tools always sync, as Flow's `flow_tools` hook has no switch; no agent uses
them outside the probe. Remove this module in the clean-up subtask.
"""

from __future__ import annotations

from typing import Any

import frappe
from frappe.utils import now_datetime

from finbyzai.hub import flow_bridge
from finbyzai.hub.flow_bridge import tool

PROBE_MODEL = "anthropic/claude-haiku-5-5"
PROBE_NOTE_TAG = "[hub-probe]"
RUNTIME_TOOL = "hub_probe_word_count"


def enabled() -> bool:
	return bool(frappe.conf.get("finbyzai_hub_probe"))


@tool
def hub_probe_echo(text: str, *, ctx) -> dict:
	"""Return the text unchanged, with the user the tool ran as."""
	return {"text": text, "user": ctx.user}


@tool
def hub_probe_server_time(*, ctx) -> str:
	"""Return the server's current date and time."""
	return str(now_datetime())


def agents() -> list:
	if not enabled():
		return []
	return [
		flow_bridge.Agent(
			name="hub_probe",
			model=PROBE_MODEL,
			description="Dev probe for the FinByzAI hub.",
			instructions="You test tools. Use the tools the user names and report their results briefly.",
			tools=[hub_probe_echo, hub_probe_server_time],
			max_iterations=5,
		)
	]


def triggers() -> list | None:
	if not enabled():
		return []
	return [
		flow_bridge.Trigger(
			title="hub_probe_note",
			agent="hub_probe",
			doctype="Note",
			doc_event="after_insert",
			condition=f"doc.title and doc.title.startswith('{PROBE_NOTE_TAG}')",
			prompt="Call hub_probe_echo with the text: {{ doc.title }}",
		)
	]


# --- runtime tool pattern -------------------------------------------------


def runtime_tool_source(name: str) -> dict[str, Any] | None:
	"""A `finbyzai_runtime_tools` source with one tool, as an MCP server source would have many."""
	if name != RUNTIME_TOOL:
		return None
	return {
		"description": "Count the words in a text.",
		"parameters": {
			"type": "object",
			"properties": {"text": {"type": "string", "description": "The text to count."}},
			"required": ["text"],
		},
		"handler": "finbyzai.hub.probe.count_words",
		"requires_confirmation": False,
	}


def count_words(args: dict, ctx) -> dict:
	return {"words": len((args.get("text") or "").split())}


def setup_runtime_probe() -> str:
	"""Register the runtime tool and attach it to a site agent `hub-probe-runtime`.
	Run with `bench --site SITE execute finbyzai.hub.probe.setup_runtime_probe`."""
	tool_name = flow_bridge.register_runtime_tool(
		RUNTIME_TOOL, "Count the words in a text.", requires_confirmation=False
	)
	agent = "hub-probe-runtime"
	if not frappe.db.exists("Flow Agent", agent):
		frappe.get_doc(
			{
				"doctype": "Flow Agent",
				"title": agent,
				"model": PROBE_MODEL,
				"instructions": "Use your tools to answer.",
				"max_iterations": 5,
				"tools": [{"tool": tool_name}],
			}
		).insert(ignore_permissions=True)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit (bench execute helper)
	return agent


def record_completion(run) -> None:
	"""`on_complete` for probe runs: keeps the run's end state in cache for an hour."""
	frappe.cache.set_value(f"finbyzai_hub_probe_done:{run.name}", run.status, expires_in_sec=3600)


def completion(run_name: str) -> str | None:
	return frappe.cache.get_value(f"finbyzai_hub_probe_done:{run_name}")
