"""Server side of FinByzAI Studio (TASK41816). Studio calls only whitelisted methods; they are
re-exported from `finbyzai.hub.api`, so the paths are `finbyzai.hub.api.<name>`.

Reads use frappe.get_list (the user's own permissions). A write checks permission first. No
key or secret is ever returned: a key field is write-only and only its presence is reported.
"""

from __future__ import annotations

import json
from typing import Any

import frappe
from frappe import _
from finbyzai.permission_messages import check_doc_permission, require_list_permission
from frappe.utils import flt, get_first_day, getdate, nowdate

LIMIT = 200
SOURCE_LIMIT = 2000  # a website base has a source per page; the page itself shows them in steps
# Apps that read a Flow knowledge base outside an agent or AI Function (a chatbot, a search box) list
# themselves here: a function that returns [{knowledge_base, title, kind, enabled, old_agent}].
KNOWLEDGE_USERS_HOOK = "finbyzai_knowledge_users"
# Doctypes that link an AI Agent as a record of what ran, not as a setting that chooses it.
AGENT_HISTORY_DOCTYPES = ("AI Conversation", "Automation AI Profile Version", "Invoice Bot Request")
LOCKED_FIELDS = {"enabled", "model"}  # a code-declared agent may change only these, as Flow intends


def hub_user() -> None:
	from finbyzai.hub.api import require_hub_user

	require_hub_user()


def _values(values: str | dict | None) -> dict:
	if isinstance(values, str):
		values = json.loads(values or "{}")
	if not isinstance(values, dict):
		frappe.throw(_("Values must be an object."), frappe.ValidationError)
	return values


def _month_start():
	return get_first_day(getdate(nowdate()))


# --- home ------------------------------------------------------------------------------


def _setup_progress() -> dict:
	"""How far the site is with the first steps on Studio Home. Counts only, nothing private."""
	users = frappe.db.sql(
		"""select count(distinct parent) from `tabHas Role`
		where parenttype = 'User' and role in ('FinByzAI User', 'FinByzAI Manager')"""
	)[0][0]
	return {
		"users": users,
		"providers": frappe.db.count("Flow Provider", {"enabled": 1}),
		"models": frappe.db.count("Flow Model", {"enabled": 1}),
		"agents": frappe.db.count("Flow Agent", {"enabled": 1}),
		"knowledge": frappe.db.count("Flow Knowledge Base"),
		"budgets": frappe.db.count("AI Budget"),
		"settings_saved": bool(frappe.db.sql("select 1 from `tabSingles` where doctype = 'FinByzAI Hub Settings' limit 1")),
	}


@frappe.whitelist(methods=["GET"])
def studio_home() -> dict:
	"""Numbers for the Home page. A number the user may not read is left out as None."""
	hub_user()
	today, month = nowdate(), _month_start()

	def spend(since) -> float | None:
		if not frappe.has_permission("AI Call", "read"):
			return None
		return flt(
			frappe.db.sql("select sum(cost) from `tabAI Call` where call_date >= %s", since)[0][0], 6
		)

	runs = None
	if frappe.has_permission("Flow Run", "read"):
		runs = {
			"today": frappe.db.count("Flow Run", {"creation": (">=", today)}),
			"failed_today": frappe.db.count("Flow Run", {"creation": (">=", today), "status": ("in", ["Failed", "Denied"])}),
			"waiting_approval": frappe.db.count("Flow Run", {"status": "Paused"}),
		}
	top = []
	if frappe.has_permission("AI Call", "read"):
		top = frappe.db.sql(
			"""select agent, sum(cost) as cost, count(*) as calls from `tabAI Call`
			where call_date >= %s and agent is not null and agent != ''
			group by agent order by cost desc limit 5""",
			month,
			as_dict=True,
		)
	from finbyzai.hub import engines

	return {
		"setup": _setup_progress(),
		"spend_today": spend(today),
		"spend_month": spend(month),
		"runs": runs,
		"agents": _agent_counts(),
		"top_agents": top,
		"engines": [
			{"app": e.get("app"), "title": e.get("title"), "status": e.get("status"), "enabled": e.get("enabled")}
			for e in engines.list_engines()
		],
	}


# --- agents ----------------------------------------------------------------------------


