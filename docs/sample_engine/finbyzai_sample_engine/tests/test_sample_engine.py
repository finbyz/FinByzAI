"""Run on a site where this app is installed:
bench --site SITE run-tests --module finbyzai_sample_engine.tests.test_sample_engine"""

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai_sample_engine.engine import APP, service_user


class TestSampleEngine(IntegrationTestCase):
	def test_registry_lists_the_engine(self):
		doc = frappe.get_doc("FinByzAI Engine", APP)
		self.assertEqual(doc.status, "OK", doc.last_error)
		self.assertEqual(doc.service_user, service_user())
		pieces = frappe.parse_json(doc.pieces)
		self.assertIn(f"action.{APP}.word_count", pieces["workflow_steps"])
		self.assertIn("sample-engine", pieces["studio_pages"])

	def test_flow_pieces_are_synced(self):
		self.assertTrue(frappe.db.exists("Flow Tool", f"{APP}/note_word_count"))
		if frappe.db.exists("Flow Agent", f"{APP}/note_helper"):  # needs a chat model on the site
			trigger = frappe.get_doc("Flow Trigger", f"{APP}/summarise_tagged_note")
			self.assertEqual(trigger.run_as, service_user())

	def test_ai_function_is_registered(self):
		self.assertEqual(frappe.db.get_value("AI Function", "sample_note_title", "engine"), APP)
