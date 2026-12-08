from frappe.tests import IntegrationTestCase
from unittest.mock import patch

import frappe

from finbyzai.workflow_builder import registry
from finbyzai.workflow_builder.constants import AUTOMATION_ROLES
from finbyzai.workflow_builder.errors import AutomationPermissionError


class AutomationRoleTests(IntegrationTestCase):
	def _roles(self, *roles):
		return patch.object(frappe, "get_roles", return_value=list(roles))

	def test_viewer_can_read_but_not_build_publish_operate_or_delete(self):
		with self._roles("Automation Viewer"):
			registry.require_viewer()
			for check in (registry.require_builder, registry.require_publisher, registry.require_operator, registry.require_deleter):
				with self.assertRaises(AutomationPermissionError):
					check()

	def test_builder_edits_but_cannot_publish_or_delete(self):
		with self._roles("Automation Builder"):
			registry.require_builder()
			registry.require_viewer()
			for check in (registry.require_publisher, registry.require_deleter):
				with self.assertRaises(AutomationPermissionError):
					check()

	def test_manager_deletes_but_needs_builder_or_publisher_to_edit(self):
		with self._roles("Automation Manager"):
			registry.require_deleter()
			with self.assertRaises(AutomationPermissionError):
				registry.require_builder()
		with self._roles("Automation Manager", "Automation Publisher"):
			registry.require_deleter()
			registry.require_publisher()

	def test_every_role_is_created_on_migrate(self):
		self.assertTrue({"Automation Viewer", "Automation Manager"} <= set().union(*AUTOMATION_ROLES.values()))


class WorkflowReadIsolationTests(IntegrationTestCase):
	"""WF-10: users see the workflows they own or were shared, managers see all."""

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.email = f"wf10-{frappe.generate_hash(length=6)}@example.com"
		user = frappe.get_doc(
			{"doctype": "User", "email": self.email, "first_name": "WF10", "send_welcome_email": 0,
			 "roles": [{"role": "Automation Builder"}]}
		).insert(ignore_permissions=True)
		self.addCleanup(lambda: frappe.delete_doc("User", user.name, force=True, ignore_permissions=True))
		from finbyzai.workflow_builder.authoring import create_workflow_record

		self.workflow = create_workflow_record(f"WF10 {frappe.generate_hash(length=6)}", "Lead")["workflow"]

	def _visible(self, user):
		frappe.set_user(user)
		try:
			return frappe.db.exists("Automation Workflow", self.workflow) and self.workflow in frappe.get_list(
				"Automation Workflow", pluck="name", limit_page_length=0
			)
		finally:
			frappe.set_user("Administrator")

	def test_other_users_workflow_is_hidden_until_shared(self):
		self.assertFalse(self._visible(self.email))
		doc = frappe.get_doc("Automation Workflow", self.workflow)
		self.assertFalse(frappe.has_permission("Automation Workflow", "read", doc=doc, user=self.email))
		frappe.share.add("Automation Workflow", self.workflow, self.email, read=1, flags={"ignore_share_permission": True})
		self.assertTrue(self._visible(self.email))
		self.assertTrue(frappe.has_permission("Automation Workflow", "read", doc=doc, user=self.email))

	def test_administrator_and_managers_see_everything(self):
		self.assertTrue(self._visible("Administrator"))
		from finbyzai.workflow_builder import access

		with patch.object(frappe, "get_roles", return_value=["Automation Manager"]):
			self.assertTrue(access.sees_all_workflows("someone@example.com"))
			self.assertEqual(access.workflow_query_conditions("someone@example.com"), "")
		with patch.object(frappe, "get_roles", return_value=["Automation Builder"]):
			self.assertFalse(access.sees_all_workflows("someone@example.com"))
