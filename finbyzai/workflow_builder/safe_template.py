"""Render the templates people type into workflow steps and prompts.

`frappe.render_template` gives a template the whole Frappe toolbox, including database reads that
skip permissions. Whoever may edit a prompt could read any table with it. A template here sees only
the values it is given, plus formatting helpers. Records are passed as read-only copies, so a
template cannot save, delete or read a password.
"""

from __future__ import annotations

from typing import Any

import frappe
from frappe.model.document import Document


class TemplateDoc:
	"""The field values of a document: `doc.field`, `doc["field"]`, `doc.get("field")`, child rows."""

	def __init__(self, doc: Document):
		values = doc.as_dict()
		for df in doc.meta.get_table_fields():
			values[df.fieldname] = [TemplateDoc(row) for row in doc.get(df.fieldname) or []]
		self._values = values
		self._doc = doc

	def __getattr__(self, name: str) -> Any:
		if name.startswith("_"):
			raise AttributeError(name)
		try:
			return self._values[name]
		except KeyError:
			raise AttributeError(name) from None

	def __getitem__(self, name: str) -> Any:
		return self._values[name]

	def __contains__(self, name: str) -> bool:
		return name in self._values

	def __str__(self) -> str:
		return f"{self._values.get('doctype')}({self._values.get('name')})"

	def __json__(self) -> dict:
		return dict(self._values)

	def get(self, name: str, default: Any = None) -> Any:
		value = self._values.get(name)
		return default if value is None else value

	def as_dict(self) -> dict:
		return dict(self._values)

	def get_formatted(self, fieldname: str) -> str:
		if fieldname not in self._values:
			return ""
		return self._doc.get_formatted(fieldname)


def _environment():
	from frappe.utils.jinja import get_jenv
	from frappe.utils.safe_exec import SAFE_DATA_UTILS

	env = get_jenv(restrict_globals=True).overlay()  # Frappe's sandbox and filters
	# `ebv` is FinByz Reach's field token helper for email subjects
	env.globals = {
		**{name: env.globals[name] for name in ("range", "dict", "namespace", "cycler", "joiner", "ebv") if name in env.globals},
		"_": frappe._,
		"frappe": {
			"_": frappe._,
			"utils": dict(SAFE_DATA_UTILS),
			"format": frappe.format_value,
			"format_value": frappe.format_value,
			"format_date": frappe.utils.data.global_date_format,
		},
	}
	env.loader = None  # no include or import of app templates
	return env


def render(template: Any, context: dict[str, Any], *, finalize=None) -> str:
	"""Fill `template` from `context` only. Raises on a broken template."""
	text = str(template or "")
	if "{{" not in text and "{%" not in text:
		return text
	env = _environment()
	if finalize:
		env.finalize = finalize
	return env.from_string(text).render({key: _plain(value) for key, value in context.items()})


def _plain(value: Any) -> Any:
	return TemplateDoc(value) if isinstance(value, Document) else value
