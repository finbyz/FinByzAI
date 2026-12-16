"""Keep a Flow knowledge base in step with a website sitemap.

Each sitemap page becomes one Flow Text source holding the page's own text: title,
address, description and main content, without the menu, header and footer that every
page repeats. The sync reads the page anyway to see if it changed, so Flow does not read
it again, and the shared footer does not crowd out the answer in search. The source keeps
the page address, so answers cite it.

Pages are read a few at a time and committed in batches of 24, and each batch is embedded
by one job while the rest is read (see flow_bridge.ingest_sources). One bad page does not
undo the others. A page is embedded again only when its text changes.
"""

from __future__ import annotations

import contextvars
import fnmatch
import hashlib
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse
from xml.etree import ElementTree

import frappe
from frappe.utils import now_datetime

from finbyzai.hub import flow_bridge
from finbyzai.hub.mcp_client import http_client, validate_public_url

TIMEOUT = 60  # some finbyz.tech pages took 38 s to render under load (16 Dec 2026)
MAX_SITEMAPS = 50
MAX_PAGES = 2000
MAX_REDIRECTS = 5
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
FETCH_WORKERS = 6  # pages read at the same time
BATCH = 24  # pages committed together
MAX_ERRORS_SHOWN = 3
# repeated on every page of the site, so never the page's own content
CHROME_TAGS = ["nav", "header", "footer"]
HTML_TAG = re.compile(r"<(html|body|main)\b", re.IGNORECASE)
NOISE_TAGS = ["script", "style", "noscript", "template", "svg", "iframe", "form"]


def sync_all() -> None:
	"""Daily: every enabled sitemap, each in its own job."""
	for name in frappe.get_all("Knowledge Sitemap", filters={"enabled": 1}, pluck="name"):
		frappe.enqueue(
			"finbyzai.hub.sitemap.sync_sitemap", queue="long", job_id=f"finbyzai_sitemap::{name}", deduplicate=True, enqueue_after_commit=True, name=name
		)


def sync_sitemap(name: str, *, fetch=None) -> dict[str, int]:
	"""Returns counts of added, updated, removed, unchanged and failed pages. `fetch(url)`
	returns (final_url, text); tests pass their own."""
	fetch = fetch or fetch_url
	doc = frappe.get_doc("Knowledge Sitemap", name)
	doc.db_set("status", "Syncing")
	try:
		entries = filter_pages(read_sitemap(doc.sitemap_url, fetch), doc.include_patterns, doc.exclude_patterns)
		sync = SitemapSync(doc, fetch)
		sync.apply(entries)
	except Exception as exc:
		# pages already synced stay: each one is saved, or undone, on its own
		doc.db_set({"status": "Failed", "last_result": str(exc)[:500]})
		_commit()  # keep Failed status before job rollback
		frappe.log_error(title=f"Knowledge Sitemap {name} failed")
		raise
	doc.db_set(
		{
			"status": "Synced",
			"last_synced_on": now_datetime(),
			"page_count": frappe.db.count("Knowledge Sitemap Page", {"sitemap": name}),
			"last_result": sync.summary()[:1000],
		}
	)
	return sync.counts


