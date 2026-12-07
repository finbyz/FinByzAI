import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.workflow_builder import collaboration
from finbyzai.workflow_builder.authoring import create_workflow_record, save_workflow_draft
from finbyzai.workflow_builder import access, api, authoring
from finbyzai.workflow_builder.errors import AutomationPermissionError


class TestAutomationCollaboration(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")

	def _user(self, role="Automation Builder"):
		email = f"wf-access-{frappe.generate_hash(length=8)}@example.com"
		frappe.get_doc({"doctype": "User", "email": email, "first_name": "Workflow access", "send_welcome_email": 0,
			"roles": [{"role": role}]}).insert(ignore_permissions=True)
		return email

	def test_read_only_share_overrides_builder_and_publisher_roles(self):
		user = self._user("Automation Publisher")
		created = create_workflow_record("Read-only override", "Lead")
		collaboration.set_workflow_access(created["workflow"], user, "read")
		writable = create_workflow_record("Writable other workflow", "Lead")
		collaboration.set_workflow_access(writable["workflow"], user, "edit")
		frappe.set_user(user)
		workflow = frappe.get_doc("Automation Workflow", created["workflow"])
		self.assertTrue(workflow.has_permission("read"))
		self.assertFalse(workflow.has_permission("write"))
		draft = frappe.get_doc("Automation Workflow Draft", {"workflow": workflow.name})
		self.assertFalse(draft.has_permission("write"))
		draft.workflow = writable["workflow"]
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be moved"):
			draft.save()
		self.assertFalse(access.capabilities(workflow)["publish"])
		for operation in (
			lambda: save_workflow_draft(workflow.name, 0, created["graph"]),
			lambda: authoring.publish_workflow(workflow.name, 0),
			lambda: authoring.set_workflow_folder(workflow.name, ""),
			lambda: authoring.delete_workflow_record(workflow.name),
		):
			with self.assertRaises((frappe.PermissionError, AutomationPermissionError)):
				operation()

	def test_delete_grant_is_scoped_and_revoked_when_changed_to_edit(self):
		user = self._user("Automation Viewer")
		created = create_workflow_record("Scoped delete", "Lead")
		other = create_workflow_record("No delete grant", "Lead")
		result = collaboration.set_workflow_access(created["workflow"], user, "delete")
		self.assertEqual(result["rows"][0]["delete"], 1)
		collaboration.set_workflow_access(created["workflow"], user, "edit")
		frappe.set_user(user)
		with self.assertRaises(AutomationPermissionError):
			authoring.delete_workflow_record(created["workflow"])
		frappe.set_user("Administrator")
		collaboration.set_workflow_access(created["workflow"], user, "delete")
		frappe.set_user(user)
		with self.assertRaises((frappe.PermissionError, AutomationPermissionError)):
			authoring.delete_workflow_record(other["workflow"])
		self.assertTrue(api.delete_workflow(workflow_id=created["workflow"])["deleted"])

	def test_editor_cannot_grant_themselves_delete_or_change_access(self):
		user = self._user()
		created = create_workflow_record("No access escalation", "Lead")
		collaboration.set_workflow_access(created["workflow"], user, "edit")
		frappe.set_user(user)
		with self.assertRaises(AutomationPermissionError):
			collaboration.set_workflow_access(created["workflow"], user, "delete")
		workflow = frappe.get_doc("Automation Workflow", created["workflow"])
		workflow.delete_access_json = frappe.as_json([user])
		with self.assertRaises(AutomationPermissionError):
			workflow.save()

	def test_per_user_edit_grant_does_not_grant_publish(self):
		user = self._user("Automation Viewer")
		created = create_workflow_record("User-specific edit", "Lead")
		collaboration.set_workflow_access(created["workflow"], user, "edit")
		frappe.set_user(user)
		api.registry.require_builder()
		self.assertTrue(authoring.save_workflow_draft(created["workflow"], 0, created["graph"])["valid"])
		with self.assertRaises(AutomationPermissionError):
			api.publish(workflow_id=created["workflow"], draft_revision=1)

	def test_step_comment_lifecycle_is_outside_the_runtime_graph(self):
		created = create_workflow_record("Commented workflow", "Lead")
		before = frappe.db.get_value("Automation Workflow Draft", {"workflow": created["workflow"]}, "graph_hash")
		comment = collaboration.create_comment(created["workflow"], "Please review this trigger", step_id="trigger-1")
		rows = collaboration.list_comments(created["workflow"])["rows"]
		self.assertEqual(rows[0].name, comment["name"])
		self.assertFalse(rows[0].resolved)
		collaboration.set_comment_resolved(comment["name"], True)
		self.assertTrue(collaboration.list_comments(created["workflow"])["rows"][0].resolved)
		self.assertEqual(frappe.db.get_value("Automation Workflow Draft", {"workflow": created["workflow"]}, "graph_hash"), before)

	def test_connections_are_derived_from_the_current_draft(self):
		created = create_workflow_record("Connected workflow", "Lead")
		graph = created["graph"]
		graph["nodes"].append({
			"id": "email",
			"type": "action.send_email",
			"type_version": 2,
			"config": {"content_mode": "template", "email_template": "Welcome", "sender_email": "sales@example.com", "subscription_topic": "Product Updates", "recipient": {"kind": "literal", "value": "test@example.com"}},
		})
		graph["nodes"].append({
			"id": "asana",
			"type": "action.asana",
			"type_version": 1,
			"config": {"operation": "create_task", "payload": {"name": {"kind": "literal", "value": "Follow up"}}},
		})
		graph["edges"] = [
			{"id": "edge", "source": "trigger-1", "source_handle": "default", "target": "email"},
			{"id": "edge-asana", "source": "email", "source_handle": "default", "target": "asana"},
		]
		save_workflow_draft(created["workflow"], 0, graph)
		rows = collaboration.workflow_connections(created["workflow"])["rows"]
		self.assertIn(("ERP DocType", "Lead"), {(row["kind"], row["name"]) for row in rows})
		self.assertIn(("Email Template", "Welcome"), {(row["kind"], row["name"]) for row in rows})
		self.assertIn(("Email Account", "sales@example.com"), {(row["kind"], row["name"]) for row in rows})
		self.assertIn(("Subscription Topic", "Product Updates"), {(row["kind"], row["name"]) for row in rows})
		self.assertIn(("Installed integration", "Asana Integration"), {(row["kind"], row["name"]) for row in rows})

	def test_workflow_can_be_shared_per_user_as_read_or_edit(self):
		email = f"zztest-share-{frappe.generate_hash(length=6)}@example.com"
		frappe.get_doc({
			"doctype": "User", "email": email, "first_name": "ZZTest", "send_welcome_email": 0,
			"roles": [{"role": "Automation Builder"}],
		}).insert(ignore_permissions=True)
		created = create_workflow_record("Shared workflow", "Lead")
		workflow = frappe.get_doc("Automation Workflow", created["workflow"])

		access = collaboration.set_workflow_access(workflow.name, email, "read")
		self.assertEqual([(r.user, r.read, r.write) for r in access["rows"]], [(email, 1, 0)])
		access = collaboration.set_workflow_access(workflow.name, email, "edit")
		self.assertEqual([(r.user, r.read, r.write) for r in access["rows"]], [(email, 1, 1)])
		self.assertTrue(frappe.has_permission("Automation Workflow", "write", doc=workflow, user=email))

		self.assertEqual(collaboration.set_workflow_access(workflow.name, email, "none")["rows"], [])
		with self.assertRaises(frappe.ValidationError):
			collaboration.set_workflow_access(workflow.name, email, "owner")
		with self.assertRaises(frappe.ValidationError):
			collaboration.set_workflow_access(workflow.name, workflow.owner, "read")