def _old_agents() -> list[dict]:
	"""The old AI Agent records. A row with ai_function or flow_agent only points to where it moved."""
	if not frappe.db.exists("DocType", "AI Agent"):
		return []
	return frappe.get_all("AI Agent", filters={"disabled": 0}, fields=["name", "ai_function", "flow_agent", "llm", "knowledge_base"], order_by="name")


def _agent_counts() -> dict:
	"""The same agents the Agents page lists, by type. A pointer is not counted twice."""
	counts = {
		"chat": frappe.db.count("Flow Agent"),
		"task": frappe.db.count("AI Function"),
		"old": sum(1 for a in _old_agents() if not a.ai_function and not a.flow_agent),
	}
	return {**counts, "total": sum(counts.values())}


def _agent_settings() -> dict[str, list[str]]:
	"""Old agent name to the settings pages that choose it, read from every Link field to AI Agent."""
	fields = frappe.get_all("DocField", filters={"fieldtype": "Link", "options": "AI Agent", "parent": ("not in", AGENT_HISTORY_DOCTYPES)}, fields=["parent as dt", "fieldname"])
	fields += frappe.get_all("Custom Field", filters={"fieldtype": "Link", "options": "AI Agent", "dt": ("not in", AGENT_HISTORY_DOCTYPES)}, fields=["dt", "fieldname"])
	users: dict[str, set[str]] = {}
	for field in fields:
		if frappe.get_meta(field.dt).issingle:
			names = [frappe.db.get_single_value(field.dt, field.fieldname)]
		elif frappe.db.table_exists(field.dt) and frappe.db.has_column(field.dt, field.fieldname):
			names = frappe.get_all(field.dt, filters={field.fieldname: ("is", "set")}, pluck=field.fieldname, distinct=True, order_by=None)
		else:
			continue
		for name in names:
			if name:
				users.setdefault(name, set()).add(field.dt)
	return {name: sorted(doctypes) for name, doctypes in users.items()}


@frappe.whitelist(methods=["GET"])
def list_agents(search: str | None = None, engine: str | None = None, status: str | None = None) -> list[dict]:
	"""Cards: title, engine, model, status, runs, cost this month, last run, badges."""
	hub_user()
	filters: dict[str, Any] = {}
	if engine:
		filters["app"] = engine
	if status in ("Enabled", "Disabled"):
		filters["enabled"] = 1 if status == "Enabled" else 0
	or_filters = {"title": ("like", f"%{search}%"), "name": ("like", f"%{search}%")} if search else None
	require_list_permission("Flow Agent")
	agents = frappe.get_list(
		"Flow Agent",
		filters=filters,
		or_filters=or_filters,
		fields=["name", "title", "app", "model", "enabled", "is_system_generated", "public", "modified"],
		order_by="modified desc",
		limit=LIMIT,
	)
	names = [a.name for a in agents]
	if not names:
		return []
	cost, last = _agent_usage(names)
	runs = _agent_runs(names)
	profiles = {
		p.agent: p
		for p in frappe.get_all("AI Agent Profile", filters={"agent": ("in", names)}, fields=["agent", "grounding_mode", "widget_enabled"])
	}
	automations: dict[str, int] = {}
	for row in frappe.get_all("Agent Automation", filters={"agent": ("in", names)}, fields=["agent"]):
		automations[row.agent] = automations.get(row.agent, 0) + 1
	for agent in agents:
		profile = profiles.get(agent.name)
		agent.update(
			runs=runs.get(agent.name, 0),
			cost_month=cost.get(agent.name, 0),
			last_run=last.get(agent.name),
			grounding=profile.grounding_mode if profile else "Off",
			badges=[
				"Chat",
				*(["Public"] if agent.public or (profile and profile.widget_enabled) else []),
				*([f"Automations {automations[agent.name]}"] if automations.get(agent.name) else []),
			],
			locked=bool(agent.is_system_generated),
		)
	return agents