class SitemapSync:
	"""Brings the sitemap's pages and their Flow sources up to date with `entries`."""

	def __init__(self, doc, fetch):
		self.doc, self.fetch = doc, fetch
		self.counts = {"added": 0, "updated": 0, "removed": 0, "unchanged": 0, "failed": 0}
		self.errors: list[str] = []
		self.to_ingest: list[str] = []
		self.known = {
			row.url: row
			for row in frappe.get_all(
				"Knowledge Sitemap Page", filters={"sitemap": doc.name}, fields=["name", "url", "flow_source", "lastmod", "content_hash"]
			)
		}
		sources = [row.flow_source for row in self.known.values() if row.flow_source]
		self.text_sources = set(
			frappe.get_all("Flow Knowledge Source", filters={"name": ("in", sources), "source_type": "Text"}, pluck="name")
		) if sources else set()

	def apply(self, entries: dict[str, str | None]) -> None:
		due = {url: lastmod for url, lastmod in entries.items() if not self._current(url, lastmod)}
		self.counts["unchanged"] += len(entries) - len(due)
		urls = list(due)
		for start in range(0, len(urls), BATCH):
			batch = urls[start : start + BATCH]
			for url, result in zip(batch, _fetch_many(batch, self.fetch), strict=True):
				self._guarded(url, self._sync_page, url, due[url], result)
			self._queue_ingestion()
			_commit()  # the batch is embedded while the next one is read
		for url, row in self.known.items():
			if url not in entries:
				self._guarded(url, self._remove, row)

	def _queue_ingestion(self) -> None:
		"""One embedding job per batch, not Flow's one per page: see flow_bridge.ingest_sources."""
		if self.to_ingest:
			frappe.enqueue(
				"finbyzai.hub.flow_bridge.ingest_sources", queue="long", enqueue_after_commit=True, names=self.to_ingest
			)
			self.to_ingest = []

	def summary(self) -> str:
		text = ", ".join(f"{key} {value}" for key, value in self.counts.items())
		return "; ".join([text, *self.errors[:MAX_ERRORS_SHOWN]])

	def _current(self, url: str, lastmod: str | None) -> bool:
		row = self.known.get(url)
		# sources made before pages became Text sources are replaced once
		return bool(row and lastmod and row.lastmod == lastmod and row.flow_source in self.text_sources)

	def _guarded(self, url: str, method, *args) -> None:
		frappe.db.savepoint("finbyzai_sitemap_page")
		try:
			method(*args)
		except Exception as exc:
			frappe.db.rollback(save_point="finbyzai_sitemap_page")
			self.counts["failed"] += 1
			self.errors.append(f"{url}: {str(exc)[:150]}")

	def _sync_page(self, url: str, lastmod: str | None, result) -> None:
		if isinstance(result, Exception):
			raise result
		final_url, markup = result
		content = page_content(markup, final_url)
		content_hash = hashlib.sha256(content.encode()).hexdigest()
		row = self.known.get(url)
		if row and row.content_hash == content_hash and row.flow_source in self.text_sources:
			# only the lastmod moved: nothing to embed
			frappe.db.set_value("Knowledge Sitemap Page", row.name, "lastmod", lastmod)
			self.counts["unchanged"] += 1
		elif row:
			self._update(row, final_url, lastmod, content, content_hash)
			self.counts["updated"] += 1
		else:
			self._add(url, final_url, lastmod, content, content_hash)
			self.counts["added"] += 1

	def _add(self, url, final_url, lastmod, content, content_hash) -> None:
		frappe.get_doc(
			{
				"doctype": "Knowledge Sitemap Page",
				"sitemap": self.doc.name,
				"url": url,
				"final_url": final_url,
				"flow_source": self._new_source(final_url, content),
				"lastmod": lastmod,
				"content_hash": content_hash,
			}
		).insert(ignore_permissions=True)

	def _update(self, row, final_url, lastmod, content, content_hash) -> None:
		old_source = row.flow_source
		current_url = frappe.db.get_value("Flow Knowledge Source", old_source, "url") if old_source else None
		# Flow cannot change a source's type, and a moved page is a new address
		replace = old_source not in self.text_sources or current_url != final_url
		if replace:
			row.flow_source = self._new_source(final_url, content)
		else:
			flow_bridge.set_source_content(old_source, content, ingest=False)
			self.to_ingest.append(old_source)
		frappe.db.set_value(
			"Knowledge Sitemap Page",
			row.name,
			{"final_url": final_url, "flow_source": row.flow_source, "lastmod": lastmod, "content_hash": content_hash},
		)
		if replace and old_source:
			flow_bridge.remove_source(old_source)

	def _remove(self, row) -> None:
		frappe.delete_doc("Knowledge Sitemap Page", row.name, ignore_permissions=True)
		if row.flow_source:
			flow_bridge.remove_source(row.flow_source)
		self.counts["removed"] += 1

	def _new_source(self, final_url: str, content: str) -> str:
		name = flow_bridge.add_source(
			self.doc.knowledge_base, "Text", final_url, ingest=False, url=final_url, content=content, auto_sync=0
		)
		self.to_ingest.append(name)
		return name


