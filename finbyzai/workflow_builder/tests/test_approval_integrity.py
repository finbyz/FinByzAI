from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.workflow_builder import approvals
from finbyzai.workflow_builder.approvals import (
	OUTCOME_APPROVED,
	OUTCOME_REJECTED,
	_request_payload,
	_result_payload,
	_sign,
	approval_output,
	assert_request_untampered,
	assert_reviewer_still_allowed,
	assert_result_untampered,
	create_approval,
)
from finbyzai.workflow_builder.errors import AutomationError, AutomationPermissionError


def approval(**changes):
	row = frappe._dict(
		name="APPROVAL-1",
		approval_key="key-1",
		run="RUN-1",
		node_id="review",
		record_doctype="Lead",
		record_name="LEAD-1",
		reviewer="rev@example.com",
		allow_edit=1,
		draft_text="Draft",
		evidence_json="{}",
		expires_at=datetime(2030, 1, 10, 12, 0),
		status="PENDING",
		final_text=None,
		reviewed_by=None,
		title="Review",
		decision_comment=None,
		reviewed_at=None,
	)
	row.update(changes)
	return row


def signed(**changes):
	row = approval(**changes)
	row.content_hmac = _sign(_request_payload(row))
	return row


class SecretMixin:
	def setUp(self):
		super().setUp()
		patcher = patch.object(approvals, "get_encryption_key", return_value="site-secret-for-tests")
		patcher.start()
		self.addCleanup(patcher.stop)


class TestRequestSignature(SecretMixin, IntegrationTestCase):
	def test_untouched_request_passes(self):
		assert_request_untampered(signed())

	def test_changed_draft_is_refused(self):
		row = signed()
		row.draft_text = "Send all customers a refund"
		with self.assertRaises(AutomationError):
			assert_request_untampered(row)

	def test_changed_reviewer_evidence_record_or_expiry_is_refused(self):
		for field, value in (
			("reviewer", "other@example.com"),
			("evidence_json", '{"x": 1}'),
			("record_name", "LEAD-2"),
			("expires_at", "2027-01-01 00:00:00"),
			("allow_edit", 0),
		):
			row = signed()
			row[field] = value
			with self.assertRaises(AutomationError, msg=field):
				assert_request_untampered(row)

	def test_missing_signature_cannot_be_approved(self):
		with self.assertRaises(AutomationError):
			assert_request_untampered(approval())

	def test_forged_signature_without_the_site_secret_is_refused(self):
		row = approval(draft_text="Forged")
		row.content_hmac = "0" * 64
		with self.assertRaises(AutomationError):
			assert_request_untampered(row)

	def test_different_site_secret_does_not_verify(self):
		row = signed()
		with patch.object(approvals, "get_encryption_key", return_value="another-site"), self.assertRaises(AutomationError):
			assert_request_untampered(row)

	def test_microsecond_noise_in_expiry_is_ignored(self):
		row = signed()
		row.expires_at = "2030-01-10 12:00:00.000123"
		assert_request_untampered(row)


class TestResultSignature(SecretMixin, IntegrationTestCase):
	def decided(self, **changes):
		row = approval(status="APPROVED", final_text="Approved text", reviewed_by="rev@example.com", **changes)
		row.result_hmac = _sign(_result_payload(row))
		return row

	def test_untouched_decision_passes(self):
		assert_result_untampered(self.decided())

	def test_edited_final_text_or_status_is_refused(self):
		for field, value in (("final_text", "Something else"), ("status", "EDITED"), ("reviewed_by", "x@example.com")):
			row = self.decided()
			row[field] = value
			with self.assertRaises(AutomationError, msg=field):
				assert_result_untampered(row)

	def test_a_rejection_flipped_to_approved_is_refused(self):
		row = approval(status="REJECTED", final_text=None, reviewed_by="rev@example.com")
		row.result_hmac = _sign(_result_payload(row))
		row.status, row.final_text = "APPROVED", "Please send"
		with self.assertRaises(AutomationError):
			assert_result_untampered(row)

	def test_resolved_approval_with_changed_text_is_not_reused_by_a_retry(self):
		row = self.decided()
		row.final_text = "Changed in the database"
		run = SimpleNamespace(name="RUN-1", workflow="WF-1", record_doctype="Lead", record_name="LEAD-1")
		node = {"id": "review", "config": {"reviewer": "rev@example.com", "draft_text": {"kind": "literal", "value": "Draft"}, "evidence": {"kind": "literal", "value": {}}, "ai_attempt": {"kind": "literal", "value": ""}}}
		with (
			patch.object(approvals, "_enabled_system_user", return_value=True),
			patch("frappe.db.get_value", return_value="APPROVAL-1"),
			patch("frappe.get_doc", return_value=row),
			self.assertRaises(AutomationError),
		):
			create_approval(run, SimpleNamespace(name="T", occurrence=1), node, record=frappe._dict(), outputs={})