@frappe.whitelist(methods=["GET"])
def list_functions() -> dict:
	"""The one-shot agents (AI Functions) with this month's use, and the old AI Agents not moved yet."""
	hub_user()
	require_list_permission("AI Function")
	functions = frappe.get_list("AI Function", fields=["name", "kind", "engine", "model", "prompt", "enabled", "description"], order_by="name", limit=1000)
	usage: dict[str, Any] = {}
	if frappe.has_permission("AI Call", "read"):
		for row in frappe.db.sql(
			"""select version.prompt, count(*) as runs, sum(ai_call.cost) as cost, max(ai_call.creation) as last
			from `tabAI Call` ai_call join `tabAI Prompt Version` version on version.name = ai_call.prompt_version
			where ai_call.call_date >= %s group by version.prompt""",
			_month_start(),
			as_dict=True,
		):
			usage[row.prompt] = row
	# the names people knew these by, before they moved to AI Functions
	old_names: dict[str, list[str]] = {}
	old_agents: list[dict] = []
	for row in _old_agents():
		if row.ai_function:
			old_names.setdefault(row.ai_function, []).append(row.name)
		elif not row.flow_agent:
			old_agents.append(row)
	users = _agent_settings()
	for row in _app_knowledge_users():
		if row.get("old_agent"):
			users.setdefault(row["old_agent"], []).append(": ".join(v for v in (row.get("kind"), row.get("title")) if v))
	for function in functions:
		used = usage.get(function.prompt) or {}
		function.update(runs=used.get("runs") or 0, cost_month=flt(used.get("cost")), last_run=used.get("last"), old_names=old_names.get(function.name, []))
		function["used_by"] = sorted({page for old in function.old_names for page in users.get(old, [])})
	return {
		"functions": sorted(functions, key=lambda f: (-f.runs, f.name)),
		"old_agents": [{"name": a.name, "model": a.llm, "knowledge_base": a.knowledge_base, "used_by": users.get(a.name, [])} for a in old_agents],
	}


def _agent_usage(names: list[str]) -> tuple[dict, dict]:
	if not frappe.has_permission("AI Call", "read"):
		return {}, {}
	rows = frappe.db.sql(
		"""select agent, sum(cost) as cost, max(creation) as last from `tabAI Call`
		where agent in %(names)s and call_date >= %(since)s group by agent""",
		{"names": names, "since": _month_start()},
		as_dict=True,
	)
	return {r.agent: flt(r.cost, 6) for r in rows}, {r.agent: r["last"] for r in rows}


def _agent_runs(names: list[str]) -> dict:
	if not frappe.has_permission("Flow Run", "read"):
		return {}
	rows = frappe.db.sql(
		"""select s.agent as agent, count(r.name) as runs from `tabFlow Run` r
		join `tabFlow Session` s on s.name = r.session
		where s.agent in %(names)s and r.creation >= %(since)s group by s.agent""",
		{"names": names, "since": _month_start()},
		as_dict=True,
	)
	return {r.agent: r.runs for r in rows}


@frappe.whitelist(methods=["GET"])
def get_agent(name: str) -> dict:
	"""One agent for the editor: Flow Agent, its profile, budget, tools, skills, knowledge, automations."""
	hub_user()
	agent = frappe.get_doc("Flow Agent", name)
	check_doc_permission(agent, "read")
	profile = frappe.db.get_value(
		"AI Agent Profile", {"agent": name}, ["name", "engine", "owner_user", "grounding_mode", "channels_allowed", "notes", "widget_enabled"], as_dict=True
	)
	budget = frappe.db.get_value(
		"AI Budget",
		{"scope": "Agent", "target": name},
		["name", "enabled", "limit_cost", "limit_tokens", "warn_at_percent", "action"],
		as_dict=True,
	)
	tools = [{"name": row.tool, **_tool_flags(row.tool)} for row in agent.tools]
	return {
		"name": agent.name,
		"title": agent.title,
		"description": agent.description,
		"enabled": agent.enabled,
		"locked": bool(agent.is_system_generated),
		"app": agent.app,
		"model": agent.model,
		"max_iterations": agent.max_iterations,
		"token_budget": agent.token_budget,
		"instructions": agent.instructions,
		"public": agent.public,
		"roles": [row.role for row in agent.roles],
		"skills": [row.skill for row in agent.skills],
		"knowledge_bases": [row.knowledge_base for row in agent.knowledge_bases],
		"tools": tools,
		"profile": profile or {"grounding_mode": "Off"},
		"budget": budget,
		"automations": frappe.get_list("Agent Automation", filters={"agent": name}, fields=["name", "title", "enabled", "status"], limit=50),
		"can_write": bool(agent.has_permission("write")),
	}


