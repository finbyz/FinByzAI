"""Engines: apps that install on top of FinByzAI (TASK41815).

An engine (content, WhatsApp, Telegram, mail ...) is a Frappe app that declares itself
with the `finbyzai_engines` hook and plugs in through the hooks below. This module is the
one place that reads them, app by app, so it can skip an engine that needs a newer hub or
that a manager switched off.

    finbyzai_engines           [{"title", "description", "icon", "settings_doctype",
                                 "requires_finbyzai", "version"}]  one entry, the app itself
    finbyzai_workflow_nodes    paths of functions returning workflow step definitions
    finbyzai_channel_adapters  [{"name", "title", "adapter"}]
    finbyzai_studio_pages      [{"route", "label", "module", "agent_tab", "roles"}]
    finbyzai_functions         paths of functions returning AI Function definitions
    finbyzai_prompts           paths of functions returning prompt definitions

Agents, tools and triggers use Flow's own hooks (`flow_agents`, `flow_tools`,
`flow_triggers`); Flow reads those, not this module, so the version check cannot hold
them back. The developer guide is docs/hub/engine-guide.md.

An app that does not declare `finbyzai_engines` (finbyzai itself, ai_crm ...) is always
on: its functions and prompts sync as before.
"""

from __future__ import annotations

import json
import re
from typing import Any

import frappe
from frappe import _
from frappe.utils import get_first_day, getdate, now_datetime
from finbyzai.permission_messages import require_permission

ENGINE_DOCTYPE = "FinByzAI Engine"
ENGINE_HOOK = "finbyzai_engines"
NODES_HOOK = "finbyzai_workflow_nodes"
ADAPTERS_HOOK = "finbyzai_channel_adapters"
PAGES_HOOK = "finbyzai_studio_pages"
APP_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
ROUTE = re.compile(r"^[a-z0-9][a-z0-9-]*(/[a-z0-9][a-z0-9-]*)*$")
# a service user never gets these; it would make the engine's runs all-powerful
FORBIDDEN_ROLES = {"Administrator", "System Manager"}
# every System User has these anyway
AUTOMATIC_ROLES = {"All", "Guest", "Desk User"}
SERVICE_DOMAIN = "engines.finbyzai.invalid"
NODE_KEYS = ("type", "label", "executor")


class EngineError(Exception):
	"""An engine declares a piece the hub cannot use."""


# --- versions -----------------------------------------------------------------------


def hub_version() -> str:
	import finbyzai

	return finbyzai.__version__


def version_problem(requires: str | None) -> str | None:
	"""Why this hub cannot run an engine that needs `requires`, such as ">=17.0,<18". None if it can."""
	if not requires:
		return None
	from packaging.specifiers import InvalidSpecifier, SpecifierSet
	from packaging.version import Version

	try:
		spec = SpecifierSet(requires)
	except InvalidSpecifier:
		return _("Its required FinByzAI version {0} is not a version range such as >=17.0.").format(requires)
	if Version(hub_version()) not in spec:
		return _("It needs FinByzAI {0}; this site has {1}. Update FinByzAI first.").format(requires, hub_version())
	return None


# --- reading the hooks ----------------------------------------------------------------


def declared() -> dict[str, dict[str, Any]]:
	"""{app: declaration} for every installed app that declares itself an engine."""
	cache = _local()
	if "declared" not in cache:
		engines = {}
		for app in frappe.get_installed_apps():
			entries = frappe.get_hooks(ENGINE_HOOK, app_name=app) or []
			if entries:
				entry = entries[0] if isinstance(entries[0], dict) else {}
				engines[app] = {**entry, "app": app}
		cache["declared"] = engines
	return cache["declared"]


def is_active(app: str) -> bool:
	"""False when `app` is an engine that needs a newer hub or that a manager switched off."""
	engine = declared().get(app)
	if engine is None:
		return True
	if version_problem(engine.get("requires_finbyzai")):
		return False
	return bool(_enabled_flags().get(app, 1))


