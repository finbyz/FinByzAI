"""Rows that belong to a workflow follow read access to that workflow (WF-10)."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai import hooks
from finbyzai.workflow_builder import access


class WorkflowScopedAccessTests(IntegrationTestCase):
	def _roles(self, *roles):
		return patch.object(frappe, "get_roles", return_value=list(roles))

	def test_every_scoped_doctype_has_a_workflow_link_and_both_hooks(self):
		for doctype in hooks.WORKFLOW_SCOPED_DOCTYPES:
			df = frappe.get_meta(doctype).get_field("workflow")
			self.assertTrue(df and df.options == "Automation Workflow", doctype)
			self.assertEqual(
				hooks.permission_query_conditions[doctype],
				"finbyzai.workflow_builder.access.scoped_query_conditions",
			)
			self.assertEqual(
				hooks.has_permission[doctype], "finbyzai.workflow_builder.access.has_child_permission"
			)

	def test_an_operator_is_limited_to_their_own_and_shared_workflows(self):
		with self._roles("Automation Operator"):
			for doctype in hooks.WORKFLOW_SCOPED_DOCTYPES:
				condition = access.scoped_query_conditions("operator@example.com", doctype)
				self.assertIn(f"`tab{doctype}`.`workflow` IN", condition)
				self.assertIn("operator@example.com", condition)
				# The SQL must be valid on the real table.
				frappe.db.sql(f"select count(*) from `tab{doctype}` where {condition}")

	def test_rows_without_a_workflow_stay_visible(self):
		with self._roles("Automation Operator"):
			condition = access.scoped_query_conditions("operator@example.com", "Automation Incident")
		self.assertIn("`tabAutomation Incident`.`workflow` IS NULL", condition)

	def test_a_manager_sees_every_row(self):
		with self._roles("Automation Manager"):
			self.assertEqual(access.scoped_query_conditions("manager@example.com", "Automation Incident"), "")

	def test_a_single_row_follows_its_workflow(self):
		row = frappe._dict(workflow="WF-X")
		with patch.object(frappe.db, "get_value", return_value=frappe._dict(name="WF-X", owner="boss@example.com")):
			with self._roles("Automation Operator"), patch.object(access, "_share", return_value=None):
				self.assertFalse(access.has_child_permission(row, "read", user="operator@example.com"))
				self.assertTrue(access.has_child_permission(row, "write", user="operator@example.com"))
			with self._roles("Automation Operator"), patch.object(
				access, "_share", return_value=frappe._dict(read=1, write=0)
			):
				self.assertTrue(access.has_child_permission(row, "read", user="operator@example.com"))