def _tool_flags(tool: str) -> dict:
	row = frappe.db.get_value("Flow Tool", tool, ["requires_confirmation", "description", "is_system_generated"], as_dict=True)
	return {
		"requires_confirmation": bool(row and row.requires_confirmation),
		"description": (row.description if row else "") or "",
	}


@frappe.whitelist(methods=["POST"])
def save_agent(values: str | dict, name: str | None = None) -> dict:
	"""Create or update an agent. Flow Agent, AI Agent Profile and the agent's AI Budget are saved in
	the one request, so they commit together or not at all. A code-declared agent accepts only
	`enabled` and `model`."""
	hub_user()
	data = _values(values)
	if name:
		agent = frappe.get_doc("Flow Agent", name)
		check_doc_permission(agent, "write")
		if agent.is_system_generated:
			extra = set(data) - LOCKED_FIELDS
			if extra:
				frappe.throw(_("{0} is declared in code. You can only change {1}.").format(name, ", ".join(sorted(LOCKED_FIELDS))), frappe.PermissionError)
	else:
		if not data.get("title"):
			frappe.throw(_("An agent needs a title."), frappe.ValidationError)
		agent = frappe.new_doc("Flow Agent")
		check_doc_permission(agent, "create")
	for field in ("title", "description", "enabled", "model", "max_iterations", "token_budget", "instructions", "public"):
		if field in data:
			agent.set(field, data[field])
	if "roles" in data:
		agent.set("roles", [{"role": r} for r in data["roles"]])
	for key, table, link in (("tools", "tools", "tool"), ("skills", "skills", "skill"), ("knowledge_bases", "knowledge_bases", "knowledge_base")):
		if key in data:
			agent.set(table, [{link: value} for value in dict.fromkeys(data[key])])
	agent.save() if name else agent.insert()
	if not agent.is_system_generated:
		_save_profile(agent.name, data)
		_save_budget(agent.name, data.get("budget"))
	return get_agent(agent.name)


def _save_profile(agent: str, data: dict) -> None:
	fields = {k: data[k] for k in ("grounding_mode", "owner_user", "notes") if k in data}
	fields.update({k: v for k, v in (data.get("profile") or {}).items() if k in ("grounding_mode", "owner_user", "notes")})
	existing = frappe.db.get_value("AI Agent Profile", {"agent": agent})
	if not existing and not fields:
		return
	doc = frappe.get_doc("AI Agent Profile", existing) if existing else frappe.new_doc("AI Agent Profile")
	doc.agent = agent
	doc.update(fields)
	doc.save(ignore_permissions=not existing) if existing else doc.insert(ignore_permissions=True)


def _save_budget(agent: str, budget: dict | None) -> None:
	if budget is None:
		return
	existing = frappe.db.get_value("AI Budget", {"scope": "Agent", "target": agent})
	if not (budget.get("limit_cost") or budget.get("limit_tokens")):
		if existing:
			frappe.delete_doc("AI Budget", existing, ignore_permissions=True)
		return
	doc = frappe.get_doc("AI Budget", existing) if existing else frappe.new_doc("AI Budget")
	doc.update({"scope": "Agent", "target": agent, "period": "Month", "enabled": 1, "action": budget.get("action") or "Stop"})
	for field in ("limit_cost", "limit_tokens", "warn_at_percent"):
		if field in budget:
			doc.set(field, budget[field])
	doc.save(ignore_permissions=True)


@frappe.whitelist(methods=["POST"])
def open_chat(agent: str) -> dict:
	"""Start a Flow chat session with `agent` and return the address of Flow's own chat page."""
	hub_user()
	frappe.get_doc("Flow Agent", agent).check_permission("read")
	from finbyzai.hub import flow_bridge

	session = flow_bridge.new_chat_session(agent)
	return {"session": session, "url": f"/flow/s/{session}"}


# --- models ----------------------------------------------------------------------------


