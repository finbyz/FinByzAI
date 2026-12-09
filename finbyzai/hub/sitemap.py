"""Keep a Flow knowledge base in step with a website sitemap.

Flow's URL source reads one page and refuses redirects, so each sitemap page becomes
one URL source on the address it finally leads to. New pages are added, dropped pages
removed, and changed pages (newer lastmod, or a new content hash when the sitemap has
no lastmod) re-synced.
"""

from __future__ import annotations

import fnmatch
import hashlib
from urllib.parse import urlparse
from xml.etree import ElementTree

import frappe
from frappe.utils import now_datetime

from finbyzai.hub import flow_bridge

TIMEOUT = 20
MAX_SITEMAPS = 50
NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"


def sync_all() -> None:
	"""Daily: every enabled sitemap, each in its own job."""
	for name in frappe.get_all("Knowledge Sitemap", filters={"enabled": 1}, pluck="name"):
		frappe.enqueue(
			"finbyzai.hub.sitemap.sync_sitemap", queue="long", job_id=f"finbyzai_sitemap::{name}", deduplicate=True, enqueue_after_commit=True, name=name
		)


def sync_sitemap(name: str, *, fetch=None) -> dict[str, int]:
	"""Returns counts of added, updated, removed and unchanged pages. `fetch(url)` returns
	(final_url, text); tests pass their own."""
	fetch = fetch or fetch_url
	doc = frappe.get_doc("Knowledge Sitemap", name)
	doc.db_set("status", "Syncing")
	try:
		entries = filter_pages(read_sitemap(doc.sitemap_url, fetch), doc.include_patterns, doc.exclude_patterns)
		counts = _apply(doc, entries, fetch)
	except Exception as exc:
		doc.db_set({"status": "Failed", "last_result": str(exc)[:500]})
		frappe.log_error(title=f"Knowledge Sitemap {name} failed")
		raise
	doc.db_set(
		{
			"status": "Synced",
			"last_synced_on": now_datetime(),
			"page_count": frappe.db.count("Knowledge Sitemap Page", {"sitemap": name}),
			"last_result": ", ".join(f"{key} {value}" for key, value in counts.items()),
		}
	)
	return counts


def read_sitemap(url: str, fetch) -> dict[str, str | None]:
	"""{page url: lastmod} from a sitemap or sitemap index."""
	pages: dict[str, str | None] = {}
	queue, seen = [url], set()
	while queue and len(seen) < MAX_SITEMAPS:
		current = queue.pop(0)
		if current in seen:
			continue
		seen.add(current)
		_final, text = fetch(current)
		root = ElementTree.fromstring(text.encode())
		if root.tag.endswith("sitemapindex"):
			queue += [loc.text.strip() for loc in root.iter(f"{NS}loc") if loc.text]
			continue
		for node in root.iter(f"{NS}url"):
			loc = node.find(f"{NS}loc")
			if loc is not None and loc.text:
				lastmod = node.find(f"{NS}lastmod")
				pages[loc.text.strip()] = lastmod.text.strip() if lastmod is not None and lastmod.text else None
	return pages


def filter_pages(pages: dict, include: str | None, exclude: str | None) -> dict:
	includes = _patterns(include)
	excludes = _patterns(exclude)

	def keep(url: str) -> bool:
		path = urlparse(url).path or "/"
		if includes and not any(fnmatch.fnmatch(path, pattern) for pattern in includes):
			return False
		return not any(fnmatch.fnmatch(path, pattern) for pattern in excludes)

	return {url: lastmod for url, lastmod in pages.items() if keep(url)}


def _patterns(text: str | None) -> list[str]:
	return [line.strip() for line in (text or "").splitlines() if line.strip()]


def _apply(doc, entries: dict[str, str | None], fetch) -> dict[str, int]:
	counts = {"added": 0, "updated": 0, "removed": 0, "unchanged": 0}
	known = {
		row.url: row
		for row in frappe.get_all(
			"Knowledge Sitemap Page", filters={"sitemap": doc.name}, fields=["name", "url", "flow_source", "lastmod", "content_hash"]
		)
	}
	for url, lastmod in entries.items():
		row = known.get(url)
		if row and lastmod and row.lastmod == lastmod:
			counts["unchanged"] += 1
			continue
		final_url, text = fetch(url)
		content_hash = hashlib.sha256(text.encode()).hexdigest()
		if row and not lastmod and row.content_hash == content_hash:
			counts["unchanged"] += 1
			continue
		if row:
			_update(doc, row, final_url, lastmod, content_hash)
			counts["updated"] += 1
		else:
			_add(doc, url, final_url, lastmod, content_hash)
			counts["added"] += 1
	for url, row in known.items():
		if url not in entries:
			frappe.delete_doc("Knowledge Sitemap Page", row.name, ignore_permissions=True)
			flow_bridge.remove_source(row.flow_source)
			counts["removed"] += 1
	return counts


def _add(doc, url, final_url, lastmod, content_hash) -> None:
	source = flow_bridge.add_source(doc.knowledge_base, "URL", final_url, url=final_url, auto_sync=0)
	frappe.get_doc(
		{
			"doctype": "Knowledge Sitemap Page",
			"sitemap": doc.name,
			"url": url,
			"final_url": final_url,
			"flow_source": source,
			"lastmod": lastmod,
			"content_hash": content_hash,
		}
	).insert(ignore_permissions=True)


def _update(doc, row, final_url, lastmod, content_hash) -> None:
	old_source = row.flow_source
	current_url = frappe.db.get_value("Flow Knowledge Source", old_source, "url") if old_source else None
	moved = current_url != final_url
	if moved:
		# the page moved: Flow keys a source by its URL, so replace it
		row.flow_source = flow_bridge.add_source(doc.knowledge_base, "URL", final_url, url=final_url, auto_sync=0)
	else:
		flow_bridge.resync_source(old_source)
	frappe.db.set_value(
		"Knowledge Sitemap Page",
		row.name,
		{"final_url": final_url, "flow_source": row.flow_source, "lastmod": lastmod, "content_hash": content_hash},
	)
	if moved and old_source:
		flow_bridge.remove_source(old_source)


def fetch_url(url: str) -> tuple[str, str]:
	"""(final url after redirects, body text)."""
	import requests

	if urlparse(url).scheme not in ("http", "https"):
		frappe.throw(frappe._("Only http and https addresses can be read."))
	response = requests.get(url, timeout=TIMEOUT, headers={"User-Agent": "FinByzAI sitemap sync"})
	response.raise_for_status()
	return response.url, response.text
