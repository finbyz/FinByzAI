# Copyright (c) 2025, finbyz and contributors
# For license information, please see license.txt

# import frappe
from frappe.model.document import Document
import frappe
from finbyzai.ai.generation import ProviderChatLiteLLM
from langchain_core.language_models.base import (
	LanguageModelInput,
)
from litellm import image_generation,embedding
from typing import TYPE_CHECKING, Any, Optional
from langchain_core.runnables import RunnableConfig
import os
from finbyzai.ai.doctype.llm.image_llm import ImageGeneration


def _clean_api_key(value):
	if isinstance(value, str):
		return value.strip()
	return value


LEGACY_FALLBACK_WARN_SECONDS = 24 * 60 * 60


def _warn_legacy_fallback(llm_name, message):
	"""Log the fallback once per model per day. model_credentials runs on every LLM call, so
	logging each time would fill the Error Log with identical rows."""
	key = f"finbyzai:llm_legacy_fallback_warned:{llm_name}"
	if frappe.cache.get_value(key):
		return
	frappe.cache.set_value(key, 1, expires_in_sec=LEGACY_FALLBACK_WARN_SECONDS)
	frappe.log_error(title="LLM falling back to legacy LLM Provider key", message=message)


def model_credentials(llm_name, llm_provider):
	"""(api_key, api_base) for LLM `llm_name`. Since TASK41805 Flow holds them: the
	enabled Flow Model of the same name. Models Flow does not have, such as image
	models, still use the old LLM Provider."""
	from finbyzai.hub import flow_bridge

	flow_model_exists = frappe.db.exists("Flow Model", llm_name)
	if flow_model_exists and frappe.db.get_value("Flow Model", llm_name, "enabled"):
		kwargs = flow_bridge.litellm_kwargs(llm_name)
		api_key = _clean_api_key(kwargs.get("api_key"))
		if api_key:
			return api_key, kwargs.get("api_base")
		# Flow has the model but no key yet: the old LLM Provider key keeps the agent working
		_warn_legacy_fallback(
			llm_name,
			f"Flow Model {llm_name} is enabled but has no API key; using legacy LLM Provider {llm_provider} instead.",
		)
	elif flow_model_exists:
		# Flow Model exists for this name but is disabled: using the legacy key could be stale/unexpected.
		_warn_legacy_fallback(
			llm_name,
			f"Flow Model {llm_name} exists but is disabled; using legacy LLM Provider {llm_provider} instead.",
		)
	provider = frappe.get_doc("LLM Provider", llm_provider)
	return _clean_api_key(provider.get_password("api_key", raise_exception=False)), provider.api_base or None


class LLM(Document):
	@property
	def llm(self):
		api_key, api_base = model_credentials(self.name, self.provider)
		if self.supports_image_generation:
			if self.provider == "Google":
				os.environ['GEMINI_API_KEY'] = api_key or ""

			return ImageGeneration(
       			self.name,
          		api_key=api_key
        	)
		return ProviderChatLiteLLM(
			api_key = api_key,
			model = self.name,
			api_base = api_base,
		)


	def get_embeding_function(self):
		api_key, api_base = model_credentials(self.name, self.provider)
		return embedding(
			model=self.name,
			api_key = api_key,
			api_base = api_base,
		)

class ImageLiteLLM:
	"""
	Simple wrapper around LiteLLM's image_generation API
	that behaves like a LangChain-style LLM with invoke().
	"""
	def __init__(self, api_key: str, model: str, *args, **kwargs):
		self.api_key = api_key
		self.model = model

	def invoke(
		self,
		input: LanguageModelInput,
		config: Optional[RunnableConfig] = None,
		*,
		stop: Optional[list[str]] = None,
		**kwargs: Any
	):
		prompt: str = ""

		if hasattr(input, "to_string"):
			prompt = input.to_string()

		elif isinstance(input, (list, tuple)):
			try:
				prompt = "\n".join(
					f"{m.role.upper()}: {m.content}" if hasattr(m, "role") else f"{m[0].upper()}: {m[1]}"
					for m in input
				)
			except Exception:
				raise ValueError("Invalid message format. Expected (role, content) tuples or BaseMessage objects.")

		elif isinstance(input, str):
			prompt = input

		else:
			raise ValueError(f"Unsupported LanguageModelInput type: {type(input)}")

		# Call LiteLLM image generation API
		response = image_generation(
			prompt=prompt,
			model=self.model,
			api_key=self.api_key,
			**kwargs,
		)
		return response