@frappe.whitelist(methods=["GET"])
def list_models() -> dict:
	hub_user()
	require_list_permission("Flow Provider")
	require_list_permission("Flow Model")
	providers = frappe.get_list("Flow Provider", fields=["name", "provider", "enabled", "base_url"], limit=LIMIT)
	for provider in providers:
		provider["has_key"] = bool(_has_password("Flow Provider", provider.name, "api_key"))
	models = frappe.get_list(
		"Flow Model",
		fields=["name", "title", "enabled", "embedding", "provider", "model_id", "context_window", "base_url"],
		limit=LIMIT,
	)
	for model in models:
		model["has_key"] = bool(_has_password("Flow Model", model.name, "api_key"))
	return {"providers": providers, "models": models}


def _has_password(doctype: str, name: str, field: str) -> bool:
	from frappe.utils.password import get_decrypted_password

	return bool(get_decrypted_password(doctype, name, field, raise_exception=False))


@frappe.whitelist(methods=["POST"])
def save_model(values: str | dict, name: str | None = None) -> dict:
	"""Create or update a Flow Model. `api_key` is write-only: an empty value keeps the saved key."""
	hub_user()
	return _save_with_key("Flow Model", name, _values(values), ("title", "enabled", "embedding", "provider", "model_id", "context_window", "base_url"))


@frappe.whitelist(methods=["POST"])
def save_provider(values: str | dict, name: str | None = None) -> dict:
	"""Create or update a Flow Provider. `api_key` is write-only."""
	hub_user()
	return _save_with_key("Flow Provider", name, _values(values), ("provider", "enabled", "base_url"))


def _save_with_key(doctype: str, name: str | None, data: dict, fields: tuple[str, ...]) -> dict:
	if name:
		doc = frappe.get_doc(doctype, name)
		check_doc_permission(doc, "write")
	else:
		doc = frappe.new_doc(doctype)
		check_doc_permission(doc, "create")
	for field in fields:
		if field in data:
			doc.set(field, data[field])
	if data.get("api_key"):
		doc.api_key = data["api_key"]
	doc.save() if name else doc.insert()
	return {"name": doc.name, "has_key": _has_password(doctype, doc.name, "api_key")}


@frappe.whitelist(methods=["POST"])
def test_model(model: str) -> dict:
	"""One tiny call to the model. It is logged in the ledger like every other call."""
	import time

	hub_user()
	frappe.get_doc("Flow Model", model).check_permission("write")
	from finbyzai.hub import flow_bridge, ledger

	ledger.check_budget(engine="finbyzai", user=frappe.session.user)
	import litellm

	kwargs = flow_bridge.litellm_kwargs(model)
	started = time.monotonic()
	try:
		response = litellm.completion(**kwargs, messages=[{"role": "user", "content": "Reply with the word OK."}], max_tokens=16, drop_params=True)
	except Exception as exc:
		ledger.log_call(source="Other", model=kwargs.get("model"), engine="finbyzai", status="Failed", error=str(exc), purpose="main")
		return {"ok": False, "error": str(exc)[:300]}
	usage = getattr(response, "usage", None)
	ledger.log_call(
		source="Other",
		model=kwargs.get("model"),
		engine="finbyzai",
		input_tokens=getattr(usage, "prompt_tokens", 0),
		output_tokens=getattr(usage, "completion_tokens", 0),
		latency_ms=int((time.monotonic() - started) * 1000),
		purpose="main",
	)
	return {"ok": True, "reply": (response.choices[0].message.content or "")[:200], "latency_ms": int((time.monotonic() - started) * 1000)}


# --- knowledge -------------------------------------------------------------------------


@frappe.whitelist(methods=["GET"])
def list_knowledge_bases() -> list[dict]:
	hub_user()
	require_list_permission("Flow Knowledge Base")
	bases = frappe.get_list("Flow Knowledge Base", fields=["name", "title", "enabled", "description", "is_system_generated"], limit=LIMIT)
	users = _knowledge_users()
	for base in bases:
		sources = frappe.get_all("Flow Knowledge Source", filters={"knowledge_base": base.name}, fields=["status", "chunk_count"])
		base.update(
			sources=len(sources),
			chunks=sum(s.chunk_count or 0 for s in sources),
			failed=sum(1 for s in sources if s.status == "Failed"),
			pending=sum(1 for s in sources if s.status in ("Pending", "Processing")),
			used_by=users.get(base.name, []),
		)
	return sorted(bases, key=lambda b: (-b.sources, b.title or b.name))


