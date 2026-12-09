"""Prompt versions from code: publish a text, reusing a version that already has it."""

from __future__ import annotations

import frappe


def publish_text(prompt: str, system: str, user: str) -> str:
	"""Make the version with this text the published one and return its name."""
	from finbyzai.finbyzai_hub.doctype.ai_prompt_version.ai_prompt_version import publish_version

	same = frappe.get_all(
		"AI Prompt Version",
		filters={"prompt": prompt},
		fields=["name", "status", "system_text", "user_template"],
		order_by="version desc",
	)
	match = next(
		(row for row in same if (row.system_text or "") == (system or "") and (row.user_template or "") == (user or "")),
		None,
	)
	if match and match.status == "Published":
		return match.name
	if not match:
		version = frappe.get_doc(
			{"doctype": "AI Prompt Version", "prompt": prompt, "system_text": system, "user_template": user}
		).insert(ignore_permissions=True)
		match = frappe._dict(name=version.name)
	publish_version(match.name)
	return match.name
