"""Import Flow Skills from a git repository or a zip of SKILL.md folders (TASK41813).

Each folder with a SKILL.md becomes a Flow Skill: the frontmatter's name and description,
and the body as instructions. A Flow Skill made in Desk stores only its instructions, so
files the body points at (scripts/, references/ ...) are not copied; each one is reported
as a warning, so someone can paste what the agent needs into the instructions.

Git: https only, from hosts in site config `finbyzai_skill_hosts` (default github.com and
gitlab.com), shallow clone with a timeout.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import urlparse

import frappe
from frappe import _
from finbyzai.permission_messages import check_doc_permission, require_permission

DEFAULT_HOSTS = ("github.com", "gitlab.com")
CLONE_TIMEOUT = 60
MAX_SKILLS = 100
MAX_SKILL_BYTES = 200_000
MAX_DESCRIPTION = 1024  # Flow Skill's limit
FRONTMATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.S)
# relative file references in markdown links or code spans: (scripts/run.py), `references/x.md`
REFERENCE = re.compile(r"(?:\]\(|`)((?:\./)?[\w.-]+/[\w./-]+\.\w+)[)`]")


def import_from_git(url: str, overwrite: bool = False) -> dict:
	parsed = urlparse(url or "")
	hosts = frappe.conf.get("finbyzai_skill_hosts") or DEFAULT_HOSTS
	if parsed.scheme != "https" or parsed.hostname not in hosts or parsed.username or parsed.password:
		frappe.throw(_("Skills can be imported only over https from: {0}.").format(", ".join(hosts)))
	folder = Path(tempfile.mkdtemp(prefix="finbyzai_skills_"))
	try:
		result = subprocess.run(
			["git", "clone", "--depth", "1", "--quiet", "--", url, str(folder / "repo")],
			capture_output=True,
			text=True,
			timeout=CLONE_TIMEOUT,
			env={"GIT_TERMINAL_PROMPT": "0", "PATH": "/usr/bin:/bin"},
		)
		if result.returncode != 0:
			frappe.throw(_("Could not clone {0}: {1}").format(url, result.stderr[-300:]))
		return import_folder(folder / "repo", overwrite=overwrite)
	finally:
		shutil.rmtree(folder, ignore_errors=True)


def import_from_zip(file_url: str, overwrite: bool = False) -> dict:
	file = frappe.get_doc("File", {"file_url": file_url})
	check_doc_permission(file, "read")
	folder = Path(tempfile.mkdtemp(prefix="finbyzai_skills_"))
	try:
		with zipfile.ZipFile(file.get_full_path()) as archive:
			for member in archive.infolist():
				target = (folder / member.filename).resolve()
				if not target.is_relative_to(folder.resolve()):
					frappe.throw(_("The zip has a path outside its folder: {0}").format(member.filename))
			archive.extractall(folder)
		return import_folder(folder, overwrite=overwrite)
	finally:
		shutil.rmtree(folder, ignore_errors=True)


def import_folder(root: Path, overwrite: bool = False) -> dict:
	"""{"imported": [...], "updated": [...], "skipped": [...], "warnings": [...]}

	An existing non-system skill is updated when the caller owns it (re-importing a repo
	refreshes the skills it created), or when `overwrite=True` is passed. Otherwise it is
	reported as skipped, so a batch import never silently
	overwrites someone else's skill, and never fails mid-batch with a PermissionError on a
	skill the caller cannot write.
	"""
	report = {"imported": [], "updated": [], "skipped": [], "warnings": []}
	files = sorted(path for path in root.rglob("SKILL.md") if ".git" not in path.parts)[:MAX_SKILLS]
	for path in files:
		try:
			name, description, body = parse(path)
		except ValueError as exc:
			report["skipped"].append(f"{path.relative_to(root)}: {exc}")
			continue
		for reference in sorted(set(REFERENCE.findall(body))):
			report["warnings"].append(_("{0}: refers to {1}, which is not imported.").format(name, reference))
		existing = frappe.db.exists("Flow Skill", name)
		if existing and frappe.db.get_value("Flow Skill", name, "is_system_generated"):
			report["skipped"].append(_("{0}: an app ships a skill with this name.").format(name))
			continue
		own_skill = existing and frappe.db.get_value("Flow Skill", name, "owner") == frappe.session.user
		if existing and not overwrite and not own_skill:
			report["skipped"].append(_("{0}: a skill with this name already exists (not overwritten).").format(name))
			continue
		if existing and not frappe.has_permission("Flow Skill", "write", doc=name):
			report["skipped"].append(_("{0}: no permission to overwrite this skill.").format(name))
			continue
		doc = frappe.get_doc("Flow Skill", name) if existing else frappe.new_doc("Flow Skill")
		doc.update({"title": name, "description": description, "instructions": body})
		if not existing:
			doc.enabled = 1
		doc.save()
		report["updated" if existing else "imported"].append(name)
	return report


def parse(path: Path) -> tuple[str, str, str]:
	if path.stat().st_size > MAX_SKILL_BYTES:
		raise ValueError(_("SKILL.md is too large"))
	text = path.read_text(encoding="utf-8", errors="replace")
	match = FRONTMATTER.match(text)
	meta = {}
	if match:
		import yaml

		meta = yaml.safe_load(match.group(1)) or {}
		text = text[match.end() :]
	name = str(meta.get("name") or path.parent.name).strip()
	description = " ".join(str(meta.get("description") or "").split())
	if not name:
		raise ValueError(_("no name"))
	if not description:
		raise ValueError(_("no description in the frontmatter"))
	return name[:140], description[:MAX_DESCRIPTION], text.strip()


@frappe.whitelist(methods=["POST"])
def import_skills(git_url: str | None = None, zip_file_url: str | None = None, overwrite: bool = False) -> dict:
	require_permission("Flow Skill", "create")
	overwrite = bool(frappe.utils.cint(overwrite) if isinstance(overwrite, str) else overwrite)
	if git_url:
		return import_from_git(git_url, overwrite=overwrite)
	if zip_file_url:
		return import_from_zip(zip_file_url, overwrite=overwrite)
	frappe.throw(_("Give a git URL or a zip file."))
