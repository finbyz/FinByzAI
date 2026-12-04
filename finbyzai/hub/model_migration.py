"""Copy FinByzAI's LLM Provider and LLM records into Flow Provider and Flow Model.

A Flow Model is named after the LLM it comes from, so code that holds an LLM name
finds its Flow Model by the same name. Keys are copied server side and never printed.
"""

from __future__ import annotations

import frappe

# LLM Provider names that are not LiteLLM provider names
PROVIDER_ALIASES = {"google": "gemini"}
ASSISTANT_MODEL = "anthropic/claude-sonnet-5-5"


def move_llm_settings_to_flow() -> dict[str, int]:
	"""Create the missing Flow Providers and Flow Models. Safe to run again."""
	counts = {"providers": 0, "models": 0, "skipped": 0}
	llms = frappe.get_all(
		"LLM",
		filters={"enabled": 1, "supports_image_generation": 0},
		fields=["name", "provider", "is_embedding_model"],
		order_by="creation asc",
	)
	# Flow gives its Assistant the first chat model created
	llms.sort(key=lambda llm: llm.name != ASSISTANT_MODEL)
	for llm in llms:
		try:
			provider_key = _litellm_provider(llm.name)
			if _is_canonical(llm.provider, provider_key) and _ensure_provider(llm.provider, provider_key):
				counts["providers"] += 1
			if _ensure_model(llm, provider_key):
				counts["models"] += 1
		except Exception:
			counts["skipped"] += 1
			frappe.log_error(title=f"LLM {llm.name} not moved to Flow", reference_doctype="LLM")
	return counts


def _litellm_provider(model: str) -> str:
	import litellm

	return litellm.get_llm_provider(model)[1]


def _is_canonical(llm_provider: str | None, provider_key: str) -> bool:
	"""Whether LLM Provider `llm_provider` is the provider itself, not a gateway in front of it."""
	if not llm_provider:
		return False
	name = llm_provider.strip().lower().replace(" ", "_")
	return PROVIDER_ALIASES.get(name, name) == provider_key


def _ensure_provider(llm_provider: str, provider_key: str) -> bool:
	if frappe.db.exists("Flow Provider", provider_key):
		return False
	source = frappe.get_doc("LLM Provider", llm_provider)
	frappe.get_doc(
		{
			"doctype": "Flow Provider",
			"provider": provider_key,
			"enabled": int(not source.disabled),
			"api_key": source.get_password("api_key", raise_exception=False),
			"base_url": source.api_base or None,
		}
	).insert(ignore_permissions=True)
	return True


def _ensure_model(llm, provider_key: str) -> bool:
	if frappe.db.exists("Flow Model", llm.name):
		return False
	model_id = llm.name if llm.name.startswith(f"{provider_key}/") else f"{provider_key}/{llm.name}"
	doc = frappe.get_doc(
		{
			"doctype": "Flow Model",
			"title": llm.name,
			"enabled": 1,
			"embedding": int(llm.is_embedding_model),
			"model_id": model_id,
		}
	)
	if _is_canonical(llm.provider, provider_key):
		doc.provider = provider_key
	elif llm.provider:
		# a gateway's key and address belong to this model, not to the LiteLLM provider
		source = frappe.get_doc("LLM Provider", llm.provider)
		doc.api_key = source.get_password("api_key", raise_exception=False)
		doc.base_url = source.api_base or None
	doc.insert(ignore_permissions=True)
	return True
