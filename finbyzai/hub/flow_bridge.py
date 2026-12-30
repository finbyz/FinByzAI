"""The one place in FinByzAI that imports `frappe.flow`.

Flow is alpha and changes often. Every other module calls these functions, so a Flow
change is fixed here only.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

import frappe
from frappe import _

if TYPE_CHECKING:
	from collections.abc import Iterator

MIN_FRAPPE_VERSION = (16, 60)
USAGE_FIELDS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "cost")
APP = "finbyzai"
RUNTIME_TOOLS_MODULE = "finbyzai.hub.runtime_tools"
# Flow's code-side names, re-exported so app code never imports frappe.flow itself
FLOW_EXPORTS = ("Agent", "Pending", "Tool", "ToolContext", "Trigger", "tool")


def __getattr__(name: str) -> Any:
	"""`from finbyzai.hub.flow_bridge import Agent, tool, ...`, imported only when used."""
	if name not in FLOW_EXPORTS:
		raise AttributeError(name)
	import frappe.flow
	from frappe.flow.lib import tool as flow_tool

	return getattr(frappe.flow, name, None) or getattr(flow_tool, name)


class FlowUnavailable(frappe.ValidationError):
	"""Flow is missing on this site, or older than the hub needs."""


def flow_version_ok(*, throw: bool = True) -> bool:
	"""Whether this site runs a Frappe with Flow at MIN_FRAPPE_VERSION or newer."""
	problem = _flow_problem()
	if problem and throw:
		frappe.throw(problem, exc=FlowUnavailable, title=_("Flow Not Available"))
	return not problem


def _flow_problem() -> str | None:
	try:
		import frappe.flow  # noqa: F401
	except ImportError:
		return _("FinByzAI needs Frappe Flow. Update Frappe to version 16.60 or newer.")
	if _version_tuple(frappe.__version__) < MIN_FRAPPE_VERSION:
		return _("FinByzAI needs Frappe 16.60 or newer for Flow. This site runs {0}.").format(
			frappe.__version__
		)
	return None


def _version_tuple(version: str) -> tuple[int, ...]:
	parts = []
	for part in version.split(".")[:2]:
		digits = "".join(ch for ch in part if ch.isdigit())
		parts.append(int(digits or 0))
	return tuple(parts)


# --- runs ----------------------------------------------------------------


def start_agent_run(
	agent: str,
	input: str,
	*,
	run_as: str | None = None,
	reference_doctype: str | None = None,
	reference_name: str | None = None,
	on_complete: str | None = None,
	session: str | None = None,
	source: str = "Manual",
):
	"""Start `input` on Flow Agent `agent` and return the Running Flow Run, in a new session or
	in `session` when given (a channel conversation keeps one session).

	`run_as` is the user the session belongs to, so tools run with that user's roles.
	Flow calls the dotted path `on_complete` with the Flow Run once the run ends.
	"""
	from finbyzai.hub import ledger

	flow_version_ok()
	if not frappe.db.exists("Flow Agent", agent):
		frappe.throw(_("Flow Agent {0} does not exist.").format(agent), frappe.DoesNotExistError)
	ledger.check_budget(engine=agent_app(agent), agent=agent, user=run_as or frappe.session.user)
	with _as_user(run_as):
		agent_doc = frappe.get_doc("Flow Agent", agent)
		return agent_doc.run(
			input,
			session=session,
			source=source,
			reference_doctype=reference_doctype,
			reference_name=reference_name,
			on_complete=on_complete,
		)


RUN_WAIT_SECONDS = 300
FINISHED = ("Completed", "Denied", "Failed")


class RunNotFinished(Exception):
	"""A Flow run did not finish within the wait, or stopped for approval."""


def run_agent_and_wait(agent: str, input: str, **options) -> str:
	"""The text answer of `run_and_wait`, for the old AgentService callers."""
	return run_and_wait(agent, input, **options).output or ""


def run_and_wait(
	agent: str,
	input: str,
	*,
	run_as: str | None = None,
	session: str | None = None,
	reference_doctype: str | None = None,
	reference_name: str | None = None,
	timeout: int = RUN_WAIT_SECONDS,
):
	"""Run `agent` and return the Flow Run's name, session and output once it ends.
	`session` continues an earlier run's conversation.

	Background jobs only: the run is written by the flow server's callbacks in other
	transactions, so the wait commits between reads (as Flow itself commits a new session).
	"""
	import time

	if not getattr(frappe.local, "job", None) and not frappe.flags.in_test:
		frappe.throw(
			_("Flow agent {0} can only be awaited in a background job. Enqueue the call.").format(agent),
			title=_("Run in Background"),
		)
	run = start_agent_run(
		agent,
		input,
		run_as=run_as,
		session=session,
		reference_doctype=reference_doctype,
		reference_name=reference_name,
		# a job's run says Trigger like its session: Flow hides a service user's Manual runs from System Managers
		source=(frappe.db.get_value("Flow Session", session, "source") if session else None) or "Manual",
	)
	deadline = time.monotonic() + timeout
	while True:
		if not frappe.flags.in_test:
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- see docstring: read the callbacks' writes
		row = frappe.db.get_value("Flow Run", run.name, ["name", "session", "status", "output", "error"], as_dict=True)
		if row.status in FINISHED:
			break
		if row.status == "Paused":
			raise RunNotFinished(_("Flow run {0} is waiting for approval.").format(run.name))
		if time.monotonic() > deadline:
			raise RunNotFinished(_("Flow run {0} did not finish in {1} seconds.").format(run.name, timeout))
		time.sleep(1)
	if row.status != "Completed":
		frappe.throw(_("Flow run {0} {1}: {2}").format(run.name, row.status.lower(), row.error or ""))
	return row


def new_job_session(agent: str, title: str, *, run_as: str | None = None, model: str | None = None) -> str:
	"""A session for a one-shot job, not a chat. Flow makes a paid call to name an untitled
	session and may suggest replies in a chat; a title and the Trigger source avoid both.
	`model` is a Flow Model for this session only; without it the agent's own model is used."""
	from frappe.flow.lib.session import new_session

	flow_version_ok()
	with _as_user(run_as):
		return new_session(agent, title=title, source="Trigger", model=model).name


