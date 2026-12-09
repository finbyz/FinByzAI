"""AI Call ledger: one row per model call, its cost, budgets and the audit link.

Every model call anywhere in the hub goes through `log_call`. `check_budget` runs
before a call and raises `BudgetExceeded` when a Stop budget or the kill switch says no.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

import frappe
from frappe import _
from frappe.utils import flt, get_first_day, getdate, nowdate

if TYPE_CHECKING:
	from collections.abc import Iterator

SETTINGS = "FinByzAI Hub Settings"
SOURCES = ("Flow", "AI Function", "Workflow", "Embedding", "Image", "Other")
MILLION = 1_000_000
AI_SOURCE_FIELD = "ai_source"
CONTEXT_KEY = "finbyzai_ai_context"


class BudgetExceeded(frappe.ValidationError):
	"""A Stop budget is used up, or the hub kill switch is on."""


# --- logging -----------------------------------------------------------------


def log_call(
	*,
	source: str,
	model: str | None,
	input_tokens: int = 0,
	output_tokens: int = 0,
	cache_read_tokens: int = 0,
	cache_write_tokens: int = 0,
	cost: float | None = None,
	latency_ms: int | None = None,
	status: str = "Success",
	error: str | None = None,
	engine: str | None = None,
	agent: str | None = None,
	flow_run: str | None = None,
	flow_session: str | None = None,
	workflow_run: str | None = None,
	reference_doctype: str | None = None,
	reference_name: str | None = None,
	prompt_version: str | None = None,
	purpose: str | None = None,
	user: str | None = None,
	provider: str | None = None,
	flow_seq: int | None = None,
	subagent_id: str | None = None,
	api_key: str | None = None,
):
	"""Write one AI Call and return it. `cost` is the provider's cost; when it is None the
	cost comes from AI Model Price, then LiteLLM's price table, else stays empty."""
	if source not in SOURCES:
		frappe.throw(_("Unknown AI Call source {0}.").format(source))
	tokens = {
		"input_tokens": int(input_tokens or 0),
		"output_tokens": int(output_tokens or 0),
		"cache_read_tokens": int(cache_read_tokens or 0),
		"cache_write_tokens": int(cache_write_tokens or 0),
	}
	cost, cost_source = price_call(model, tokens, cost)
	context = current_context() or {}
	api_key = api_key or context.get("api_key")
	if api_key:
		engine = "api"  # spend of the public API is its own engine, with the key on the row
	doc = frappe.get_doc(
		{
			"doctype": "AI Call",
			"source": source,
			"status": status,
			"error": (error or "")[:2000] or None,
			"model": model,
			"provider": provider or _provider_of(model),
			"purpose": purpose or "main",
			"engine": engine,
			"agent": agent,
			"user": user or frappe.session.user,
			"call_date": nowdate(),
			**tokens,
			"total_tokens": sum(tokens.values()),
			"cost": cost,
			"cost_source": cost_source,
			"latency_ms": latency_ms,
			"prompt_version": prompt_version,
			"flow_run": flow_run or context.get("flow_run"),
			"flow_session": flow_session,
			"flow_seq": flow_seq,
			"subagent_id": subagent_id,
			"api_key": api_key,
			"workflow_run": workflow_run or context.get("workflow_run"),
			"reference_doctype": reference_doctype,
			"reference_name": reference_name,
		}
	)
	doc.flags.ignore_links = True  # a deleted agent or record must not lose the spend
	doc.insert(ignore_permissions=True)
	return doc


def _provider_of(model: str | None) -> str | None:
	if not model:
		return None
	return model.split("/", 1)[0] if "/" in model else None


def price_call(model: str | None, tokens: dict[str, int], cost: float | None) -> tuple[float | None, str]:
	"""(cost, cost_source) for one call. Never a made-up 0: an unknown price stays None."""
	# a provider that does not know the model reports 0 for real tokens: that is no price, not free
	if cost is not None and (flt(cost) > 0 or not any(tokens.values())):
		return flt(cost, 9), "Provider"
	if not model:
		return None, "Unknown"
	if price := _custom_price(model):
		return _apply(price, tokens), "Custom price"
	if price := _litellm_price(model):
		return _apply(price, tokens), "LiteLLM table"
	return None, "Unknown"


def _apply(price: dict[str, float], tokens: dict[str, int]) -> float:
	total = sum(flt(price.get(key)) * tokens.get(key, 0) for key in tokens)
	return flt(total / MILLION, 9)