def app_hooks(hook: str):
	"""(app, entry) for each entry of `hook` in the apps whose engines are active."""
	for app in frappe.get_installed_apps():
		if not is_active(app):
			continue
		for entry in frappe.get_hooks(hook, app_name=app) or []:
			yield app, entry


def workflow_nodes() -> list[dict[str, Any]]:
	"""Workflow step definitions of the active engines, for the workflow builder's catalog.
	A broken definition is logged and left out."""
	cache = _local()
	if "nodes" not in cache:
		nodes = []
		for app, path in app_hooks(NODES_HOOK):
			try:
				for node in _call(path):
					nodes.append(check_node(app, node))
			except Exception:
				frappe.log_error(title=f"Workflow steps of {app} skipped")
		cache["nodes"] = nodes
	return cache["nodes"]


def check_node(app: str, node: dict[str, Any]) -> dict[str, Any]:
	missing = [key for key in NODE_KEYS if not node.get(key)]
	if missing:
		raise EngineError(_("Workflow step {0} has no {1}.").format(node.get("type"), ", ".join(missing)))
	prefix = f"action.{app}."
	if not node["type"].startswith(prefix):
		raise EngineError(_("Workflow step {0} must be named {1}<name>.").format(node["type"], prefix))
	node = dict(node)
	node["engine"] = app
	node.setdefault("category", "Engines")
	node.setdefault("default_config", {})
	return node


def channel_adapters() -> dict[str, dict[str, Any]]:
	"""{name: adapter} of the active engines. The first app to claim a name keeps it."""
	adapters = {}
	for app, entry in app_hooks(ADAPTERS_HOOK):
		try:
			adapter = check_adapter(app, entry)
		except EngineError:
			frappe.log_error(title=f"Channel adapter of {app} skipped")
			continue
		adapters.setdefault(adapter["name"], adapter)
	return adapters


def check_adapter(app: str, entry: dict[str, Any]) -> dict[str, Any]:
	if not isinstance(entry, dict) or not entry.get("name") or not entry.get("adapter"):
		raise EngineError(_("A channel adapter needs a name and an adapter path."))
	return {"name": entry["name"], "title": entry.get("title") or entry["name"], "adapter": entry["adapter"], "engine": app}


def studio_pages(user: str | None = None) -> list[dict[str, Any]]:
	"""Studio pages of the active engines that `user` may open."""
	roles = set(frappe.get_roles(user or frappe.session.user))
	pages, routes = [], set()
	for app, entry in app_hooks(PAGES_HOOK):
		try:
			page = check_page(app, entry)
		except EngineError:
			frappe.log_error(title=f"Studio page of {app} skipped")
			continue
		if page["route"] in routes or (page["roles"] and not roles & set(page["roles"])):
			continue
		routes.add(page["route"])
		pages.append(page)
	return pages


def check_page(app: str, entry: dict[str, Any]) -> dict[str, Any]:
	if not isinstance(entry, dict) or not entry.get("route") or not entry.get("label") or not entry.get("module"):
		raise EngineError(_("A Studio page needs a route, a label and a module."))
	if not ROUTE.match(entry["route"]):
		raise EngineError(_("Studio route {0} may use only a-z, 0-9, - and /.").format(entry["route"]))
	if not entry["module"].startswith(f"/assets/{app}/"):
		raise EngineError(_("Studio page {0} must load its module from /assets/{1}/.").format(entry["route"], app))
	return {
		"route": entry["route"],
		"label": entry["label"],
		"module": entry["module"],
		"agent_tab": entry.get("agent_tab"),
		"roles": list(entry.get("roles") or []),
		"engine": app,
	}


# --- registry -------------------------------------------------------------------------


def sync() -> None:
	"""after_migrate: one FinByzAI Engine row for each engine app. Never raises, so a broken
	engine cannot stop a migrate."""
	_local().clear()
	engines = declared()
	for app, engine in engines.items():
		frappe.db.savepoint("finbyzai_engine_sync")
		try:
			_sync_one(app, engine)
		except Exception:
			frappe.db.rollback(save_point="finbyzai_engine_sync")
			frappe.log_error(title=f"FinByzAI Engine {app} not synced")
	for name in frappe.get_all(ENGINE_DOCTYPE, filters={"app": ("not in", list(engines) or [""])}, pluck="name"):
		frappe.delete_doc(ENGINE_DOCTYPE, name, ignore_permissions=True)
	refresh_spend()