def _app_knowledge_users() -> list[dict]:
	"""What the hook's functions return. An app that fails here must not break Studio."""
	rows: list[dict] = []
	for path in frappe.get_hooks(KNOWLEDGE_USERS_HOOK):
		try:
			rows.extend(frappe.get_attr(path)() or [])
		except Exception:
			frappe.log_error(title=f"Knowledge users of {path} could not be read")
	return rows


def _knowledge_users() -> dict[str, list[dict]]:
	"""Knowledge base to everything that reads it: Flow agents, AI Functions, and what apps list."""
	users: dict[str, list[dict]] = {}
	links = frappe.get_all("Flow Agent Knowledge Base", filters={"parenttype": "Flow Agent"}, fields=["parent", "knowledge_base"])
	agents = {a.name: a for a in frappe.get_all("Flow Agent", filters={"name": ("in", [r.parent for r in links])}, fields=["name", "title", "enabled"])} if links else {}
	for row in links:
		if agent := agents.get(row.parent):
			users.setdefault(row.knowledge_base, []).append({"kind": "Agent", "name": agent.name, "title": agent.title or agent.name, "enabled": agent.enabled})
	links = frappe.get_all("AI Function Knowledge Base", filters={"parenttype": "AI Function"}, fields=["parent", "knowledge_base"])
	functions = {f.name: f for f in frappe.get_all("AI Function", filters={"name": ("in", [r.parent for r in links])}, fields=["name", "enabled"])} if links else {}
	for row in links:
		if function := functions.get(row.parent):
			users.setdefault(row.knowledge_base, []).append({"kind": "AI Function", "name": function.name, "title": function.name, "enabled": function.enabled})
	for row in _app_knowledge_users():
		if row.get("knowledge_base"):
			title = row.get("title") or row.get("kind")
			users.setdefault(row["knowledge_base"], []).append({"kind": row.get("kind") or "App", "name": title, "title": title, "enabled": 1 if row.get("enabled", 1) else 0})
	for rows in users.values():
		rows.sort(key=lambda u: (-int(u["enabled"] or 0), u["kind"], u["title"]))
	return users


@frappe.whitelist(methods=["GET"])
def get_knowledge_base(name: str) -> dict:
	hub_user()
	doc = frappe.get_doc("Flow Knowledge Base", name)
	doc.check_permission("read")
	used_by = _knowledge_users().get(name, [])
	last_test = (
		frappe.get_all("Knowledge Test Run", filters={"knowledge_base": name, "status": "Done"}, fields=["passed", "total", "creation"], order_by="creation desc", limit=1)
		if frappe.has_permission("Knowledge Test Run", "read")
		else []
	)
	return {
		"name": name,
		"title": doc.title or name,
		"description": doc.description,
		"used_by": used_by,
		"last_test": last_test[0] if last_test else None,
		"can_delete": bool(doc.has_permission("delete") and not used_by and not frappe.db.exists("Flow Knowledge Source", {"knowledge_base": name})),
		"sources": frappe.get_list(
			"Flow Knowledge Source",
			filters={"knowledge_base": name},
			fields=["name", "title", "source_type", "status", "chunk_count", "url", "reference_doctype", "last_synced_at", "error_log"],
			order_by="creation desc",
			limit=SOURCE_LIMIT,
		),
		"sitemaps": frappe.get_list("Knowledge Sitemap", filters={"knowledge_base": name}, fields=["name", "sitemap_url", "status", "page_count", "last_synced_on"], limit=50),
		"agents": [r.parent for r in frappe.get_all("Flow Agent Knowledge Base", filters={"knowledge_base": name, "parenttype": "Flow Agent"}, fields=["parent"])],
	}


