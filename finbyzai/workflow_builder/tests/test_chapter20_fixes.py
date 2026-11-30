"""Chapter 20 client feedback: workflows without a draft (WF-02, WF-09), contact merge (WF-24),
default e-mail recipient (WF-08)."""

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.workflow_builder.authoring import create_workflow_record, get_workflow_draft
from finbyzai.workflow_builder.engine import _copy_contact_data, _merge_survivor
from finbyzai.workflow_builder.registry import node_catalog


class TestWorkflowDraftAlwaysExists(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")

	def test_workflow_added_from_the_desk_form_can_be_opened(self):
		workflow = frappe.get_doc(
			{
				"doctype": "Automation Workflow",
				"title": "Desk form workflow",
				"primary_doctype": "Lead",
				"status": "DRAFT",
				"execution_user": "Administrator",
				"state_version": 0,
				"latest_version": 0,
			}
		).insert()
		self.assertTrue(frappe.db.exists("Automation Workflow Draft", {"workflow": workflow.name}))
		draft = get_workflow_draft(workflow.name)["draft"]
		self.assertEqual(draft["graph"]["nodes"][0]["type"], "trigger.manual")

	def test_a_lost_draft_is_recreated_when_the_workflow_is_opened(self):
		created = create_workflow_record("Lost draft", "Lead")
		frappe.db.delete("Automation Workflow Draft", {"workflow": created["workflow"]})
		draft = get_workflow_draft(created["workflow"])["draft"]
		self.assertEqual(draft["graph"]["primary_doctype"], "Lead")

	def test_create_keeps_the_chosen_trigger_and_one_draft(self):
		created = create_workflow_record("Chosen trigger", "Lead", trigger_type="trigger.document_insert")
		self.assertEqual(created["graph"]["nodes"][0]["type"], "trigger.document_insert")
		self.assertEqual(frappe.db.count("Automation Workflow Draft", {"workflow": created["workflow"]}), 1)


class TestContactMerge(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")

	def contact(self, first_name, email=None, phone=None, **values):
		doc = frappe.get_doc({"doctype": "Contact", "first_name": first_name, **values})
		if email:
			doc.append("email_ids", {"email_id": email, "is_primary": 1})
		if phone:
			doc.append("phone_nos", {"phone": phone, "is_primary_phone": 1})
		return doc.insert(ignore_permissions=True)

	def test_the_older_contact_is_kept_by_default(self):
		older = self.contact("Older", "merge-a@example.com")
		newer = self.contact("Newer", "merge-a@example.com")
		frappe.db.set_value("Contact", older.name, "creation", "2020-01-01 00:00:00", update_modified=False)
		self.assertEqual(_merge_survivor(newer.name, older.name, "oldest"), (older.name, newer.name))
		self.assertEqual(_merge_survivor(older.name, newer.name, "oldest"), (older.name, newer.name))
		self.assertEqual(_merge_survivor(older.name, newer.name, "newest"), (newer.name, older.name))
		self.assertEqual(_merge_survivor(newer.name, older.name, "enrolled"), (newer.name, older.name))
		self.assertEqual(_merge_survivor(newer.name, older.name, "match"), (older.name, newer.name))

	def test_phone_and_empty_fields_of_the_removed_contact_are_kept(self):
		kept = self.contact("Kept", "merge-b@example.com")
		removed = self.contact("Removed", "merge-b@example.com", phone="+41791234567", designation="CEO")
		copied = _copy_contact_data(kept.name, removed.name)
		kept.reload()
		self.assertIn("+41791234567", [row.phone for row in kept.phone_nos])
		self.assertEqual(kept.phone, "+41791234567")  # becomes primary: the kept contact had no phone
		self.assertEqual(kept.designation, "CEO")
		self.assertEqual(len(kept.email_ids), 1)  # the shared address is not duplicated
		self.assertIn("designation", copied["fields"])
		self.assertNotIn("first_name", copied["fields"])  # a filled field is never overwritten


class TestSendEmailDefaultRecipient(IntegrationTestCase):
	def test_new_send_email_step_goes_to_the_record_email(self):
		step = next(node for node in node_catalog(primary_doctype="Lead") if node["type"] == "action.send_email")
		self.assertEqual(step["default_config"]["recipient"], {"kind": "record_field", "field": "email_id"})
