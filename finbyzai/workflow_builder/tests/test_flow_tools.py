from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.hub.flow_bridge import ToolContext
from finbyzai.workflow_builder import flow_tools


class TestFlowEnrollmentTool(IntegrationTestCase):
	def test_requires_user_confirmation_and_rejects_auto_approval(self):
		tool = flow_tools.enroll_in_workflow
		self.assertTrue(tool.requires_confirmation)
		self.assertTrue(tool.needs_user)
		user = frappe.session.user
		ctx = ToolContext(session_id="test-session", agent="test-agent", user=user)
		with (
			patch.object(flow_tools.registry, "require_operator"),
			patch.object(frappe.db, "get_value", return_value=frappe._dict(
				source="Manual", approval_mode="Auto-approve", owner=user,
			)),
			patch.object(flow_tools.api, "_manual_workflow") as manual_workflow,
			self.assertRaises(frappe.PermissionError),
		):
			tool(workflow="test-workflow", doctype="Lead", names=["lead"], ctx=ctx)
		manual_workflow.assert_not_called()

	def test_ask_mode_reuses_manual_enrollment_and_deduplicates_records(self):
		user = frappe.session.user
		ctx = ToolContext(session_id="test-session", agent="test-agent", user=user)
		workflow = frappe._dict(primary_doctype="Lead")
		with (
			patch.object(flow_tools.registry, "require_operator"),
			patch.object(frappe.db, "get_value", return_value=frappe._dict(
				source="Manual", approval_mode="Ask", owner=user,
			)),
			patch.object(flow_tools.api, "_manual_workflow", return_value=workflow),
			patch.object(flow_tools.api, "_enroll_records", return_value={"enrolled": 1}) as enroll,
		):
			result = flow_tools.enroll_in_workflow(
				workflow="test-workflow", doctype="Lead", names=["lead", "lead"], ctx=ctx,
			)
		self.assertEqual(result, {"enrolled": 1})
		self.assertEqual(enroll.call_args.args[:2], (workflow, ["lead"]))