def web_tools() -> list:
	"""Flow's own tools to search the web and to read a public page."""
	from frappe.flow.tools.builtins import web_fetch, web_search

	return [web_search, web_fetch]


def tool_text(session: str) -> str:
	"""Everything the tools returned in Flow Session `session`, to check an answer against it."""
	rows = frappe.get_all(
		"Flow Session Message",
		filters={"parent": session, "parenttype": "Flow Session", "role": "tool"},
		pluck="content",
		order_by="idx",
	)
	return "\n".join(row for row in rows if row)


def get_run(name: str):
	"""The Flow Run `name`."""
	return frappe.get_doc("Flow Run", name)


def agent_app(agent: str | None) -> str | None:
	"""The app that declares Flow Agent `agent`, or None for an agent made in Desk."""
	return frappe.db.get_value("Flow Agent", agent, "app") if agent else None


def session_info(session: str) -> dict[str, Any]:
	"""agent, engine (the agent's app), owner and LiteLLM model id of Flow Session `session`."""
	row = frappe.db.get_value("Flow Session", session, ["agent", "model", "owner"], as_dict=True)
	if not row:
		frappe.throw(_("Flow Session {0} does not exist.").format(session), frappe.DoesNotExistError)
	model = row.model or frappe.db.get_value("Flow Agent", row.agent, "model")
	return {
		"agent": row.agent,
		"engine": agent_app(row.agent),
		"owner": row.owner,
		"model": frappe.db.get_value("Flow Model", model, "model_id") or model,
	}