@frappe.whitelist(methods=["POST"])
def delete_knowledge_base(name: str) -> dict:
	"""Remove an empty knowledge base that nothing reads. One with sources or users is refused."""
	hub_user()
	doc = frappe.get_doc("Flow Knowledge Base", name)
	check_doc_permission(doc, "delete")
	if frappe.db.exists("Flow Knowledge Source", {"knowledge_base": name}):
		frappe.throw(_("{0} still has sources. Only an empty knowledge base can be removed here.").format(name), frappe.ValidationError)
	if users := _knowledge_users().get(name):
		frappe.throw(_("{0} is used by {1}.").format(name, ", ".join(u["title"] for u in users)), frappe.ValidationError)
	doc.delete()
	return {"deleted": name}


@frappe.whitelist(methods=["POST"])
def add_knowledge_source(knowledge_base: str, source_type: str, title: str, values: str | dict | None = None) -> str:
	"""Add a text, URL or DocType source (Flow queues the ingestion). Files go through Desk's upload, sitemaps and bulk through their own doctypes."""
	hub_user()
	frappe.get_doc("Flow Knowledge Base", knowledge_base).check_permission("write")
	if source_type not in ("Text", "File", "URL", "DocType"):
		frappe.throw(_("Choose Text, File, URL or DocType."), frappe.ValidationError)
	extra = {k: v for k, v in _values(values).items() if k in ("content", "file", "url", "reference_doctype", "filters", "content_fields", "auto_sync")}
	if source_type == "File" and extra.get("file"):
		check_doc_permission(frappe.get_doc("File", {"file_url": extra["file"]}), "read")
	if source_type == "DocType" and extra.get("reference_doctype"):
		require_list_permission(extra["reference_doctype"])
	from finbyzai.hub import flow_bridge

	return flow_bridge.add_source(knowledge_base, source_type, title, **extra)


@frappe.whitelist(methods=["GET"])
def list_chunks(source: str, limit: int = 20) -> list[dict]:
	hub_user()
	frappe.get_doc("Flow Knowledge Source", source).check_permission("read")
	return frappe.get_all(
		"Flow Knowledge Chunk",
		filters={"source": source},
		fields=["name", "chunk_index", "content"],
		order_by="chunk_index asc",
		limit=min(int(limit or 20), 100),
	)


# --- tools -----------------------------------------------------------------------------


@frappe.whitelist(methods=["GET"])
def list_tools() -> dict:
	"""Flow built-ins and app tools (grouped by app), and MCP tools, with the agents that use each."""
	hub_user()
	used: dict[str, list[str]] = {}
	for row in frappe.get_all("Flow Agent Tool", filters={"parenttype": "Flow Agent"}, fields=["parent", "tool"]):
		used.setdefault(row.tool, []).append(row.parent)
	require_list_permission("Flow Tool")
	tools = frappe.get_list(
		"Flow Tool",
		fields=["name", "title", "type", "enabled", "requires_confirmation", "description", "summary", "is_system_generated"],
		limit=1000,
	)
	groups: dict[str, list[dict]] = {}
	for tool in tools:
		tool["agents"] = used.get(tool.name, [])
		group = tool.name.split("/", 1)[0] if "/" in tool.name else "Flow built-in"
		groups.setdefault(group, []).append(tool)
	mcp = frappe.get_list(
		"MCP Server Tool",
		fields=["name", "parent", "tool_name", "enabled", "requires_approval", "flow_tool", "description"],
		parent_doctype="MCP Server",  # a child table: without it Frappe refuses everyone but Administrator
		limit=1000,
	) if frappe.has_permission("MCP Server", "read") else []
	for row in mcp:
		row["agents"] = used.get(row.flow_tool, []) if row.flow_tool else []
	return {"groups": [{"group": g, "tools": t} for g, t in sorted(groups.items())], "mcp": mcp}


@frappe.whitelist(methods=["POST"])
def set_tool_approval(tool: str, requires_confirmation: int) -> dict:
	"""Whether a tool asks for approval. A tool declared in code keeps its own setting."""
	hub_user()
	doc = frappe.get_doc("Flow Tool", tool)
	check_doc_permission(doc, "write")
	if doc.is_system_generated:
		frappe.throw(_("{0} is declared in code. Its approval setting is set there.").format(tool), frappe.PermissionError)
	doc.requires_confirmation = 1 if int(requires_confirmation) else 0
	doc.save()
	return {"name": tool, "requires_confirmation": doc.requires_confirmation}


