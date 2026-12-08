import inspect

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai import permission_messages
from finbyzai.workflow_builder import registry
from finbyzai.workflow_builder.errors import AutomationPermissionError


def _plain(message: str) -> str:
	return frappe.utils.strip_html(message.replace("<br>", " "))


class TestPermissionMessages(IntegrationTestCase):
	def tearDown(self):
		frappe.set_user("Administrator")

	def test_message_names_the_missing_permission_and_who_to_ask(self):
		text = _plain(permission_messages.build_message("Knowledge Base", "write", doc="Manuals"))

		self.assertIn("You cannot change", text)
		self.assertIn("Your account has no Write permission on", text)
		self.assertIn("Ask your administrator to grant you access.", text)

	def test_role_refusal_is_plain_text_for_the_workflow_app(self):
		text = permission_messages.role_refusal_text("edit workflows", {"Automation Builder", "System Manager"})

		self.assertNotIn("<", text)
		self.assertEqual(
			text,
			"You cannot edit workflows. This needs one of these roles: Automation Builder, System Manager. "
			"Ask your administrator to grant you access.",
		)

	def test_workflow_capability_refusal_says_what_to_do(self):
		frappe.set_user("Guest")
		for call, action in (
			(registry.require_builder, "edit workflows"),
			(registry.require_publisher, "publish workflows"),
			(registry.require_operator, "run, cancel or retry workflows"),
			(registry.require_deleter, "delete workflows"),
			(registry.require_viewer, "open Automation workflows"),
		):
			with self.assertRaises(AutomationPermissionError) as raised:
				call()
			message = str(raised.exception)
			self.assertIn(f"You cannot {action}", message)
			self.assertIn("Ask your administrator to grant you access.", message)
			self.assertNotIn("required Automation", message)

	def test_paid_doc_methods_need_write(self):
		from finbyzai.ai.doctype.ai_agent.ai_agent import AIAgent
		from finbyzai.ai.doctype.gemini_cache.gemini_cache import GeminiCache

		# Core only checks Read before a doc method runs, so each method must check Write itself.
		for method in (AIAgent.test_agent, GeminiCache.update_cache):
			self.assertIn('check_doc_permission(self, "write"', inspect.getsource(method))

	def test_dead_letter_buttons_call_the_whitelisted_methods(self):
		path = frappe.get_app_path(
			"finbyzai", "workflow_builder", "doctype", "automation_dead_letter", "automation_dead_letter_list.js"
		)
		source = open(path).read()

		self.assertIn("finbyzai.workflow_builder.api.bulk_retry_dead_letters", source)
		self.assertIn("finbyzai.workflow_builder.api.bulk_discard_dead_letters", source)
		self.assertNotIn("workflow_builder.observability.bulk_", source)
		self.assertIn("dead_letter_ids", source)