def disable_agent_triggers(agent: str) -> list[str]:
	"""Switch off the enabled Flow Triggers of `agent`. Returns their names."""
	names = frappe.get_all("Flow Trigger", filters={"agent": agent, "enabled": 1}, pluck="name")
	for name in names:
		frappe.db.set_value("Flow Trigger", name, "enabled", 0)
	if names:
		from frappe.flow.triggers.triggers import clear_trigger_cache

		clear_trigger_cache()
	return names


@contextmanager
def _as_user(user: str | None) -> Iterator[None]:
	if not user or user == frappe.session.user:
		yield
		return
	if not frappe.db.get_value("User", user, "enabled"):
		frappe.throw(_("User {0} is missing or disabled.").format(user), title=_("Invalid Run As User"))
	previous = frappe.session.user
	frappe.set_user(user)  # nosemgrep: frappe-setuser
	try:
		yield
	finally:
		frappe.set_user(previous)  # nosemgrep: frappe-setuser


# --- usage ---------------------------------------------------------------


def read_usage(
	session: str, since_seq: int = 0, *, client=None, check_permission: bool = True
) -> list[dict[str, Any]]:
	"""One row per model call in Flow Session `session` after log entry `since_seq`.

	Each row has seq, subagent_id, purpose, standalone and the token and cost fields.
	Flow's usage event has no model, so take it from the session. Sub-agent calls are
	included, as Flow counts them in Flow Run.usage too. The usage collector passes
	`check_permission=False`: it runs as whoever ended the run, which for a guest chat is
	Guest, who may not read the session yet whose spend must still be logged.
	"""
	if check_permission:
		frappe.has_permission("Flow Session", "read", session, throw=True)
	if client is None:
		from frappe.flow.daemon.client import DaemonClient

		with DaemonClient.for_site() as daemon:
			entries = daemon.entries(session, since=since_seq, path="all")["entries"]
	else:
		entries = client.entries(session, since=since_seq, path="all")["entries"]
	return [_usage_row(entry) for entry in entries if entry.get("type") == "usage"]


def _usage_row(entry: dict[str, Any]) -> dict[str, Any]:
	row = {
		"seq": entry.get("seq"),
		"subagent_id": entry.get("subagent_id"),
		"purpose": entry.get("purpose"),
		"standalone": bool(entry.get("standalone")),
	}
	for field in USAGE_FIELDS:
		row[field] = entry.get(field) or 0
	return row


# --- models --------------------------------------------------------------


def get_model(name: str) -> dict[str, Any]:
	"""Flow Model `name` with the credentials it resolves to: provider, model_id, api_key,
	base_url, extra_params, embedding and enabled. Keys come from the model, else its
	Flow Provider. Server side only: never send the result to a browser."""
	from frappe.flow.lib.model import resolve_provider_credentials

	doc = frappe.get_doc("Flow Model", name)
	provider = resolve_provider_credentials(doc.model_id, doc.provider)
	return {
		"name": doc.name,
		"provider": doc.provider or doc.model_id.partition("/")[0],
		"model_id": doc.model_id,
		"api_key": doc.get_password("api_key", raise_exception=False) or provider.get("api_key"),
		"base_url": doc.base_url or provider.get("base_url"),
		"extra_params": doc.model_params(),
		"embedding": bool(doc.embedding),
		"enabled": bool(doc.enabled),
	}


def litellm_kwargs(model: str) -> dict[str, Any]:
	"""Keyword arguments for a direct LiteLLM call to Flow Model `model`."""
	config = get_model(model)
	if not config["enabled"]:
		frappe.throw(_("Flow Model {0} is disabled.").format(model), title=_("Disabled Model"))
	model_id, api_base = _litellm_route(config["model_id"], config["provider"], config["base_url"])
	kwargs = {**config["extra_params"], "model": model_id, "api_key": config["api_key"]}
	if api_base:
		kwargs["api_base"] = api_base
	return kwargs


# A provider of one's own says which API it speaks; this is LiteLLM's prefix for each
LITELLM_PREFIXES = {
	"chat_completions": "openai",
	"anthropic_messages": "anthropic",
	"responses": "openai/responses",
	"gemini": "gemini",
}