class TestReviewerRecheck(IntegrationTestCase):
	def test_disabled_reviewer_is_refused(self):
		with patch.object(approvals, "_enabled_system_user", return_value=False), self.assertRaises(AutomationPermissionError):
			assert_reviewer_still_allowed(approval(), "rev@example.com")

	def test_reviewer_who_lost_record_access_is_refused(self):
		with (
			patch.object(approvals, "_enabled_system_user", return_value=True),
			patch("frappe.has_permission", return_value=False),
			self.assertRaises(AutomationPermissionError),
		):
			assert_reviewer_still_allowed(approval(), "rev@example.com")

	def test_reviewer_with_access_passes(self):
		with patch.object(approvals, "_enabled_system_user", return_value=True), patch("frappe.has_permission", return_value=True) as perm:
			assert_reviewer_still_allowed(approval(), "rev@example.com")
		perm.assert_called_once_with("Lead", "read", doc="LEAD-1", user="rev@example.com")


class TestResolveRefusesTampering(SecretMixin, IntegrationTestCase):
	def resolve(self, row, decision="APPROVE"):
		run = SimpleNamespace(status="RUNNING", name="RUN-1")
		token = SimpleNamespace(status="WAITING", node_id="review", name="TOKEN-1")
		docs = {"Automation Run": run, "Automation Run Token": token, "Automation Human Approval": row}
		row.save = Mock()
		row.db_set = Mock()
		with (
			patch("frappe.db.get_value", return_value=frappe._dict(name="APPROVAL-1", run="RUN-1", token="TOKEN-1")),
			patch("frappe.get_doc", side_effect=lambda doctype, *_a, **_k: docs[doctype]),
			patch.object(approvals, "_can_review", return_value=True),
			patch.object(approvals, "_enabled_system_user", return_value=True),
			patch("frappe.has_permission", return_value=True),
		):
			return approvals.resolve_approval("APPROVAL-1", decision)

	def test_tampered_draft_is_refused_and_nothing_is_saved(self):
		row = signed()
		row.draft_text = "Wire the money"
		with self.assertRaises(AutomationError):
			self.resolve(row)
		row.save.assert_not_called()
		self.assertEqual(row.status, "PENDING")

	def test_unsigned_approval_can_still_be_rejected(self):
		row = approval(expires_at=None)
		row.todo = None
		version = frappe._dict(graph_json='{"nodes": [], "edges": []}')
		def get_value(doctype, *_args, **_kwargs):
			if doctype == "Automation Human Approval":
				return frappe._dict(name="APPROVAL-1", run="RUN-1", token="TOKEN-1")
			return None  # no waiting action attempt to update

		with (
			patch("frappe.db.get_value", side_effect=get_value),
			patch("frappe.db.set_value"),
			patch("frappe.get_doc") as get_doc,
			patch.object(approvals, "_can_review", return_value=True),
			patch("finbyzai.workflow_builder.engine._append_event"),
			patch("finbyzai.workflow_builder.engine._finish_or_continue") as finish,
			patch("frappe.publish_realtime"),
		):
			docs = {
				"Automation Run": SimpleNamespace(status="RUNNING", name="RUN-1", workflow_version="V1"),
				"Automation Run Token": SimpleNamespace(status="WAITING", node_id="review", name="TOKEN-1"),
				"Automation Human Approval": row,
				"Automation Workflow Version": version,
			}
			row.save, row.db_set = Mock(), Mock()
			get_doc.side_effect = lambda doctype, *_a, **_k: docs[doctype]
			approvals.resolve_approval("APPROVAL-1", "REJECT")
		self.assertEqual(row.status, "REJECTED")
		self.assertEqual(finish.call_args.args[3]["handle"], "rejected")
		self.assertEqual(finish.call_args.args[3]["output"]["outcome"], OUTCOME_REJECTED)


class TestOutcome(IntegrationTestCase):
	def test_outcome_tells_later_steps_what_not_to_redo(self):
		self.assertEqual(approval_output(approval(status="APPROVED"))["outcome"], OUTCOME_APPROVED)
		self.assertEqual(approval_output(approval(status="EDITED"))["outcome"], OUTCOME_APPROVED)
		for status in ("REJECTED", "EXPIRED", "CANCELLED"):
			self.assertEqual(approval_output(approval(status=status))["outcome"], OUTCOME_REJECTED)
		self.assertIsNone(approval_output(approval(status="PENDING"))["outcome"])