# --- skills and prompts ----------------------------------------------------------------


@frappe.whitelist(methods=["GET"])
def list_skills() -> list[dict]:
	hub_user()
	require_list_permission("Flow Skill")
	return frappe.get_list(
		"Flow Skill",
		fields=["name", "title", "enabled", "is_global", "user_invocable", "is_system_generated", "app", "description"],
		order_by="title asc",
		limit=LIMIT,
	)


@frappe.whitelist(methods=["GET"])
def get_skill(name: str) -> dict:
	hub_user()
	doc = frappe.get_doc("Flow Skill", name)
	check_doc_permission(doc, "read")
	return {**{f: doc.get(f) for f in ("name", "title", "enabled", "is_global", "user_invocable", "description", "instructions", "app")}, "locked": bool(doc.is_system_generated), "can_write": bool(doc.has_permission("write"))}


@frappe.whitelist(methods=["POST"])
def save_skill(values: str | dict, name: str | None = None) -> dict:
	hub_user()
	data = _values(values)
	if name:
		doc = frappe.get_doc("Flow Skill", name)
		check_doc_permission(doc, "write")
		if doc.is_system_generated:
			frappe.throw(_("{0} is declared in code.").format(name), frappe.PermissionError)
	else:
		doc = frappe.new_doc("Flow Skill")
		check_doc_permission(doc, "create")
	for field in ("title", "enabled", "is_global", "user_invocable", "description", "instructions"):
		if field in data:
			doc.set(field, data[field])
	doc.save() if name else doc.insert()
	return get_skill(doc.name)


@frappe.whitelist(methods=["GET"])
def list_prompts() -> list[dict]:
	hub_user()
	prompts = frappe.get_list("AI Prompt", fields=["name", "prompt_name", "engine", "category", "published_version", "is_system_generated", "description"], order_by="prompt_name asc", limit=LIMIT)
	for prompt in prompts:
		prompt["versions"] = frappe.db.count("AI Prompt Version", {"prompt": prompt.name})
	return prompts


@frappe.whitelist(methods=["GET"])
def get_prompt(name: str) -> dict:
	hub_user()
	frappe.get_doc("AI Prompt", name).check_permission("read")
	return {
		"name": name,
		"versions": frappe.get_list(
			"AI Prompt Version",
			filters={"prompt": name},
			fields=["name", "version", "status", "published_by", "published_on", "variables", "system_text", "user_template"],
			order_by="version desc",
			limit=100,
		),
	}


@frappe.whitelist(methods=["POST"])
def save_prompt_draft(prompt: str, system_text: str, user_template: str) -> dict:
	"""A new Draft version. Nothing runs from a draft until it is published."""
	hub_user()
	frappe.get_doc("AI Prompt", prompt).check_permission("write")
	version = frappe.get_doc({"doctype": "AI Prompt Version", "prompt": prompt, "system_text": system_text, "user_template": user_template}).insert()
	return {"name": version.name, "version": version.version, "status": version.status}


@frappe.whitelist(methods=["POST"])
def publish_prompt_version(version: str) -> dict:
	hub_user()
	frappe.get_doc("AI Prompt Version", version).publish()
	return {"name": version, "status": frappe.db.get_value("AI Prompt Version", version, "status")}


# --- search ----------------------------------------------------------------------------


@frappe.whitelist(methods=["GET"])
def studio_search(query: str) -> list[dict]:
	"""Cmd K: agents, automations and workflows whose title matches."""
	hub_user()
	query = (query or "").strip()
	if len(query) < 3:
		return []
	text = f"%{query}%"
	found = []
	for doctype, title, route in (
		("Flow Agent", "title", "/ai/agents/{name}"),
		("Agent Automation", "title", "/ai/automations/{name}"),
		("Automation Workflow", "title", "/ai/workflows/{name}"),
	):
		if not frappe.db.exists("DocType", doctype) or not frappe.has_permission(doctype, "read"):
			continue
		for row in frappe.get_list(doctype, or_filters={title: ("like", text), "name": ("like", text)}, fields=["name", title], limit=8):
			found.append({"type": doctype, "name": row.name, "title": row.get(title) or row.name, "route": route.format(name=row.name)})
	return found