def _litellm_route(model_id: str, provider: str, api_base: str | None) -> tuple[str, str | None]:
	"""The model and base LiteLLM needs for Flow's `model_id`.

	Older Frappe has `litellm_route` for this. Newer Frappe calls providers itself, without
	LiteLLM, and dropped it, so the two cases LiteLLM cannot read are mapped here: a Grove
	model and a provider of one's own.
	"""
	from frappe.flow.lib import model as flow_model

	if route := getattr(flow_model, "litellm_route", None):
		return route(model_id, api_base)
	if model_id.startswith(f"{flow_model.SITE_PROVIDER}/"):
		return _grove_route(model_id, api_base)
	return _custom_route(model_id, flow_model.custom_provider_api(provider), api_base)


def _grove_route(model_id: str, api_base: str | None) -> tuple[str, str]:
	"""Grove serves Claude on Anthropic's API and every other model on OpenAI's."""
	name = model_id.partition("/")[2]
	if not name or not api_base:
		frappe.throw(_("Flow Model {0} needs a Grove model ID and the gateway URL.").format(model_id))
	base = api_base.rstrip("/")
	if name.rpartition("/")[2].startswith("claude"):
		return f"anthropic/{name}", f"{base}/anthropic"
	return f"openai/{name}", f"{base}/openai/v1"


def _custom_route(model_id: str, api: str | None, api_base: str | None) -> tuple[str, str | None]:
	"""A provider LiteLLM knows (no `api`) keeps its model ID."""
	if not api:
		return model_id, api_base
	return f"{LITELLM_PREFIXES[api]}/{model_id.partition('/')[2]}", api_base


# --- tools made at runtime -------------------------------------------------


def make_tool(
	*,
	name: str,
	description: str,
	parameters: dict[str, Any],
	handler: str,
	requires_confirmation: bool = True,
	bound: dict[str, Any] | None = None,
):
	"""A Flow Tool object built from data, not from a decorated function.

	`parameters` is a JSON schema object. Flow calls the dotted path `handler` as
	`handler(args: dict, ctx: ToolContext, **bound)`; its return value is the tool's
	result. `bound` tells one handler which tool it serves, such as an MCP tool's name.
	"""
	from frappe.flow.lib.tool import Tool

	def run(*, ctx, **kwargs):
		return frappe.get_attr(handler)(kwargs, ctx, **(bound or {}))

	return Tool(
		name=name,
		description=description,
		parameters=parameters,
		func=run,
		requires_confirmation=requires_confirmation,
	)


def register_runtime_tool(name: str, description: str, *, requires_confirmation: bool = True) -> str:
	"""Create or update the locked Imported Flow Tool `finbyzai/<name>` that points at
	`finbyzai.hub.runtime_tools.<name>`. Returns the Flow Tool name, which agents attach.
	A source under the `finbyzai_runtime_tools` hook must answer for `name`."""
	slug = f"{APP}/{name}"
	definition = {
		"type": "Imported",
		"import_path": f"{RUNTIME_TOOLS_MODULE}.{name}",
		"description": description,
		"requires_confirmation": int(requires_confirmation),
		"background": 0,
		"is_system_generated": 1,
	}
	if frappe.db.exists("Flow Tool", slug):
		current = frappe.db.get_value("Flow Tool", slug, list(definition), as_dict=True)
		if any(current.get(key) != value for key, value in definition.items()):
			# Flow locks these fields on saves of code-owned tools; the code owns them here
			frappe.db.set_value("Flow Tool", slug, definition)
		return slug
	frappe.get_doc(
		{"doctype": "Flow Tool", "slug": slug, "title": name.replace("_", " ").title(), **definition}
	).insert(ignore_permissions=True)
	return slug


# --- knowledge -------------------------------------------------------------------


