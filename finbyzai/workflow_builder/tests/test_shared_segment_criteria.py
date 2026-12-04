import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.workflow_builder import authoring, events, existing_enrollment
from finbyzai.workflow_builder.principal import preview_principal
from finbyzai.workflow_builder.schema import evaluate_expression, validate_expression, condition_fields
from finbyzreach import segment_service


class TestSharedSegmentCriteria(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")

	def segment(self):
		marker = frappe.generate_hash(length=8)
		contact = frappe.get_doc({"doctype": "Contact", "first_name": marker, "designation": f"Solar {marker}"}).insert()
		expression = {"operator": "AND", "conditions": [
			["Contact", "designation", "like", f"Solar {marker}%"],
			{"kind": "relative_date", "field": "creation", "comparison": "within_last", "amount": 30, "unit": "days"},
		]}
		segment = frappe.get_doc({"doctype": "Reach Segment", "segment_name": f"WF13 {marker}",
			"audience_doctype": "Contact", "segment_type": "Active", "filter_expression_json": json.dumps(expression),
			"filter_groups_json": "[]"}).insert()
		condition = {"kind": "predicate", "field": "name", "operator": "in_segment", "value": segment.name}
		return segment, contact, condition

	def test_record_criteria_and_publish_preview_use_the_segment_engine(self):
		segment, contact, condition = self.segment()
		self.assertEqual(validate_expression(condition), [])
		self.assertEqual(condition_fields(condition), set())
		with preview_principal("Administrator"):
			self.assertTrue(evaluate_expression(condition, contact))
		contact.designation = "Other"
		contact.save()
		with preview_principal("Administrator"):
			self.assertFalse(evaluate_expression(condition, contact))
		contact.designation = "Solar " + contact.first_name
		contact.save()
		created = authoring.create_workflow_record("Shared segment engine", "Contact", trigger_type="trigger.filter_criteria")
		created["graph"]["nodes"][0]["config"] = {"condition": condition}
		self.assertTrue(authoring.save_workflow_draft(created["workflow"], 0, created["graph"])["valid"])
		matches = existing_enrollment.matching_records(created["workflow"], "Contact", created["graph"], "Administrator")
		self.assertEqual(matches["names"], [contact.name])
		self.assertEqual(segment_service._FILTER_USER.get(), None)

	def test_filters_check_the_execution_user_without_changing_the_session(self):
		segment, _contact, _condition = self.segment()
		email = f"wf13-viewer-{frappe.generate_hash(length=8)}@example.com"
		frappe.get_doc({"doctype": "User", "email": email, "first_name": "WF13 Viewer", "send_welcome_email": 0,
			"roles": [{"role": "Automation Viewer"}]}).insert(ignore_permissions=True)
		with self.assertRaises(frappe.PermissionError):
			segment_service.workflow_condition_query(segment.name, "Contact", email)
		self.assertEqual(frappe.session.user, "Administrator")
		self.assertIsNone(segment_service._FILTER_USER.get())

	def test_enrolment_snapshot_keeps_the_original_segment_result(self):
		from finbyzai.workflow_builder.engine import _snapshot_record
		_segment, contact, condition = self.segment()
		graph = {"nodes": [{"type": "trigger.filter_criteria", "config": {"condition": condition}}]}
		with preview_principal("Administrator"):
			snapshot = _snapshot_record(contact, graph, {})
		contact.designation = "No longer Solar"
		contact.save()
		with preview_principal("Administrator"):
			self.assertFalse(evaluate_expression(condition, contact))
			self.assertTrue(evaluate_expression(condition, frappe._dict(snapshot)))

	def test_linked_segment_entry_can_enrol_a_criteria_workflow(self):
		segment, contact, condition = self.segment()
		created = authoring.create_workflow_record("Criteria on segment change", "Contact", trigger_type="trigger.filter_criteria")
		created["graph"]["nodes"][0]["config"] = {"condition": condition}
		authoring.save_workflow_draft(created["workflow"], 0, created["graph"])
		authoring.publish_workflow(created["workflow"], 1)
		with patch("finbyzai.workflow_builder.engine.workflow_runtime_allowed", return_value=True):
			result = events.signal_business_event("crm.segment.entered", {"segment": segment.name, "event_id": "linked-change"},
				record_doctype="Contact", record_name=contact.name)
		self.assertIn(created["workflow"], [row["workflow"] for row in result["enrolled"]])

	def test_archived_and_wrong_object_segments_are_rejected(self):
		segment, _contact, _condition = self.segment()
		with self.assertRaises(frappe.ValidationError):
			segment_service.workflow_condition_query(segment.name, "Lead", "Administrator")
		frappe.db.set_value("Reach Segment", segment.name, "archived", 1)
		with self.assertRaises(frappe.ValidationError):
			segment_service.workflow_condition_query(segment.name, "Contact", "Administrator")
