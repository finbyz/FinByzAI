"""Engine registry tests, run against the sample engine in docs/sample_engine.

The sample app is put on the path and added to the installed apps, so its real hooks.py
and engine.py are read, without installing it on the site. Its Flow agent, tool and
trigger need a real install; see the sample's README.
"""

import sys
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import today

from finbyzai.hub import engines, registry
from finbyzai.workflow_builder import registry as workflow_registry

SAMPLE = "finbyzai_sample_engine"
SAMPLE_PATH = str(Path(frappe.get_app_path("finbyzai")).parent / "docs" / "sample_engine")
NODE = f"action.{SAMPLE}.word_count"


class EngineTestCase(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("hub_engine_test")
		self.addCleanup(frappe.db.rollback, save_point="hub_engine_test")
		if SAMPLE_PATH not in sys.path:
			sys.path.insert(0, SAMPLE_PATH)
			self.addCleanup(sys.path.remove, SAMPLE_PATH)
		apps = [app for app in frappe.get_installed_apps() if app != SAMPLE] + [SAMPLE]
		self.enterContext(patch("frappe.get_installed_apps", return_value=apps))
		engines.clear_cache()
		self.addCleanup(engines.clear_cache)
		self.addCleanup(frappe.set_user, "Administrator")


class TestEngineRegistry(EngineTestCase):
	def test_sync_lists_the_engine_and_its_pieces(self):
		engines.sync()
		doc = frappe.get_doc("FinByzAI Engine", SAMPLE)
		self.assertEqual((doc.title, doc.version, doc.requires_finbyzai), ("Sample Engine", "16.0.0", ">=16.1"))
		pieces = frappe.parse_json(doc.pieces)
		self.assertEqual(pieces["workflow_steps"], [NODE])
		self.assertEqual(pieces["ai_functions"], ["sample_note_title"])
		self.assertEqual(pieces["prompts"], ["sample_note_title"])
		self.assertEqual(pieces["studio_pages"], ["sample-engine"])
		if frappe.db.exists("DocType", "Sample Engine Settings"):  # the app is installed
			self.assertEqual(doc.status, "OK", doc.last_error)
		else:  # its settings DocType is missing: shown, not fatal
			self.assertEqual(doc.status, "Error")
			self.assertIn("Sample Engine Settings", doc.last_error)
		# finbyzai itself is not an engine
		self.assertFalse(frappe.db.exists("FinByzAI Engine", "finbyzai"))

	def test_engine_step_reaches_the_workflow_catalog_and_runs(self):
		definition = workflow_registry.get_node_definition(NODE)
		self.assertEqual(definition["engine"], SAMPLE)
		self.assertEqual(definition["output_paths"], ["words"])
		executor = frappe.get_attr(definition["executor"])
		record = frappe._dict(name="NOTE-1", title="Gate pass")
		result = executor(None, None, {"config": {"text": "{{ doc.title }} for {{ doc.name }}"}}, record, record, {})
		self.assertEqual(result, {"status": "COMPLETE", "output": {"words": 4}})

	def test_functions_and_prompts_sync_with_the_engine_name(self):
		registry.sync()
		self.assertEqual(frappe.db.get_value("AI Function", "sample_note_title", "engine"), SAMPLE)
		self.assertEqual(frappe.db.get_value("AI Prompt", "sample_note_title", "engine"), SAMPLE)

	def test_an_engine_needing_a_newer_hub_is_skipped(self):
		with patch.object(engines, "hub_version", return_value="16.0.5"):
			engines.sync()
			doc = frappe.get_doc("FinByzAI Engine", SAMPLE)
			self.assertEqual(doc.status, "Needs newer hub")
			self.assertIn(">=16.1", doc.last_error)
			engines.clear_cache()
			self.assertFalse(engines.is_active(SAMPLE))
			self.assertIsNone(workflow_registry.get_node_definition(NODE))
			frappe.db.delete("AI Function", "sample_note_title")  # as on a site that never synced it
			registry.sync()
			self.assertFalse(frappe.db.exists("AI Function", "sample_note_title"))
			self.assertEqual(engines.studio_pages(), [])

	def test_switched_off_engine_is_skipped(self):
		engines.sync()
		doc = frappe.get_doc("FinByzAI Engine", SAMPLE)
		doc.enabled = 0
		doc.version = "99"  # only Enabled may change
		doc.save()
		self.assertEqual(frappe.db.get_value("FinByzAI Engine", SAMPLE, "version"), "16.0.0")
		self.assertIsNone(workflow_registry.get_node_definition(NODE))
		doc.enabled = 1
		doc.save()
		self.assertIsNotNone(workflow_registry.get_node_definition(NODE))

	def test_bad_pieces_are_refused(self):
		with self.assertRaises(engines.EngineError):
			engines.check_node(SAMPLE, {"type": "action.word_count", "label": "x", "executor": "x.y"})
		with self.assertRaises(engines.EngineError):
			engines.check_page(SAMPLE, {"route": "x", "label": "x", "module": "/assets/finbyzai/js/x.js"})
		with self.assertRaises(engines.EngineError):
			engines.check_page(SAMPLE, {"route": "../x", "label": "x", "module": f"/assets/{SAMPLE}/x.js"})
		self.assertEqual(engines.version_problem(None), None)
		self.assertIn("not a version range", engines.version_problem("seventeen"))

	def test_studio_pages_follow_roles(self):
		outsider = make_user("hub-engine-outsider@example.com", ["Website Manager"])
		self.assertEqual(engines.studio_pages(outsider), [])
		user = make_user("hub-engine-viewer@example.com", ["FinByzAI User"])
		self.assertEqual([p["route"] for p in engines.studio_pages(user)], ["sample-engine"])

	def test_spend_this_month_comes_from_the_ledger(self):
		engines.sync()
		for cost in (0.25, 0.5):
			frappe.get_doc(
				{"doctype": "AI Call", "source": "AI Function", "status": "Success", "engine": SAMPLE, "cost": cost, "call_date": today()}
			).insert(ignore_permissions=True)
		engines.refresh_spend()
		self.assertAlmostEqual(frappe.db.get_value("FinByzAI Engine", SAMPLE, "spend_this_month"), 0.75)

	def test_list_engines_for_studio(self):
		engines.sync()
		user = make_user("hub-engine-viewer@example.com", ["FinByzAI User"])
		frappe.set_user(user)
		rows = engines.list_engines()
		row = next(r for r in rows if r.app == SAMPLE)
		self.assertEqual([p["route"] for p in row.studio_pages], ["sample-engine"])


class TestServiceUser(EngineTestCase):
	def test_service_user_has_only_its_roles_and_cannot_log_in(self):
		from finbyzai.workflow_builder.flow_steps import run_as_problems

		email = engines.ensure_service_user(SAMPLE, ["FinByzAI User", "Accounts User", "Desk User"])
		self.assertEqual(email, "finbyzai-sample-engine@engines.finbyzai.invalid")
		user = frappe.get_doc("User", email)
		self.assertEqual({r.role for r in user.roles}, {"FinByzAI User", "Accounts User"})
		self.assertEqual((user.enabled, user.user_type, user.restrict_ip), (1, "System User", "0.0.0.0"))
		self.assertFalse(frappe.db.sql("select 1 from __Auth where doctype='User' and name=%s and fieldname='password'", email))
		self.assertEqual(run_as_problems(email), [])
		# called again with fewer roles: the extra one goes
		engines.ensure_service_user(SAMPLE, ["FinByzAI User"])
		self.assertEqual(set(frappe.get_roles(email)) - engines.AUTOMATIC_ROLES, {"FinByzAI User"})

	def test_service_user_refuses_admin_roles(self):
		for roles in (["System Manager"], ["Administrator"], [], ["No Such Role"]):
			with self.assertRaises(frappe.ValidationError, msg=roles):
				engines.ensure_service_user(SAMPLE, roles)
		with self.assertRaises(frappe.ValidationError):
			engines.ensure_service_user("Bad Name", ["FinByzAI User"])


def make_user(email: str, roles: list[str]) -> str:
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": "Viewer", "send_welcome_email": 0, "roles": [{"role": r} for r in roles]}
		).insert(ignore_permissions=True)
	return email