def knowledge_search(kbs: list[str], query: str, limit: int = 8) -> list[dict[str, Any]]:
	"""Flow's hybrid search over `kbs`: text, score, title and url (for URL sources) per passage."""
	from frappe.flow.knowledge.retriever import retrieve

	hits = retrieve(query, kbs=kbs, limit=limit)
	sources = frappe.get_all(
		"Flow Knowledge Source",
		filters={"knowledge_base": ("in", kbs), "title": ("in", list({hit["source"] for hit in hits}))},
		fields=["title", "url"],
	)
	urls = {row.title: row.url for row in sources}
	return [
		{
			"text": hit["content"],
			"score": hit["score"],
			"title": hit["source"],
			"url": urls.get(hit["source"]),
			"reference_doctype": hit.get("reference_doctype"),
			"reference_name": hit.get("reference_name"),
		}
		for hit in hits
	]


def agent_knowledge_bases(agent: str) -> list[str]:
	return frappe.get_all(
		"Flow Agent Knowledge Base", filters={"parent": agent, "parenttype": "Flow Agent"}, pluck="knowledge_base"
	)


def ensure_knowledge_base(title: str, description: str | None = None) -> str:
	if not frappe.db.exists("Flow Knowledge Base", title):
		frappe.get_doc(
			{"doctype": "Flow Knowledge Base", "title": title, "enabled": 1, "description": description}
		).insert(ignore_permissions=True)
	return title


def add_source(knowledge_base: str, source_type: str, title: str, *, ingest: bool = True, **fields) -> str:
	"""Create a Flow Knowledge Source and return its name. Flow queues its ingestion, unless
	`ingest` is False: then the caller passes it to `ingest_sources`."""
	doc = frappe.get_doc(
		{
			"doctype": "Flow Knowledge Source",
			"knowledge_base": knowledge_base,
			"source_type": source_type,
			"title": title[:140],
			**fields,
		}
	)
	doc.flags.skip_auto_ingest = not ingest
	doc.insert(ignore_permissions=True)
	return doc.name


def set_source_content(name: str, content: str, *, ingest: bool = True) -> None:
	"""New text for a Text source. Flow embeds it again when it changed, unless `ingest` is
	False: then the caller passes it to `ingest_sources`."""
	doc = frappe.get_doc("Flow Knowledge Source", name)
	doc.content = content
	doc.flags.skip_auto_ingest = not ingest
	doc.save(ignore_permissions=True)
	if not ingest:
		doc.db_set("status", "Pending", update_modified=False)


def ingest_sources(names: list[str]) -> None:
	"""Embed Flow sources one after another in this one job.

	A worker forks a new process for each job, and each new process pays the model library's
	start-up before its first embedding call (about 7 s on 16 Dec 2026: the import, and a
	download of its price list). Flow queues one job per source, so a site of hundreds of
	pages spends most of its time starting up. Sources that no longer exist are skipped; a
	failed source is marked Failed by Flow and the rest go on."""
	from frappe.flow.knowledge.ingest import ingest_source

	for name in names:
		if not frappe.db.exists("Flow Knowledge Source", name):
			continue
		try:
			ingest_source(name)
		except Exception:
			frappe.log_error(title=f"Flow Knowledge Source {name} was not embedded")


def remove_source(name: str) -> None:
	if frappe.db.exists("Flow Knowledge Source", name):
		frappe.delete_doc("Flow Knowledge Source", name, ignore_permissions=True)


def source_state(name: str) -> dict[str, Any]:
	"""status, chunk_count and error_log of a Flow Knowledge Source."""
	return frappe.db.get_value(
		"Flow Knowledge Source", name, ["status", "chunk_count", "error_log"], as_dict=True
	) or {}


def new_chat_session(agent: str, *, title: str | None = None) -> str:
	"""A new Flow chat session with `agent` for the current user; Flow's chat opens it at /flow/s/<name>."""
	from frappe.flow.lib.session import new_session

	flow_version_ok()
	if not frappe.db.exists("Flow Agent", agent):
		frappe.throw(_("Flow Agent {0} does not exist.").format(agent), frappe.DoesNotExistError)
	return new_session(agent, title=title).name
