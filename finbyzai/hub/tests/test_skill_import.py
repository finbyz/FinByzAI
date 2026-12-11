"""AI-L7 regression test: import_folder must not overwrite or crash on an existing
non-system Flow Skill unless overwrite=True is passed explicitly."""

import tempfile
from pathlib import Path

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.hub import skill_import

SKILL_NAME = "hubtest-existing-skill"


def _write_skill_md(folder: Path, name: str, description: str, body: str):
	(folder / name).mkdir(parents=True, exist_ok=True)
	(folder / name / "SKILL.md").write_text(
		f"---\nname: {name}\ndescription: {description}\n---\n{body}\n"
	)


class TestSkillImport(IntegrationTestCase):
	def setUp(self):
		frappe.db.delete("Flow Skill", {"title": SKILL_NAME})
		frappe.get_doc({
			"doctype": "Flow Skill",
			"title": SKILL_NAME,
			"description": "original description",
			"instructions": "original instructions",
			"enabled": 1,
		}).insert(ignore_permissions=True)
		# Someone else's skill: a plain re-import must not overwrite it.
		frappe.db.set_value("Flow Skill", SKILL_NAME, "owner", "Guest", update_modified=False)

	def tearDown(self):
		frappe.db.delete("Flow Skill", {"title": SKILL_NAME})

	def test_existing_skill_is_skipped_without_overwrite(self):
		with tempfile.TemporaryDirectory() as tmp:
			folder = Path(tmp)
			_write_skill_md(folder, SKILL_NAME, "new description", "new instructions")
			report = skill_import.import_folder(folder)
		self.assertEqual(report["imported"], [])
		self.assertEqual(report["updated"], [])
		self.assertTrue(any(SKILL_NAME in entry for entry in report["skipped"]))
		self.assertEqual(frappe.db.get_value("Flow Skill", SKILL_NAME, "instructions"), "original instructions")

	def test_existing_skill_is_updated_when_overwrite_is_true(self):
		with tempfile.TemporaryDirectory() as tmp:
			folder = Path(tmp)
			_write_skill_md(folder, SKILL_NAME, "new description", "new instructions")
			report = skill_import.import_folder(folder, overwrite=True)
		self.assertEqual(report["updated"], [SKILL_NAME])
		self.assertEqual(frappe.db.get_value("Flow Skill", SKILL_NAME, "instructions"), "new instructions")

	def test_own_skill_is_updated_on_reimport_without_overwrite(self):
		frappe.db.set_value("Flow Skill", SKILL_NAME, "owner", frappe.session.user, update_modified=False)
		with tempfile.TemporaryDirectory() as tmp:
			folder = Path(tmp)
			_write_skill_md(folder, SKILL_NAME, "new description", "new instructions")
			report = skill_import.import_folder(folder)
		self.assertEqual(report["updated"], [SKILL_NAME])
		self.assertEqual(frappe.db.get_value("Flow Skill", SKILL_NAME, "instructions"), "new instructions")

	def test_a_new_skill_is_imported_without_overwrite(self):
		new_name = "hubtest-brand-new-skill"
		frappe.db.delete("Flow Skill", {"title": new_name})
		try:
			with tempfile.TemporaryDirectory() as tmp:
				folder = Path(tmp)
				_write_skill_md(folder, new_name, "fresh description", "fresh instructions")
				report = skill_import.import_folder(folder)
			self.assertEqual(report["imported"], [new_name])
		finally:
			frappe.db.delete("Flow Skill", {"title": new_name})
