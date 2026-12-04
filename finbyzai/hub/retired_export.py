"""Export the data of the retired AI doctypes before they are removed (TASK41818).

One gzipped JSON file, private, attached to nothing: AI Agent (with its tools and chat
messages), AI Tool (with provider mappings), AI Conversation (with messages), Chat
Message rows of other parents, LLM Provider without keys, LLM and Gemini Cache.

Password fields and fields named like a key, secret or token are left out. Run it from
the patch `finbyzai.patches.v17_0.export_retired_ai_data`, or by hand:
`bench --site SITE execute finbyzai.hub.retired_export.export`.
"""

from __future__ import annotations

import gzip
import json
import os
import re
import tempfile

import frappe
from frappe.utils import now_datetime

FILE_PREFIX = "finbyzai_retired_ai_data"
PARENTS = ("AI Agent", "AI Tool", "AI Conversation", "LLM Provider", "LLM", "Gemini Cache")
CHAT_MESSAGE = "Chat Message"
# names that end in a secret word: api_key, client_secret, access_token, password
SECRET_NAME = re.compile(r"(^|_)(api_key|secret|token|password)$")
PAGE = 500


def export() -> str | None:
	"""Write the export and return its File name; None when no retired doctype exists."""
	present = [doctype for doctype in (*PARENTS, CHAT_MESSAGE) if frappe.db.exists("DocType", doctype)]
	if not present:
		return None
	file_name = f"{FILE_PREFIX}_{now_datetime():%Y%m%d_%H%M%S}.json.gz"
	counts = {}
	with tempfile.TemporaryFile() as raw:
		with gzip.open(raw, "wt", encoding="utf-8") as out:
			_write_all(out, present, counts)
		raw.seek(0)
		content = raw.read()
	# Frappe writes the file; it renames one it finds already on disk
	doc = frappe.get_doc({"doctype": "File", "file_name": file_name, "is_private": 1, "content": content})
	doc.insert(ignore_permissions=True)
	os.chmod(doc.get_full_path(), 0o600)
	return doc.name


def _write_all(out, present: list[str], counts: dict) -> None:
	out.write('{"exported_on": %s, "doctypes": {' % json.dumps(str(now_datetime())))
	for index, doctype in enumerate(present):
		out.write(("," if index else "") + json.dumps(doctype) + ": [")
		counts[doctype] = _write_rows(out, doctype)
		out.write("]")
	out.write('}, "counts": %s}' % json.dumps(counts))


def _write_rows(out, doctype: str) -> int:
	meta = frappe.get_meta(doctype)
	filters = {}
	if doctype == CHAT_MESSAGE:
		# AI Agent's messages are exported inside each agent
		filters = {"parenttype": ("!=", "AI Agent")}
	count, start = 0, 0
	while True:
		names = frappe.get_all(doctype, filters=filters, pluck="name", order_by="creation asc, name asc", start=start, limit=PAGE)
		if not names:
			return count
		for name in names:
			if meta.istable:
				row = frappe.db.get_value(doctype, name, "*", as_dict=True)
			else:
				row = frappe.get_doc(doctype, name).as_dict()  # with child rows
			out.write(("," if count else "") + json.dumps(_clean(row, doctype), default=str))
			count += 1
		start += PAGE


def _clean(row: dict, doctype: str) -> dict:
	secret = _secret_fields(doctype)
	clean = {}
	for key, value in row.items():
		if key in secret:
			continue
		if isinstance(value, list):
			child = None
			df = frappe.get_meta(doctype).get_field(key)
			if df and df.options:
				child = df.options
			value = [_clean(item, child) if child else item for item in value]
		clean[key] = value
	return clean


def _secret_fields(doctype: str) -> set[str]:
	meta = frappe.get_meta(doctype)
	return {df.fieldname for df in meta.fields if df.fieldtype == "Password" or SECRET_NAME.search(df.fieldname)}


def latest_export() -> str | None:
	return frappe.db.get_value("File", {"file_name": ("like", f"{FILE_PREFIX}_%"), "is_private": 1}, "name", order_by="creation desc")
