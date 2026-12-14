"""Prompts and AI Functions that apps ship, synced after migrate.

An app lists functions returning definitions under the hooks `finbyzai_prompts` and
`finbyzai_functions`. Synced records are locked: a site may only change a function's
model and switch it on or off. A prompt whose text changed in code gets a new
published version; the old one is retired, so logged runs keep their version.
"""

from __future__ import annotations

import json

import frappe

from finbyzai.hub.prompts import publish_text

FUNCTION_FIELDS = (
	"kind",
	"prompt",
	"output_schema",
	"allowed_labels",
	"confidence_threshold",
	"temperature",
	"max_tokens",
	"timeout",
	"description",
	"prepare_inputs",
)


def sync() -> None:
	for app, definition in _definitions("finbyzai_prompts"):
		_safely(f"AI Prompt {definition.get('name')}", sync_prompt, app, definition)
	for app, definition in _definitions("finbyzai_functions"):
		_safely(f"AI Function {definition.get('name')}", sync_function, app, definition)


# handlers the hub itself ships; converted agents use them, so any function may name them
HUB_PREPARE_INPUTS = {
	"finbyzai.hub.builtin_functions.add_page_text",
	"finbyzai.hub.builtin_functions.add_page_content",
}


def allowed_prepare_inputs() -> set[str]:
	"""The hub's own handlers and dotted paths declared in enabled finbyzai_functions hooks."""
	declared = {item["prepare_inputs"] for _app, item in _definitions("finbyzai_functions") if item.get("prepare_inputs")}
	return declared | HUB_PREPARE_INPUTS


def _definitions(hook: str):
	from finbyzai.hub.engines import app_hooks

	# an engine that needs a newer hub, or is switched off, is skipped
	for app, path in app_hooks(hook):
		try:
			items = frappe.get_attr(path)()
		except Exception:
			frappe.log_error(title=f"{hook} {path} skipped")
			continue
		for item in items or []:
			yield app, item


def _safely(title: str, sync_one, app: str, definition: dict) -> None:
	frappe.db.savepoint("finbyzai_registry")
	try:
		sync_one(app, definition)
	except Exception:
		frappe.db.rollback(save_point="finbyzai_registry")
		frappe.log_error(title=f"{title} skipped")


def sync_prompt(app: str, definition: dict) -> str:
	name = definition["name"]
	if not frappe.db.exists("AI Prompt", name):
		frappe.get_doc(
			{
				"doctype": "AI Prompt",
				"prompt_name": name,
				"engine": app,
				"category": definition.get("category"),
				"description": definition.get("description"),
				"is_system_generated": 1,
			}
		).insert(ignore_permissions=True)
	publish_text(name, definition.get("system", ""), definition.get("user", ""))
	return name


def sync_function(app: str, definition: dict) -> str:
	name = definition["name"]
	values = {field: definition.get(field) for field in FUNCTION_FIELDS}
	if isinstance(values["output_schema"], dict):
		values["output_schema"] = json.dumps(values["output_schema"], indent=1)
	if isinstance(values["allowed_labels"], list):
		values["allowed_labels"] = "\n".join(values["allowed_labels"])
	values = {key: value for key, value in values.items() if value is not None}
	if frappe.db.exists("AI Function", name):
		doc = frappe.get_doc("AI Function", name)
		doc.update(values)
	else:
		doc = frappe.get_doc({"doctype": "AI Function", "function_name": name, "enabled": 1, **values})
	doc.engine = app
	doc.is_system_generated = 1
	# the site's model choices stay, unless the model is gone
	if definition.get("kind") == "Image":
		if not doc.image_llm or not frappe.db.exists("LLM", doc.image_llm):
			doc.image_llm = _first_image_llm(definition.get("image_models") or [])
		if doc.model and not frappe.db.exists("Flow Model", doc.model):
			doc.model = None
		# never a chat model for an image function
		if not doc.model and not doc.image_llm:
			doc.enabled = 0
	elif not doc.model or not frappe.db.exists("Flow Model", doc.model):
		doc.model = _first_model(definition.get("models") or [])
	doc.flags.from_app_sync = True
	doc.save(ignore_permissions=True)
	return name


def _first_image_llm(candidates: list[str]) -> str | None:
	for llm in candidates:
		if frappe.db.get_value("LLM", {"name": llm, "enabled": 1, "supports_image_generation": 1}):
			return llm
	return None


def _first_model(candidates: list[str]) -> str | None:
	"""The first candidate that is an enabled Flow Model, else any enabled chat model."""
	for model in candidates:
		if frappe.db.get_value("Flow Model", model, "enabled"):
			return model
	return frappe.db.get_value("Flow Model", {"enabled": 1, "embedding": 0}, "name", order_by="creation asc")
