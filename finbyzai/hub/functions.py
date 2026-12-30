"""AI Functions: one structured model call with a versioned prompt.

`run_function(name, inputs)` renders the published prompt, calls LiteLLM with the Flow
Model's keys, checks the output, logs every call as an AI Call and returns
{"output", "confidence", "ai_call"}.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

import frappe
from frappe import _
from frappe.utils import cint, flt

from finbyzai.hub import flow_bridge, ledger

UNCERTAIN = "uncertain"
JSON_KINDS = ("JSON", "Extract", "Score")
RATE_LIMIT_DELAYS = (2, 5, 10)
REQUEST_RATE_LIMIT_DELAYS = (1,)  # a web request never sleeps long
SOURCE_BY_KIND = {"Image": "Image", "Embedding": "Embedding"}


class FunctionError(frappe.ValidationError):
	"""The function could not give a valid output."""


def run_function(
	name: str,
	inputs: dict[str, Any] | None = None,
	*,
	reference_doctype: str | None = None,
	reference_name: str | None = None,
) -> dict[str, Any]:
	fn = frappe.get_cached_doc("AI Function", name)
	if not fn.enabled:
		frappe.throw(_("AI Function {0} is switched off.").format(name), title=_("Function Off"))
	ledger.check_budget(engine=fn.engine, user=frappe.session.user)
	call = FunctionCall(fn, inputs or {}, reference_doctype, reference_name)
	return call.run()


MAX_IMAGE_URL_LENGTH = 7_000_000  # about a 5 MB image as base64
MAX_IMAGE_URLS = 5  # images in one call, e.g. the pages of one document
MAX_TOTAL_IMAGE_URL_LENGTH = 18_000_000  # all images of one call; some providers take 20 MB a request
MAX_AUDIO_URL_LENGTH = 18_000_000  # about 13 MB of audio as base64, for the same reason
AUDIO_FORMATS = ("mp3", "wav", "m4a", "ogg", "aac", "flac")


class FunctionCall:
	def __init__(self, fn, inputs: dict, reference_doctype: str | None, reference_name: str | None):
		self.fn = fn
		self.inputs = inputs
		self.reference = {"reference_doctype": reference_doctype, "reference_name": reference_name}
		self.version = None
		self.last_call = None

	def run(self) -> dict[str, Any]:
		if self.fn.prepare_inputs:
			from finbyzai.hub.registry import HUB_PREPARE_INPUTS, allowed_prepare_inputs

			own = self.fn.prepare_inputs in HUB_PREPARE_INPUTS
			if not (own or self.fn.is_system_generated) or self.fn.prepare_inputs not in allowed_prepare_inputs():
				frappe.throw(_("AI Function {0} has an untrusted prepare_inputs handler.").format(self.fn.name), FunctionError)
			self.inputs = frappe.get_attr(self.fn.prepare_inputs)(dict(self.inputs))
		if self.fn.kind == "Embedding":
			return self._embedding()
		system, user = self._render()
		if self.fn.kind == "Image":
			return self._image(user)
		if self.fn.kind == "Classify":
			return self._classify(system, user)
		if self.fn.kind in JSON_KINDS:
			return self._json(system, user)
		text = self._complete([*_system(system), self._user_message(user)])
		return self._result(text, None)

	# --- prompt -----------------------------------------------------------------

	def _render(self) -> tuple[str, str]:
		self.version = frappe.db.get_value("AI Prompt", self.fn.prompt, "published_version")
		if not self.version:
			frappe.throw(_("Prompt {0} has no published version.").format(self.fn.prompt), FunctionError)
		texts = frappe.db.get_value("AI Prompt Version", self.version, ["system_text", "user_template"], as_dict=True)
		system = render(texts.system_text or "", self.inputs)
		user = render(texts.user_template or "", self.inputs)
		if grounding := self._grounding(user):
			system = f"{system}\n\nUse only these passages when they answer the question:\n{grounding}".strip()
		return system, user

	def _grounding(self, query: str) -> str:
		kbs = [row.knowledge_base for row in self.fn.knowledge_bases or []]
		if not kbs:
			return ""
		try:
			from finbyzai.hub import knowledge
		except ImportError:
			return ""
		passages = knowledge.retrieve(kbs, query, limit=6)
		return "\n\n".join(f"[{i + 1}] {p.get('text') or p.get('content') or ''}" for i, p in enumerate(passages))

	def _user_message(self, text: str) -> dict[str, Any]:
		"""The user turn. An input named `image_url` (https or data:image URL) goes along as an image,
		and `image_urls` (a list, up to MAX_IMAGE_URLS) as several images in order. `audio_url`
		(data:audio/<one of AUDIO_FORMATS>;base64,...) goes along as a recording, for a model that listens."""
		if self.inputs.get("audio_url"):
			return _audio_message(text, self.inputs["audio_url"])
		if self.inputs.get("image_urls"):
			return _images_message(text, self.inputs["image_urls"])
		url = self.inputs.get("image_url")
		if not url:
			return {"role": "user", "content": text}
		url = str(url).strip()
		# any other value is plain context for the prompt, as before
		if url.startswith("data:image/") and len(url) > MAX_IMAGE_URL_LENGTH:
			# never send the text alone: the model would answer as if it had read an image
			frappe.throw(_("The image is too large to read. Use an image under 5 MB."))
		if not url.startswith(("https://", "data:image/")):
			return {"role": "user", "content": text}
		return {
			"role": "user",
			"content": [{"type": "text", "text": text or "Read the image."}, {"type": "image_url", "image_url": {"url": url}}],
		}

	# --- kinds ------------------------------------------------------------------

	def _json(self, system: str, user: str) -> dict[str, Any]:
		schema = json.loads(self.fn.output_schema) if self.fn.output_schema else None
		instructions = "Reply with one JSON object only, no other text."
		if schema:
			instructions += f" It must match this JSON schema:\n{json.dumps(schema)}"
		messages = [*_system(f"{system}\n\n{instructions}".strip()), self._user_message(user)]
		text = self._complete(messages)
		value, problem = parse_json(text, schema)
		if problem:
			# one repair attempt with the error shown to the model
			messages += [
				{"role": "assistant", "content": text},
				{"role": "user", "content": f"That reply was not valid: {problem}. Reply again with the corrected JSON object only."},
			]
			text = self._complete(messages)
			value, problem = parse_json(text, schema)
		if problem:
			frappe.throw(_("{0} gave no valid JSON: {1}").format(self.fn.name, problem), FunctionError)
		confidence = value.get("confidence") if isinstance(value, dict) else None
		return self._result(value, flt(confidence) if isinstance(confidence, int | float) else None)

	def _classify(self, system: str, user: str) -> dict[str, Any]:
		labels = self._labels()
		options = "\n".join(f"- {label}: {description}" if description else f"- {label}" for label, description in labels.items())
		instructions = (
			"Pick exactly one label from this list:\n"
			f"{options}\n"
			'Reply with JSON only: {"label": "<one label>", "confidence": <0 to 1>, "reason": "<one short sentence>"}'
		)
		text = self._complete([*_system(f"{system}\n\n{instructions}".strip()), self._user_message(user)])
		value, problem = parse_json(text, None)
		label = str(value.get("label") or "").strip() if isinstance(value, dict) and not problem else ""
		confidence = flt(value.get("confidence")) if isinstance(value, dict) and not problem else 0.0
		if label not in labels or confidence < flt(self.fn.confidence_threshold):
			label = UNCERTAIN
		return self._result(label, confidence)

	def _labels(self) -> dict[str, str]:
		labels = {label: "" for label in self.fn.labels()}
		for option in self.inputs.get("options") or []:
			if isinstance(option, dict) and option.get("name"):
				labels[str(option["name"])] = str(option.get("description") or "")
			elif isinstance(option, str):
				labels[option] = ""
		if not labels:
			frappe.throw(_("{0} has no labels to pick from.").format(self.fn.name), FunctionError)
		return labels

	def _image(self, prompt: str) -> dict[str, Any]:
		import litellm

		response = self._with_models(lambda kwargs: litellm.image_generation(prompt=prompt, timeout=self._timeout(), drop_params=True, **kwargs))
		data = response.data[0] if response.data else None
		output = getattr(data, "url", None) or getattr(data, "b64_json", None)
		return self._result(output, None)

	def _embedding(self) -> dict[str, Any]:
		import litellm

		text = self.inputs.get("text") or self.inputs.get("input") or ""
		response = self._with_models(lambda kwargs: litellm.embedding(input=[text], timeout=self._timeout(), drop_params=True, **kwargs))
		return self._result(response.data[0]["embedding"], None)

	# --- calls ------------------------------------------------------------------

	def _complete(self, messages: list[dict]) -> str:
		import litellm

		# drop_params: like the old engine (ChatLiteLLM), drop settings a model refuses, e.g. Claude 5.5 accepts
		# only temperature 1, so a converted agent's 0.7 is dropped instead of failing the call
		params: dict[str, Any] = {"messages": messages, "timeout": self._timeout(), "drop_params": True}
		if self.fn.temperature is not None:  # 0 is a real setting (converted agents at 0)
			params["temperature"] = flt(self.fn.temperature)
		if cint(self.fn.max_tokens):
			params["max_tokens"] = cint(self.fn.max_tokens)
		response = self._with_models(lambda kwargs: litellm.completion(**{**kwargs, **params}))
		return response.choices[0].message.content or ""

	def _with_models(self, call) -> Any:
		"""Call with the model, then once with the fallback model when the first fails.
		Every attempt writes an AI Call."""
		models = [model for model in (self.fn.model, self.fn.fallback_model) if model]
		if not models:
			frappe.throw(_("AI Function {0} has no model configured.").format(self.fn.name), FunctionError)
		error = None
		for model in models:
			try:
				return self._attempt(model, call)
			except Exception as exc:
				error = exc
		raise error

	def _attempt(self, model: str, call) -> Any:
		import litellm

		kwargs = flow_bridge.litellm_kwargs(model)
		delays = REQUEST_RATE_LIMIT_DELAYS if _in_web_request() else RATE_LIMIT_DELAYS
		for attempt in range(len(delays) + 1):
			started = time.monotonic()
			try:
				response = call(kwargs)
			except litellm.RateLimitError as exc:
				self._log(kwargs["model"], None, started, error=exc)
				if attempt == len(delays):
					raise
				time.sleep(delays[attempt])
				continue
			except Exception as exc:
				self._log(kwargs["model"], None, started, error=exc)
				raise
			self._log(kwargs["model"], response, started)
			return response

	def _log(self, model: str, response, started: float, error: Exception | None = None) -> None:
		usage = _usage(response)
		self.last_call = ledger.log_call(
			source=SOURCE_BY_KIND.get(self.fn.kind, "AI Function"),
			model=model,
			**usage,
			latency_ms=int((time.monotonic() - started) * 1000),
			status="Failed" if error else "Success",
			error=str(error)[:2000] if error else None,
			engine=self.fn.engine,
			prompt_version=self.version,
			purpose="main",
			**self.reference,
		)

	def _timeout(self) -> int:
		return cint(self.fn.timeout) or 60

	def _result(self, output: Any, confidence: float | None) -> dict[str, Any]:
		return {"output": output, "confidence": confidence, "ai_call": self.last_call.name if self.last_call else None}


# --- helpers --------------------------------------------------------------------

def _images_message(text: str, urls: list[str]) -> dict[str, Any]:
	"""A user turn with several images. A bad list stops the call: with an image left out,
	the model would answer as if it had read them all."""
	if not isinstance(urls, list | tuple):
		frappe.throw(_("image_urls must be a list."))
	if len(urls) > MAX_IMAGE_URLS:
		frappe.throw(_("Too many images. Send up to {0} at a time.").format(MAX_IMAGE_URLS))
	urls = [str(url or "").strip() for url in urls]
	if any(not url.startswith(("https://", "data:image/")) for url in urls):
		frappe.throw(_("Every image must be an https or data:image address."))
	if any(url.startswith("data:image/") and len(url) > MAX_IMAGE_URL_LENGTH for url in urls):
		frappe.throw(_("An image is too large to read. Use images under 5 MB."))
	if sum(map(len, urls)) > MAX_TOTAL_IMAGE_URL_LENGTH:
		frappe.throw(_("The images are too large to read together. Send fewer or smaller images."))
	images = [{"type": "image_url", "image_url": {"url": url}} for url in urls]
	return {"role": "user", "content": [{"type": "text", "text": text or "Read the images."}, *images]}


def _audio_message(text: str, url: str) -> dict[str, Any]:
	"""A user turn with one recording. Anything else than a readable recording stops the call:
	the model would make up what it did not hear."""
	head, _comma, data = str(url).strip().partition(",")
	kind = re.fullmatch(r"data:audio/([a-z0-9]+);base64", head)
	if not kind or kind[1] not in AUDIO_FORMATS or not data:
		frappe.throw(_("The recording must be a data:audio address, one of: {0}.").format(", ".join(AUDIO_FORMATS)))
	if len(data) > MAX_AUDIO_URL_LENGTH:
		frappe.throw(_("The recording is too large to listen to. Use one under 13 MB."))
	audio = {"type": "input_audio", "input_audio": {"data": data, "format": kind[1]}}
	return {"role": "user", "content": [{"type": "text", "text": text or "Listen to the recording."}, audio]}


def render(template: str, inputs: dict[str, Any]) -> str:
	"""Jinja without database access, as Flow renders trigger prompts."""
	from jinja2.sandbox import SandboxedEnvironment

	env = SandboxedEnvironment(finalize=lambda value: "" if value is None else value)
	return env.from_string(template).render(**inputs)


def template_variables(*templates: str | None) -> list[str]:
	from jinja2 import meta
	from jinja2.sandbox import SandboxedEnvironment

	env = SandboxedEnvironment()
	names: set[str] = set()
	for template in templates:
		if template:
			names |= meta.find_undeclared_variables(env.parse(template))
	return sorted(names)


def parse_json(text: str, schema: dict | None) -> tuple[Any, str | None]:
	"""(value, problem). Takes the JSON out of a code fence when the model adds one."""
	cleaned = (text or "").strip()
	fence = re.search(r"```(?:json)?\s*(.*?)```", cleaned, re.DOTALL)
	if fence:
		cleaned = fence.group(1).strip()
	try:
		value = json.loads(cleaned)
	except ValueError as exc:
		return None, f"not JSON ({exc})"
	if schema:
		import jsonschema

		try:
			jsonschema.validate(value, schema)
		except jsonschema.ValidationError as exc:
			return value, exc.message
	return value, None


def _system(text: str) -> list[dict]:
	return [{"role": "system", "content": text}] if text.strip() else []


def _usage(response) -> dict[str, Any]:
	usage = getattr(response, "usage", None)
	if not usage:
		return {}
	get = (lambda key: usage.get(key)) if isinstance(usage, dict) else (lambda key: getattr(usage, key, None))
	details = get("prompt_tokens_details")
	cached = (details.get("cached_tokens") if isinstance(details, dict) else getattr(details, "cached_tokens", 0)) or 0
	cache_write = get("cache_creation_input_tokens") or 0
	prompt = get("prompt_tokens") or 0
	cost = (getattr(response, "_hidden_params", None) or {}).get("response_cost")
	return {
		# LiteLLM counts cached and cache-written tokens inside prompt_tokens; log them once
		"input_tokens": max(prompt - cached - cache_write, 0),
		"output_tokens": get("completion_tokens") or 0,
		"cache_read_tokens": cached,
		"cache_write_tokens": cache_write,
		"cost": cost,
	}


def _in_web_request() -> bool:
	return bool(getattr(frappe.local, "request", None))


class AttrDict(frappe._dict):
	"""A frappe._dict that also answers model_dump() and dict(), like the pydantic results the old
	engine returned (callers test hasattr(result, "model_dump") and call it)."""

	def model_dump(self, *args, **kwargs) -> dict:
		return _plain(self)

	def dict(self, *args, **kwargs) -> dict:  # noqa: A003
		return _plain(self)


def _plain(value: Any) -> Any:
	if isinstance(value, dict):
		return {key: _plain(item) for key, item in value.items()}
	if isinstance(value, list):
		return [_plain(item) for item in value]
	return value


def as_attributes(value: Any) -> Any:
	"""Dicts become AttrDict all the way down, for callers that read `result.faqs[0].question`."""
	if isinstance(value, dict):
		return AttrDict({key: as_attributes(item) for key, item in value.items()})
	if isinstance(value, list):
		return [as_attributes(item) for item in value]
	return value
