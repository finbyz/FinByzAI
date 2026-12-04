import gzip
import json
import os
import stat

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.hub import retired_export


class TestRetiredExport(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("retired_export_test")
		self.addCleanup(frappe.db.rollback, save_point="retired_export_test")

	def test_export_is_private_complete_and_has_no_keys(self):
		name = retired_export.export()
		file = frappe.get_doc("File", name)
		path = file.get_full_path()
		self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
		self.assertTrue(file.is_private)
		self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
		with gzip.open(path, "rt", encoding="utf-8") as handle:
			data = json.load(handle)
		for doctype in retired_export.PARENTS:
			if frappe.db.exists("DocType", doctype):
				self.assertEqual(len(data["doctypes"][doctype]), frappe.db.count(doctype), doctype)
		for row in data["doctypes"].get("LLM Provider", []):
			self.assertNotIn("api_key", row)
		agents_with_tools = [row for row in data["doctypes"].get("AI Agent", []) if row.get("tools")]
		if frappe.db.count("AI Agent Tool"):
			self.assertTrue(agents_with_tools)
		# messages of agents are inside the agents, not repeated
		self.assertFalse([row for row in data["doctypes"].get("Chat Message", []) if row["parenttype"] == "AI Agent"])
		self.assertEqual(retired_export.latest_export(), name)

	def test_secret_names(self):
		match = retired_export.SECRET_NAME.search
		self.assertTrue(all(match(name) for name in ("api_key", "client_secret", "access_token", "password")))
		self.assertFalse(any(match(name) for name in ("max_tokens", "tool_key", "token_count_x")))
