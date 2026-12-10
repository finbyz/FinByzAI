"""Many files into a Flow knowledge base: a zip or a File Manager folder, 25 per job.

An item's status says only what is known: "Sent to Flow" until Flow reports back,
"Indexed" with its chunk count, or "Skipped" with the reason (0 chunks, duplicate).
"""

from __future__ import annotations

import hashlib

import frappe
from frappe import _

from finbyzai.hub import flow_bridge

BATCH = 25


def start(name: str) -> None:
	doc = frappe.get_doc("Knowledge Bulk Import", name)
	if doc.status in ("Queued", "Running") and any(item.status == "Waiting" for item in doc.items):
		return
	if not doc.items:
		_collect(doc)
	doc.db_set("status", "Queued")
	enqueue_batch(name, 0)


def enqueue_batch(name: str, batch_num: int = 0) -> None:
	frappe.enqueue(
		"finbyzai.hub.bulk_intake.run_batch",
		queue="long",
		job_id=f"finbyzai_bulk::{name}::{batch_num}",
		deduplicate=True,
		enqueue_after_commit=True,
		name=name,
		batch_num=batch_num,
	)


def _collect(doc) -> None:
	files = _zip_files(doc) if doc.zip_file else _folder_files(doc)
	if not files:
		frappe.throw(_("No files found. Attach a zip or pick a folder."))
	for file in files:
		doc.append("items", {"file_name": file.file_name, "file": file.name, "status": "Waiting"})
	doc.save(ignore_permissions=True)


def _folder_files(doc) -> list:
	if not doc.folder:
		return []
	return frappe.get_list("File", filters={"folder": doc.folder, "is_folder": 0}, fields=["name", "file_name"], order_by="file_name asc")


def _zip_files(doc) -> list:
	"""Unzip into private files attached to this import."""
	zip_name = frappe.db.get_value("File", {"file_url": doc.zip_file}, "name")
	if not zip_name:
		frappe.throw(_("The zip file is not in the File Manager."))
	zip_doc = frappe.get_doc("File", zip_name)
	zip_doc.check_permission("read")
	unzipped = zip_doc.unzip()
	for file in unzipped:
		file.db_set({"attached_to_doctype": doc.doctype, "attached_to_name": doc.name, "is_private": 1})
	return [frappe._dict(name=f.name, file_name=f.file_name) for f in unzipped if not f.is_folder]


def run_batch(name: str, batch_num: int = 0) -> None:
	"""Send up to BATCH waiting items to Flow, then queue the next batch."""
	doc = frappe.get_doc("Knowledge Bulk Import", name)
	try:
		doc.status = "Running"
		seen = _known_checksums(doc.knowledge_base)
		waiting = [item for item in doc.items if item.status == "Waiting"][:BATCH]
		for item in waiting:
			_send(doc, item, seen)
		refresh(doc)
		doc.save(ignore_permissions=True)
		if any(item.status == "Waiting" for item in doc.items):
			frappe.db.commit()  # nosemgrep: frappe-manual-commit (each batch keeps its progress)
			enqueue_batch(name, batch_num + 1)
	except Exception as exc:
		frappe.db.rollback()
		frappe.db.set_value("Knowledge Bulk Import", name, {"status": "Failed", "summary": str(exc)[:140]})
		frappe.db.commit()  # nosemgrep: frappe-manual-commit (persist Failed status before worker rollback)
		frappe.log_error(title=f"Knowledge Bulk Import {name} failed")
		raise


def _send(doc, item, seen: set[str]) -> None:
	try:
		file = frappe.get_doc("File", item.file)
		file.check_permission("read")
		if doc.owner and doc.owner != frappe.session.user:
			frappe.has_permission("File", "read", doc=file, user=doc.owner, throw=True)
		checksum = hashlib.sha256(file.get_content() or b"").hexdigest()
	except Exception as exc:
		item.status, item.reason = "Failed", f"Could not read the file: {exc}"[:500]
		return
	item.checksum = checksum
	if checksum in seen:
		item.status, item.reason = "Skipped", _("Same content as a file already in this knowledge base.")
		return
	try:
		item.flow_source = flow_bridge.add_source(doc.knowledge_base, "File", item.file_name, file=file.file_url)
	except Exception as exc:
		item.status, item.reason = "Failed", str(exc)[:500]
		return
	seen.add(checksum)
	item.status = "Sent to Flow"


def _known_checksums(knowledge_base: str) -> set[str]:
	rows = frappe.get_all(
		"Knowledge Bulk Import Item",
		filters={"parenttype": "Knowledge Bulk Import", "status": ("in", ("Sent to Flow", "Indexed"))},
		fields=["checksum", "parent"],
	)
	imports = set(frappe.get_all("Knowledge Bulk Import", filters={"knowledge_base": knowledge_base}, pluck="name"))
	return {row.checksum for row in rows if row.parent in imports and row.checksum}


def refresh(doc) -> None:
	"""Read back what Flow did with each sent item, and the import's summary."""
	for item in doc.items:
		if item.status != "Sent to Flow" or not item.flow_source:
			continue
		state = flow_bridge.source_state(item.flow_source)
		if state.get("status") == "Completed":
			item.chunks = state.get("chunk_count") or 0
			if item.chunks:
				item.status, item.reason = "Indexed", None
			else:
				item.status, item.reason = "Skipped", _("0 chunks: Flow found no text in it.")
		elif state.get("status") == "Failed":
			item.status, item.reason = "Failed", (state.get("error_log") or "")[:500]
	counts: dict[str, int] = {}
	for item in doc.items:
		counts[item.status] = counts.get(item.status, 0) + 1
	doc.summary = ", ".join(f"{status}: {count}" for status, count in sorted(counts.items()))
	if not counts.get("Waiting") and not counts.get("Sent to Flow"):
		doc.status = "Done"