def _sync_one(app: str, engine: dict[str, Any]) -> None:
	problem = version_problem(engine.get("requires_finbyzai"))
	errors, pieces = [], {}
	if not problem:
		pieces, errors = _pieces(app)
	settings = engine.get("settings_doctype")
	if settings and not frappe.db.exists("DocType", settings):
		errors.append(_("Settings DocType {0} does not exist.").format(settings))
		settings = None
	values = {
		"title": engine.get("title") or app,
		"version": engine.get("version") or _app_version(app),
		"description": engine.get("description"),
		"icon": engine.get("icon"),
		"settings_doctype": settings,
		"requires_finbyzai": engine.get("requires_finbyzai"),
		"status": "Needs newer hub" if problem else ("Error" if errors else "OK"),
		"last_error": problem or "\n".join(errors)[:2000] or None,
		"pieces": json.dumps(pieces, indent=1),
		"last_synced_on": now_datetime(),
		"service_user": frappe.db.exists("User", service_user_email(app)) or None,
	}
	if frappe.db.exists(ENGINE_DOCTYPE, app):
		doc = frappe.get_doc(ENGINE_DOCTYPE, app)
		doc.update(values)
	else:
		doc = frappe.get_doc({"doctype": ENGINE_DOCTYPE, "app": app, "enabled": 1, **values})
	doc.flags.from_sync = True
	doc.save(ignore_permissions=True)


def _pieces(app: str) -> tuple[dict[str, list], list[str]]:
	"""What `app` adds, and what is wrong with it."""
	pieces: dict[str, list] = {}
	errors: list[str] = []

	def collect(kind, hook, check, label):
		for path_or_entry in frappe.get_hooks(hook, app_name=app) or []:
			try:
				entries = _call(path_or_entry) if isinstance(path_or_entry, str) else [path_or_entry]
				for entry in entries:
					item = check(app, entry)
					pieces.setdefault(kind, []).append(label(item))
			except Exception as exc:
				errors.append(f"{hook}: {exc}")

	def check_executor(app, node):
		node = check_node(app, node)
		frappe.get_attr(node["executor"])
		return node

	collect("workflow_steps", NODES_HOOK, check_executor, lambda node: node["type"])
	collect("channel_adapters", ADAPTERS_HOOK, check_adapter, lambda adapter: adapter["name"])
	collect("studio_pages", PAGES_HOOK, check_page, lambda page: page["route"])
	collect("ai_functions", "finbyzai_functions", lambda _app, item: item, lambda item: item.get("name"))
	collect("prompts", "finbyzai_prompts", lambda _app, item: item, lambda item: item.get("name"))
	# what Flow synced from the app's flow_agents, flow_tools and flow_triggers
	for kind, doctype in (("flow_agents", "Flow Agent"), ("flow_tools", "Flow Tool"), ("flow_triggers", "Flow Trigger")):
		# Flow names them <app>/<name>; Flow Tool has no app field
		filters = {"name": ("like", f"{app}/%"), "is_system_generated": 1}
		names = frappe.get_all(doctype, filters=filters, pluck="name", order_by="name")
		if names:
			pieces[kind] = names
	return pieces, errors


def refresh_spend() -> None:
	"""Hourly: this month's model spend of each engine, from the AI Call ledger."""
	month_start = get_first_day(getdate())
	rows = frappe.get_all(
		"AI Call",
		filters={"call_date": (">=", month_start), "engine": ("is", "set")},
		fields=["engine", {"SUM": "cost", "as": "spend"}],
		group_by="engine",
	)
	spend = {row.engine: row.spend or 0 for row in rows}
	for name in frappe.get_all(ENGINE_DOCTYPE, pluck="name"):
		frappe.db.set_value(ENGINE_DOCTYPE, name, "spend_this_month", spend.get(name, 0), update_modified=False)