def page_content(markup: str, url: str) -> str:
	"""Title, address, description and text of an HTML page, without the site's menus,
	header and footer. Plain text comes back as it is."""
	from bs4 import BeautifulSoup

	if not HTML_TAG.search(markup):
		return f"{url}\n\n{markup.strip()}"
	soup = BeautifulSoup(markup, "lxml")
	title = soup.title.get_text(" ", strip=True) if soup.title else ""
	meta = soup.find("meta", attrs={"name": "description"})
	description = (meta.get("content") or "").strip() if meta else ""
	for tag in soup(NOISE_TAGS):
		tag.decompose()
	# sections such as the FAQ can sit outside <main>, so the whole body is kept;
	# inside <main> a header is the article's own title
	for tag in soup(CHROME_TAGS):
		if tag.name == "nav" or not tag.find_parent("main"):
			tag.decompose()
	text = (soup.body or soup).get_text("\n", strip=True)
	head = "\n".join(part for part in (title, url, description) if part)
	return f"{head}\n\n{text}"


def _fetch_many(urls: list[str], fetch) -> list:
	"""fetch(url) for each url, a few at a time: (final_url, text), or the exception."""

	def one(url):
		try:
			return fetch(url)
		except Exception as exc:
			return exc

	with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as pool:
		# each thread gets a copy of this job's context, so frappe.conf works there
		futures = [pool.submit(contextvars.copy_context().run, one, url) for url in urls]
		return [future.result() for future in futures]


def _commit() -> None:
	if not frappe.flags.in_test:
		frappe.db.commit()  # nosemgrep: frappe-manual-commit (the job runs for minutes; Flow queues on commit)


def _same_host_http(url: str, root_host: str) -> bool:
	parsed = urlparse(url or "")
	return parsed.scheme in ("http", "https") and parsed.netloc.lower() == root_host


def read_sitemap(url: str, fetch) -> dict[str, str | None]:
	"""{page url: lastmod} from a sitemap or sitemap index."""
	root_host = urlparse(url or "").netloc.lower()
	pages: dict[str, str | None] = {}
	queue, seen = [url], set()
	while queue and len(seen) < MAX_SITEMAPS and len(pages) < MAX_PAGES:
		current = queue.pop(0)
		if current in seen or not _same_host_http(current, root_host):
			continue
		seen.add(current)
		_final, text = fetch(current)
		root = ElementTree.fromstring(text.encode())
		if root.tag.endswith("sitemapindex"):
			queue.extend(_locs(root, f"{NS}sitemap", root_host))
			continue
		for node in root.iter(f"{NS}url"):
			if len(pages) >= MAX_PAGES:
				break
			loc = node.find(f"{NS}loc")
			if loc is not None and loc.text and _same_host_http(loc.text.strip(), root_host):
				lastmod = node.find(f"{NS}lastmod")
				pages[loc.text.strip()] = lastmod.text.strip() if lastmod is not None and lastmod.text else None
	return pages


def _locs(root, tag: str, root_host: str) -> list[str]:
	targets = ((node.findtext(f"{NS}loc") or "").strip() for node in root.iter(tag))
	return [target for target in targets if _same_host_http(target, root_host)]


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


def fetch_url(url: str, *, transport=None) -> tuple[str, str]:
	"""(final url after redirects, body text) with SSRF, redirect, and size guards."""
	current = validate_public_url(url, allow_http=True)
	with http_client(transport=transport, timeout=TIMEOUT) as client:
		for _hop in range(MAX_REDIRECTS + 1):
			with client.stream("GET", current, headers={"User-Agent": "FinByzAI sitemap sync"}) as response:
				if response.is_redirect:
					location = response.headers.get("location")
					if not location or _hop >= MAX_REDIRECTS:
						frappe.throw(frappe._("Too many redirects while reading {0}.").format(url))
					current = validate_public_url(urljoin(current, location), allow_http=True)
					continue
				response.raise_for_status()
				chunks = []
				total = 0
				for chunk in response.iter_bytes():
					total += len(chunk)
					if total > MAX_RESPONSE_BYTES:
						frappe.throw(frappe._("Response from {0} exceeds the size limit.").format(current))
					chunks.append(chunk)
				encoding = response.encoding or "utf-8"
				return str(response.url), b"".join(chunks).decode(encoding, errors="replace")
	frappe.throw(frappe._("Too many redirects while reading {0}.").format(url))