def _custom_price(model: str) -> dict[str, float] | None:
	row = frappe.db.get_value(
		"AI Model Price",
		{"model": ("in", _model_names(model)), "valid_from": ("<=", nowdate())},
		["input_per_million", "output_per_million", "cache_read_per_million", "cache_write_per_million"],
		as_dict=True,
		order_by="valid_from desc",
	)
	if not row:
		return None
	return {
		"input_tokens": row.input_per_million,
		"output_tokens": row.output_per_million,
		# a cache price left empty falls back to the input price
		"cache_read_tokens": row.cache_read_per_million or row.input_per_million,
		"cache_write_tokens": row.cache_write_per_million or row.input_per_million,
	}


def _litellm_price(model: str) -> dict[str, float] | None:
	try:
		import litellm
	except ImportError:
		return None
	for name in _model_names(model):
		info = litellm.model_cost.get(name)
		if not info or not info.get("input_cost_per_token"):
			continue
		per_token_input = info.get("input_cost_per_token") or 0
		return {
			"input_tokens": per_token_input * MILLION,
			"output_tokens": (info.get("output_cost_per_token") or 0) * MILLION,
			"cache_read_tokens": (info.get("cache_read_input_token_cost") or per_token_input) * MILLION,
			"cache_write_tokens": (info.get("cache_creation_input_token_cost") or per_token_input) * MILLION,
		}
	return None


def _model_names(model: str) -> list[str]:
	"""`openrouter/anthropic/claude-x` is also priced as `anthropic/claude-x` and `claude-x`."""
	names = [model]
	rest = model
	while "/" in rest:
		rest = rest.split("/", 1)[1]
		names.append(rest)
	return names


# --- budgets -----------------------------------------------------------------


def check_budget(*, engine: str | None = None, agent: str | None = None, user: str | None = None) -> None:
	"""Raise BudgetExceeded when the kill switch is on or a Stop budget in scope is used up.
	Warn budgets past their warn percent notify once a day."""
	if kill_switch_on():
		reason = frappe.db.get_single_value(SETTINGS, "kill_reason", cache=False)
		frappe.throw(
			_("AI calls are stopped on this site.") + (f" {reason}" if reason else ""),
			exc=BudgetExceeded,
			title=_("AI Stopped"),
		)
	for budget in budgets_in_scope(engine=engine, agent=agent, user=user):
		state = budget_state(budget)
		if state["over"] and budget.action == "Stop":
			frappe.throw(
				_("AI budget {0} ({1} {2}) is used up for this month.").format(
					budget.name, budget.scope, budget.target or ""
				),
				exc=BudgetExceeded,
				title=_("AI Budget Used Up"),
			)
		if state["warn"]:
			_warn_once(budget, state)


def kill_switch_on() -> bool:
	return bool(frappe.db.get_single_value(SETTINGS, "kill_switch", cache=False))


def budgets_in_scope(*, engine=None, agent=None, user=None) -> list:
	targets = {"Site": None, "Engine": engine, "Agent": agent, "User": user}
	budgets = frappe.get_all(
		"AI Budget",
		filters={"enabled": 1},
		fields=["name", "scope", "target", "limit_cost", "limit_tokens", "warn_at_percent", "action", "notify_user", "last_warned_on", "owner"],
	)
	return [
		budget
		for budget in budgets
		if budget.scope == "Site" or (targets.get(budget.scope) and budget.target == targets[budget.scope])
	]


def budget_state(budget) -> dict[str, Any]:
	"""This month's spend in the budget's scope and whether it is over or past warn."""
	filters: dict[str, Any] = {"call_date": (">=", get_first_day(nowdate()))}
	if budget.scope != "Site":
		filters[budget.scope.lower()] = budget.target
	cost, tokens = _spent(filters)
	ratios = []
	if flt(budget.limit_cost) > 0:
		ratios.append(cost / flt(budget.limit_cost))
	if int(budget.limit_tokens or 0) > 0:
		ratios.append(tokens / int(budget.limit_tokens))
	used = max(ratios) if ratios else 0
	return {
		"cost": cost,
		"tokens": tokens,
		"used": used,
		"over": used >= 1,
		"warn": bool(ratios) and used * 100 >= flt(budget.warn_at_percent or 100),
	}


def _spent(filters: dict[str, Any]) -> tuple[float, int]:
	from frappe.query_builder.functions import Sum

	call = frappe.qb.DocType("AI Call")
	query = frappe.qb.from_(call).select(Sum(call.cost), Sum(call.total_tokens))
	for field, value in filters.items():
		if isinstance(value, tuple):
			query = query.where(call[field] >= value[1])
		else:
			query = query.where(call[field] == value)
	cost, tokens = query.run()[0]
	return flt(cost), int(tokens or 0)