# --- service users --------------------------------------------------------------------


def service_user_email(engine: str) -> str:
	return f"{engine.replace('_', '-')}@{SERVICE_DOMAIN}"


def ensure_service_user(engine: str, roles: list[str] | tuple[str, ...]) -> str:
	"""The engine's own System User, with exactly `roles`, to use as run_as for its
	automations and Flow triggers. It cannot log in: it has no password, no API key, and
	logins are allowed only from an address no request comes from. Safe to call on every
	migrate; returns the user's email."""
	if not APP_NAME.match(engine or ""):
		frappe.throw(_("Engine {0} is not an app name.").format(engine))
	wanted = set(roles or []) - AUTOMATIC_ROLES
	if not wanted:
		frappe.throw(_("Give the service user at least one role."))
	if wanted & FORBIDDEN_ROLES:
		frappe.throw(_("A service user cannot have the role {0}.").format(", ".join(sorted(wanted & FORBIDDEN_ROLES))))
	missing = [role for role in wanted if not frappe.db.exists("Role", role)]
	if missing:
		frappe.throw(_("Roles {0} do not exist.").format(", ".join(sorted(missing))))
	email = service_user_email(engine)
	if frappe.db.exists("User", email):
		user = frappe.get_doc("User", email)
	else:
		user = frappe.new_doc("User")
		user.update({"email": email, "first_name": engine.replace("_", " ").title(), "last_name": "Engine"})
	user.update(
		{
			"enabled": 1,
			"user_type": "System User",
			"send_welcome_email": 0,
			"restrict_ip": "0.0.0.0",
			"bio": _("Service user of the {0} engine. It runs that engine's automations and cannot log in.").format(engine),
		}
	)
	if {row.role for row in user.roles} != wanted:
		user.set("roles", [{"role": role} for role in sorted(wanted)])
	user.flags.no_welcome_mail = True
	user.save(ignore_permissions=True)
	if frappe.db.exists(ENGINE_DOCTYPE, engine):
		frappe.db.set_value(ENGINE_DOCTYPE, engine, "service_user", email, update_modified=False)
	return email


# --- Studio ---------------------------------------------------------------------------


@frappe.whitelist(methods=["GET"])
def list_engines() -> list[dict[str, Any]]:
	"""Engines with their status and spend, and the Studio pages the user may open."""
	require_permission(ENGINE_DOCTYPE, "read")
	rows = frappe.get_list(
		ENGINE_DOCTYPE,
		fields=["app", "title", "version", "status", "enabled", "icon", "description", "settings_doctype", "spend_this_month", "last_error"],
		order_by="title asc",
	)
	pages: dict[str, list] = {}
	for page in studio_pages():
		pages.setdefault(page["engine"], []).append(page)
	for row in rows:
		row["studio_pages"] = pages.get(row.app, [])
	return rows


# --- helpers --------------------------------------------------------------------------


def _call(path: str) -> list:
	return list(frappe.get_attr(path)() or [])


def _app_version(app: str) -> str | None:
	try:
		return frappe.get_attr(f"{app}.__version__")
	except Exception:
		return None


def _enabled_flags() -> dict[str, int]:
	cache = _local()
	if "enabled" not in cache:
		# the table is missing until the first migrate after install
		cache["enabled"] = (
			dict(frappe.get_all(ENGINE_DOCTYPE, fields=["name", "enabled"], as_list=True))
			if frappe.db.table_exists(ENGINE_DOCTYPE)
			else {}
		)
	return cache["enabled"]


def _local() -> dict:
	if not hasattr(frappe.local, "finbyzai_engines"):
		frappe.local.finbyzai_engines = {}
	return frappe.local.finbyzai_engines


def clear_cache(doc=None, method=None) -> None:
	_local().clear()
	if hasattr(frappe.local, "automation_node_catalog_cache"):
		del frappe.local.automation_node_catalog_cache
