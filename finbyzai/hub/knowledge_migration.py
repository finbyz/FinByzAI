"""Move FinByzAI Knowledge Bases (Pinecone, ChromaDB, Qdrant) into Flow knowledge bases.

Links become URL sources, notes Text sources, documents File sources. Several old bases
can go into one Flow base; a URL that is already there is not added twice. The old
bases stay until the SEO scripts read from `finbyzai.hub.api.search_knowledge`.
Run: bench --site SITE execute finbyzai.hub.knowledge_migration.migrate --kwargs "{'plan': {...}}"
"""

from __future__ import annotations

import frappe
from frappe.utils import strip_html

from finbyzai.hub import flow_bridge


def migrate(plan: dict[str, list[str]]) -> dict[str, dict[str, int]]:
	"""`plan` maps a Flow knowledge base title to the old Knowledge Base names it takes in."""
	report = {}
	for title, old_bases in plan.items():
		flow_bridge.ensure_knowledge_base(title)
		report[title] = {"urls": 0, "notes": 0, "files": 0, "duplicates": 0}
		have = set(frappe.get_all("Flow Knowledge Source", filters={"knowledge_base": title, "source_type": "URL"}, pluck="url"))
		for old in old_bases:
			kb = frappe.get_doc("Knowledge Base", old)
			for link in kb.links:
				url = (link.url or "").strip()
				if not url:
					continue
				if url in have:
					report[title]["duplicates"] += 1
					continue
				flow_bridge.add_source(title, "URL", url, url=url, auto_sync=1)
				have.add(url)
				report[title]["urls"] += 1
			for i, note in enumerate(kb.notes, 1):
				text = strip_html(note.note or "").strip()
				if text:
					flow_bridge.add_source(title, "Text", f"{old} note {i}", content=text)
					report[title]["notes"] += 1
			for document in kb.documents:
				if document.file:
					flow_bridge.add_source(title, "File", document.file.rsplit("/", 1)[-1], file=document.file)
					report[title]["files"] += 1
	return report