def _warn_once(budget, state: dict[str, Any]) -> None:
	if budget.last_warned_on and getdate(budget.last_warned_on) == getdate(nowdate()):
		return
	frappe.db.set_value("AI Budget", budget.name, "last_warned_on", nowdate(), update_modified=False)
	notify(
		budget.notify_user or budget.owner,
		_("AI budget {0} is at {1}% for this month.").format(budget.name, int(state["used"] * 100)),
		budget.name,
	)


def notify(user: str, subject: str, budget: str) -> None:
	frappe.get_doc(
		{
			"doctype": "Notification Log",
			"for_user": user,
			"type": "Alert",
			"subject": subject,
			"document_type": "AI Budget",
			"document_name": budget,
		}
	).insert(ignore_permissions=True)


def stop_agent_if_over(agent: str | None) -> bool:
	"""After spend is logged: when an agent's Stop budget is used up, switch off its Flow
	Triggers and Agent Automations and tell the budget's user. Returns whether it stopped."""
	if not agent:
		return False
	for budget in budgets_in_scope(agent=agent):
		if budget.scope != "Agent" or budget.action != "Stop" or not budget_state(budget)["over"]:
			continue
		from finbyzai.hub import flow_bridge

		flow_bridge.disable_agent_triggers(agent)
		# Agent Automation (subtask 6) has no switch of its own yet: its workflow runs it.
		# Stopping its workflow is for subtask 6; until then only Flow Triggers stop here.
		if frappe.db.exists("DocType", "Agent Automation") and frappe.get_meta("Agent Automation").has_field("enabled"):
			for name in frappe.get_all("Agent Automation", filters={"agent": agent, "enabled": 1}, pluck="name"):
				frappe.db.set_value("Agent Automation", name, "enabled", 0)
		frappe.db.set_value("AI Budget", budget.name, "last_stopped_on", nowdate(), update_modified=False)
		notify(
			budget.notify_user or budget.owner,
			_("AI budget {0} is used up. Triggers of agent {1} are switched off.").format(budget.name, agent),
			budget.name,
		)
		return True
	return False


# --- audit link ----------------------------------------------------------------


@contextmanager
def ai_context(
	*,
	ai_call: str | None = None,
	flow_run: str | None = None,
	workflow_run: str | None = None,
	channel_conversation: str | None = None,
	api_key: str | None = None,
) -> Iterator[dict[str, str]]:
	"""Records created or changed inside get `ai_source` (when their DocType has the field),
	and AI Calls logged inside link to the run. Contexts nest; the innermost wins, except that
	a channel conversation carries into the contexts inside it."""
	context = {
		key: value
		for key, value in {
			"ai_call": ai_call,
			"flow_run": flow_run,
			"workflow_run": workflow_run,
			"channel_conversation": channel_conversation,
			"api_key": api_key,
		}.items()
		if value
	}
	stack = getattr(frappe.local, CONTEXT_KEY, None)
	if stack is None:
		stack = []
		setattr(frappe.local, CONTEXT_KEY, stack)
	for inherited in ("channel_conversation", "api_key"):
		if stack and inherited not in context and stack[-1].get(inherited):
			context[inherited] = stack[-1][inherited]
	stack.append(context)
	try:
		yield context
	finally:
		stack.pop()


def current_context() -> dict[str, str] | None:
	stack = getattr(frappe.local, CONTEXT_KEY, None)
	return stack[-1] if stack else None


def stamp_ai_source(doc, method: str | None = None) -> None:
	"""doc_events "*" before_insert / before_save. No query unless a context is active."""
	context = current_context()
	if not context or doc.doctype == "AI Call":
		return
	if not doc.meta.has_field(AI_SOURCE_FIELD):
		return
	doc.set(AI_SOURCE_FIELD, source_label(context))


def source_label(context: dict[str, str]) -> str:
	conversation = context.get("channel_conversation")
	suffix = f" | Channel Conversation: {conversation}" if conversation else ""
	for key, label in (("flow_run", "Flow Run"), ("workflow_run", "Workflow Run"), ("ai_call", "AI Call")):
		if context.get(key):
			return f"{label}: {context[key]}{suffix}"
	return suffix.removeprefix(" | ")


def sync_audit_fields() -> None:
	"""Add the read-only `ai_source` field to the DocTypes listed in hub settings."""
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	doctypes = [row.document_type for row in frappe.get_single(SETTINGS).audit_doctypes]
	field = {
		"fieldname": AI_SOURCE_FIELD,
		"label": "AI Source",
		"fieldtype": "Data",
		"read_only": 1,
		"no_copy": 1,
		"description": "The AI run that last created or changed this record.",
	}
	create_custom_fields({doctype: [dict(field)] for doctype in doctypes}, update=True)
