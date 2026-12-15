"""Chapter 20 client feedback: workflows without a draft (WF-02, WF-09), contact merge (WF-24),
default e-mail recipient (WF-08)."""

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.workflow_builder.authoring import create_workflow_record, get_workflow_draft
from finbyzai.workflow_builder.engine import _copy_contact_data, _merge_contacts, _merge_target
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
		self.assertEqual(_merge_target(newer.name, [older.name], "oldest"), older.name)
		self.assertEqual(_merge_target(older.name, [newer.name], "oldest"), older.name)
		self.assertEqual(_merge_target(older.name, [newer.name], "newest"), newer.name)
		self.assertEqual(_merge_target(newer.name, [older.name], "enrolled"), newer.name)
		self.assertEqual(_merge_target(newer.name, [older.name], "match"), older.name)

	def test_every_duplicate_is_merged_and_the_kept_contact_says_so(self):
		oldest = self.contact("Oldest", "merge-c@example.com")
		middle = self.contact("Middle", "merge-c@example.com", phone="+41790000001")
		enrolled = self.contact("Enrolled", "merge-c@example.com", phone="+41790000002")
		frappe.db.set_value("Contact", oldest.name, "creation", "2020-01-01 00:00:00", update_modified=False)
		frappe.db.set_value("Contact", middle.name, "creation", "2021-01-01 00:00:00", update_modified=False)
		result = _merge_contacts(enrolled.name, [oldest.name, middle.name], "oldest", "AWF-TEST")
		self.assertEqual(result["target"], oldest.name)
		self.assertCountEqual(result["merged"], [enrolled.name, middle.name])
		self.assertFalse(frappe.db.exists("Contact", enrolled.name))
		self.assertFalse(frappe.db.exists("Contact", middle.name))
		kept = frappe.get_doc("Contact", oldest.name)
		self.assertCountEqual([row.phone for row in kept.phone_nos], ["+41790000001", "+41790000002"])
		note = frappe.get_all("Comment", filters={"reference_doctype": "Contact", "reference_name": oldest.name, "comment_type": "Info"}, pluck="content")
		self.assertTrue(any(middle.name in text and enrolled.name in text and "AWF-TEST" in text for text in note))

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


class TestConditionOperators(IntegrationTestCase):
	"""WF-13: the same operators as segment filters."""

	def check(self, operator, value, record):
		from finbyzai.workflow_builder.schema import evaluate_expression, validate_expression

		expression = {"kind": "predicate", "field": "f", "operator": operator, "value": value}
		self.assertEqual(validate_expression(expression), [])
		return evaluate_expression(expression, frappe._dict(record))

	def test_text_operators(self):
		self.assertTrue(self.check("starts_with", "meg", {"f": "Megasol AG"}))
		self.assertFalse(self.check("not_starts_with", "meg", {"f": "Megasol AG"}))
		self.assertTrue(self.check("ends_with", " ag", {"f": "Megasol AG"}))

	def test_between_and_relative_dates(self):
		from frappe.utils import add_days, nowdate

		self.assertTrue(self.check("between", [10, 20], {"f": 15}))
		self.assertFalse(self.check("between", [10, 20], {"f": 25}))
		self.assertTrue(self.check("in_last_days", 30, {"f": add_days(nowdate(), -5)}))
		self.assertFalse(self.check("in_last_days", 3, {"f": add_days(nowdate(), -5)}))
		self.assertTrue(self.check("more_than_days_ago", 3, {"f": add_days(nowdate(), -5)}))
		self.assertTrue(self.check("in_next_days", 7, {"f": add_days(nowdate(), 2)}))

	def test_invalid_values_are_reported(self):
		from finbyzai.workflow_builder.schema import validate_expression

		self.assertTrue(validate_expression({"kind": "predicate", "field": "f", "operator": "between", "value": [1]}))
		self.assertTrue(validate_expression({"kind": "predicate", "field": "f", "operator": "in_last_days", "value": "x"}))

	def test_criteria_trigger_can_be_combined_with_other_triggers(self):
		from finbyzai.workflow_builder.schema import empty_graph, validate_graph

		graph = empty_graph("Lead", "trigger.any")
		graph["nodes"][0]["type_version"] = 2
		graph["nodes"][0]["config"] = {"triggers": [
			{"id": "t1", "type": "trigger.filter_criteria", "config": {"condition": {"kind": "predicate", "field": "status", "operator": "eq", "value": "Open"}}},
			{"id": "t2", "type": "trigger.document_insert", "config": {"condition": None}},
		]}
		codes = {issue["code"] for issue in validate_graph(graph, primary_doctype="Lead")["issues"]}
		self.assertNotIn("INVALID_TRIGGER_GROUP_TYPE", codes)


class TestEnrollExistingOnPublish(IntegrationTestCase):
	"""WF-12: count the records that already meet a condition trigger."""

	def test_records_meeting_the_criteria_are_counted(self):
		from finbyzai.workflow_builder.existing_enrollment import matching_records

		marker = frappe.generate_hash(length=8)
		for index in range(3):
			frappe.get_doc({"doctype": "Contact", "first_name": f"WF12 {marker} {index}", "designation": marker if index < 2 else "other"}).insert(ignore_permissions=True)
		graph = {"start_node_id": "t", "nodes": [{"id": "t", "type": "trigger.filter_criteria", "config": {"condition": {"kind": "predicate", "field": "designation", "operator": "eq", "value": marker}}}], "edges": []}
		result = matching_records("", "Contact", graph, "Administrator")
		self.assertTrue(result["supported"])
		self.assertEqual(result["count"], 2)

	def test_workflows_without_condition_triggers_are_not_offered(self):
		from finbyzai.workflow_builder.existing_enrollment import matching_records

		graph = {"start_node_id": "t", "nodes": [{"id": "t", "type": "trigger.manual", "config": {}}], "edges": []}
		self.assertFalse(matching_records("", "Contact", graph, "Administrator")["supported"])

	def _contacts(self, count):
		marker = frappe.generate_hash(length=8)
		for index in range(count):
			frappe.get_doc({"doctype": "Contact", "first_name": f"WF12 {marker} {index}", "designation": marker}).insert(ignore_permissions=True)
		return {"kind": "predicate", "field": "designation", "operator": "eq", "value": marker}

	def test_all_mode_with_a_non_condition_trigger_is_not_offered(self):
		from finbyzai.workflow_builder.existing_enrollment import matching_records

		graph = {"start_node_id": "t", "edges": [], "nodes": [{"id": "t", "type": "trigger.any", "config": {"match_mode": "all", "triggers": [
			{"type": "trigger.filter_criteria", "config": {"condition": self._contacts(1)}},
			{"type": "trigger.document_insert", "config": {}},
		]}}]}
		self.assertFalse(matching_records("", "Contact", graph, "Administrator")["supported"])

	def test_segment_trigger_with_a_non_segment_filter_is_not_offered(self):
		from finbyzai.workflow_builder.existing_enrollment import matching_records

		event_filter = {"kind": "predicate", "field": "email_id", "operator": "eq", "value": "x@example.com"}
		graph = {"start_node_id": "t", "edges": [], "nodes": [{"id": "t", "type": "trigger.event", "config": {
			"event_topic": "crm.segment.entered", "event_filter": event_filter}}]}
		self.assertFalse(matching_records("", "Contact", graph, "Administrator")["supported"])

	def test_preview_stops_at_the_scan_limit_and_says_so(self):
		from finbyzai.workflow_builder.existing_enrollment import matching_records

		graph = {"start_node_id": "t", "edges": [], "nodes": [{"id": "t", "type": "trigger.filter_criteria", "config": {"condition": self._contacts(3)}}]}
		self.assertFalse(matching_records("", "Contact", graph, "Administrator")["capped"])
		self.assertTrue(matching_records("", "Contact", graph, "Administrator", scan_limit=1)["capped"])


class TestWaitReasons(IntegrationTestCase):
	"""WF-49: a waiting step says why it waits."""

	def test_reasons_for_timers_and_paused_workflows(self):
		from unittest.mock import patch

		from finbyzai.workflow_builder import engine

		run = frappe._dict(name="RUN-X", workflow="AWF-X")
		graph = {"nodes": [{"id": "d", "type": "delay.drip"}, {"id": "w", "type": "delay.until_event"}, {"id": "a", "type": "action.send_email"}]}
		tokens = [frappe._dict(name="T1", node_id="d", status="WAITING", output_json="{}"), frappe._dict(name="T2", node_id="w", status="WAITING", output_json="{}"), frappe._dict(name="T3", node_id="a", status="WAITING", output_json='{"execution_window": true}')]
		timers = [
			frappe._dict(token="T1", timer_type="DELAY", due_at="2026-12-01 09:00:00", event_topic=None),
			frappe._dict(token="T2", timer_type="EVENT_WAIT", due_at="2026-12-05 09:00:00", event_topic="crm.segment.entered"),
			frappe._dict(token="T3", timer_type="DELAY", due_at="2026-12-01 08:00:00", event_topic=None),
		]
		with patch.object(frappe, "get_all", side_effect=lambda doctype, **kw: timers if doctype == "Automation Timer" else []), \
				patch.object(frappe.db, "get_value", return_value="ACTIVE"):
			engine._add_wait_reasons(run, graph, tokens)
		self.assertIn("drip batch", tokens[0].wait_reason)
		self.assertIn("Record enters segment", tokens[1].wait_reason)
		self.assertIn("sending hours", tokens[2].wait_reason)
		with patch.object(frappe, "get_all", return_value=[]), patch.object(frappe.db, "get_value", return_value="PAUSED"):
			engine._add_wait_reasons(run, graph, tokens)
		self.assertTrue(tokens[0].wait_reason.startswith("Paused"))


class TestAsanaMapping(IntegrationTestCase):
	"""WF-44/45: Asana fields come from CRM values, not hand-written JSON."""

	def test_mapped_fields_build_the_payload(self):
		from unittest.mock import patch

		from finbyzai.workflow_builder import external

		record = frappe._dict(doctype="Lead", name="CRM-LEAD-1", lead_name="Anna Muster", company_name="Solar AG", interest="Facade")
		config = {
			"project_gid": "P1",
			"task_name": {"kind": "record_field", "field": "company_name"},
			"notes": {"kind": "literal", "value": "Call back"},
			"due_on": {"kind": "literal", "value": "2026-12-10"},
			"add_record_link": 1,
			"custom_fields": [{"gid": "F1", "value": {"kind": "record_field", "field": "interest"}}, {"gid": "F2", "value": {"kind": "literal", "value": "12"}}],
		}
		fields = {"data": [
			{"gid": "F1", "name": "Interest", "resource_subtype": "enum", "enum_options": [{"gid": "O1", "name": "Roof"}, {"gid": "O2", "name": "facade"}]},
			{"gid": "F2", "name": "kWp", "resource_subtype": "number"},
		]}
		with patch.object(external, "resolve_value", side_effect=lambda spec, record, outputs: spec.get("value") if spec.get("kind") == "literal" else record.get(spec.get("field"))), \
				patch("asana_integration.client.list_project_custom_fields", return_value=fields):
			payload = external._asana_mapped_fields(config, "create_task", record=record, outputs={})
		self.assertEqual(payload["projects"], ["P1"])
		self.assertEqual(payload["name"], "Solar AG")
		self.assertEqual(payload["due_on"], "2026-12-10")
		self.assertIn("Lead Anna Muster", payload["notes"])
		self.assertEqual(payload["custom_fields"], {"F1": "O2", "F2": 12.0})

	def test_unknown_choice_is_reported(self):
		from finbyzai.workflow_builder import external
		from finbyzai.workflow_builder.errors import AutomationError

		with self.assertRaises(AutomationError):
			external._asana_custom_field_value({"name": "Interest", "resource_subtype": "enum", "enum_options": [{"gid": "O1", "name": "Roof"}]}, "Garden")

	def test_step_with_only_a_task_name_is_valid(self):
		from finbyzai.workflow_builder.schema import validate_graph

		graph = {"schema_version": 1, "primary_doctype": "Lead", "start_node_id": "t", "nodes": [
			{"id": "t", "type": "trigger.manual", "type_version": 1, "position": {"x": 0, "y": 0}, "config": {}},
			{"id": "a", "type": "action.asana", "type_version": 1, "position": {"x": 0, "y": 100}, "config": {"operation": "create_task", "task_name": {"kind": "literal", "value": "Follow up"}, "payload": {}}},
		], "edges": [{"id": "e", "source": "t", "source_handle": "default", "target": "a"}]}
		codes = {issue["code"] for issue in validate_graph(graph, primary_doctype="Lead")["issues"] if issue.get("node_id") == "a"}
		self.assertFalse(codes & {"MISSING_ASANA_FIELDS", "INVALID_ASANA_PAYLOAD", "MISSING_REQUIRED_CONFIG"})


class TestWorkflowTemplates(IntegrationTestCase):
	"""WF-02: save a workflow as a template and start a new workflow from it."""

	def test_save_and_start_from_template(self):
		import json

		from finbyzai.workflow_builder import api
		from finbyzai.workflow_builder.template import save_workflow_as_template

		frappe.set_user("Administrator")
		source = create_workflow_record("Template source", "Lead", trigger_type="trigger.document_insert")
		saved = save_workflow_as_template(source["workflow"], f"WF02 {frappe.generate_hash(length=6)}", "Marketing")
		created = api.create_workflow_from_template(json.dumps({"idempotency_key": frappe.generate_hash(length=20), "payload": {"id": saved["name"], "title": "From template"}}))
		self.assertEqual(frappe.db.get_value("Automation Workflow", created["workflow"], "title"), "From template")
		self.assertEqual(get_workflow_draft(created["workflow"])["draft"]["graph"]["nodes"][0]["type"], "trigger.document_insert")


class TestInternalNotification(IntegrationTestCase):
	"""WF-34: Notify users by e-mail and SMS, with record placeholders."""

	def _graph(self, channels):
		return {"schema_version": 1, "primary_doctype": "Lead", "start_node_id": "t", "nodes": [
			{"id": "t", "type": "trigger.manual", "type_version": 1, "position": {"x": 0, "y": 0}, "config": {}},
			{"id": "n", "type": "action.notify_user", "type_version": 1, "position": {"x": 0, "y": 100}, "config": {"audience": "specific", "for_user": "Administrator", "subject": "New lead", "message": "Call", "channels": channels}},
		], "edges": [{"id": "e", "source": "t", "source_handle": "default", "target": "n"}]}

	def test_channels_are_validated(self):
		from finbyzai.workflow_builder.schema import validate_graph

		def codes(channels):
			return {i["code"] for i in validate_graph(self._graph(channels), primary_doctype="Lead")["issues"] if i.get("node_id") == "n"}

		self.assertNotIn("INVALID_NOTIFICATION_CHANNEL", codes("in_app,email,sms"))
		self.assertIn("INVALID_NOTIFICATION_CHANNEL", codes("fax"))

	def test_email_body_fills_placeholders_and_escapes_values(self):
		from finbyzai.workflow_builder.engine import _notification_email_html, _render_record_text

		record = frappe._dict(doctype="Lead", name="CRM-LEAD-1", lead_name="<b>Anna</b>")
		text = _render_record_text("New lead {{ doc.lead_name }}", record)
		self.assertEqual(text, "New lead <b>Anna</b>")
		html = _notification_email_html(text, record, "https://x/app/lead/CRM-LEAD-1")
		self.assertIn("&lt;b&gt;Anna&lt;/b&gt;", html)
		self.assertIn('href="https://x/app/lead/CRM-LEAD-1"', html)

	def test_test_run_uses_the_step_channels_for_the_tester_only(self):
		from unittest.mock import patch

		from finbyzai.workflow_builder import test_mode

		record = frappe._dict(doctype="Lead", name="CRM-LEAD-1", lead_name="Anna")
		config = {"subject": "Lead {{ doc.lead_name }}", "message": "Call", "channels": "in_app,email,sms"}
		tester = {"user": "Administrator", "email": "tester@example.com", "phone": ""}
		with (
			patch.object(test_mode.engine, "enqueue_notification_for_user", return_value=True) as in_app,
			patch.object(test_mode.frappe, "sendmail") as sendmail,
		):
			outcome = test_mode._test_notification({}, config, record, tester)
		in_app.assert_called_once()
		self.assertEqual(sendmail.call_args.kwargs["recipients"], ["tester@example.com"])
		self.assertEqual(sendmail.call_args.kwargs["subject"], "[TEST] Lead Anna")
		self.assertEqual(outcome["test_outcome"], test_mode.REAL)
		self.assertIn("SMS (no test phone number)", outcome["test_note"])


class TestPortalLoginForContactAndLead(IntegrationTestCase):
	"""WF-19: a portal sign-in without a Customer still reaches Contact and Lead workflows."""

	def test_lead_only_user_gets_contact_and_lead_events(self):
		from types import SimpleNamespace
		from unittest.mock import patch

		from finbyzai.workflow_builder import integrations

		def get_value(doctype, filters=None, fieldname=None, *args, **kwargs):
			return {"Contact": None, "Contact Email": "CONTACT-9", "Lead": "LEAD-9"}.get(doctype)

		login_manager = SimpleNamespace(user_type="Website User", user="prospect@example.com")
		with (
			patch("customer_portal.utils.portal.get_current_customer_name", return_value=None),
			patch.object(integrations.frappe, "session", frappe._dict(sid="SESSION-9", user="prospect@example.com")),
			patch.object(integrations.frappe.db, "get_value", side_effect=get_value),
			patch.object(integrations, "_signal") as emit,
		):
			integrations.capture_customer_portal_login(login_manager)
		self.assertEqual(
			{(c.args[0], c.args[1], c.args[2]) for c in emit.call_args_list},
			{("commerce.store.login", "Contact", "CONTACT-9"), ("commerce.store.login", "Lead", "LEAD-9")},
		)


class _Chain:
	"""Stands in for a frappe.qb query: every builder call returns itself, run() returns rows."""

	def __init__(self, rows):
		self.rows = rows

	def __getattr__(self, name):
		return lambda *args, **kwargs: self

	def run(self, *args, **kwargs):
		return self.rows


class TestStepStatistics(IntegrationTestCase):
	"""WF-51: per-step e-mail and goal counts on the canvas."""

	def test_workflow_email_opens_come_from_the_email_record(self):
		import json
		from unittest.mock import patch

		from finbyzai.workflow_builder import api

		ledger = [frappe._dict(node_id="mail", result_json=json.dumps({"communication": name})) for name in ("C1", "C2", "C3", "C4")]
		statuses = [
			frappe._dict(name="C1", delivery_status="Read", read_by_recipient=1),
			frappe._dict(name="C2", delivery_status="Clicked", read_by_recipient=0),
			frappe._dict(name="C3", delivery_status="Error", read_by_recipient=0),
			frappe._dict(name="C4", delivery_status="Sent", read_by_recipient=0),
		]
		metrics: dict = {}
		with (
			patch.object(api.frappe.qb, "from_", return_value=_Chain(ledger)),
			patch.object(api.frappe, "get_all", side_effect=lambda doctype, **kw: statuses if doctype == "Communication" else []),
		):
			api._add_email_step_metrics("AWF-X", "V1", metrics)
		self.assertEqual(metrics["mail"]["email"], {"sent": 3, "opened": 2, "clicked": 1, "bounced": 0, "failed": 1})

	def test_goal_reached_per_step(self):
		from unittest.mock import patch

		from finbyzai.workflow_builder import api

		metrics = {"a": api._empty_step_metric("a"), "b": api._empty_step_metric("b")}
		with patch.object(api.frappe.qb, "from_", return_value=_Chain([frappe._dict(node_id="a", count=3)])):
			api._add_goal_step_metrics("AWF-X", "V1", metrics)
		self.assertEqual(metrics["a"]["goal_reached"], 3)
		self.assertNotIn("goal_reached", metrics["b"])

	def test_goal_step_records_goal_reached(self):
		from unittest.mock import MagicMock, patch

		from finbyzai.workflow_builder import engine

		graph = {"nodes": [{"id": "g", "type": "action.complete_goal"}], "edges": []}
		run, token = MagicMock(name="run"), MagicMock(node_id="g", occurrence=1)
		run.name = "RUN-G"
		run.started_at = None
		with (
			patch.object(engine, "_append_event") as append,
			patch.object(engine, "increment_metric"),
			patch.object(engine, "_timeline_note"),
			patch.object(engine, "_workflow_title", return_value="WF"),
			patch.object(engine, "_resolve_subflow_if_any"),
		):
			engine._finish_or_continue(run, token, graph, {"status": "COMPLETED", "output": {"goal": "Booked a call", "terminate_path": True}})
		events = [c.args[1] for c in append.call_args_list]
		self.assertIn("RUN_GOAL_MET", events)
		self.assertIn("RUN_COMPLETED", events)


class TestReviewFixes(IntegrationTestCase):
	"""Fixes from the 2026-12-02 review of the unpushed workflow commits."""

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")

	def test_asana_rate_limit_on_field_lookup_is_retried(self):
		from unittest.mock import patch

		from asana_integration.client import AsanaAPIError

		from finbyzai.workflow_builder import external
		from finbyzai.workflow_builder.errors import AutomationTransientError

		config = {"project_gid": "P1", "custom_fields": [{"gid": "F1", "value": {"kind": "literal", "value": "x"}}]}
		with patch("asana_integration.client.list_project_custom_fields", side_effect=AsanaAPIError(status=429)), \
				self.assertRaises(AutomationTransientError):
			external._asana_mapped_fields(config, "create_task", record=None, outputs={})

	def test_asana_test_prefix_is_kept_with_a_mapped_task_name(self):
		from unittest.mock import patch

		from finbyzai.workflow_builder import external

		settings = frappe._dict(enabled=1, workspace_gid="W1")
		with patch("frappe.get_installed_apps", return_value=["frappe", "asana_integration"]), \
				patch("frappe.get_cached_doc", return_value=settings), \
				patch.object(external, "_asana_mapped_fields", return_value={"name": "Solar AG"}), \
				patch("asana_integration.client.create_task", return_value={"gid": "T1", "name": "x"}) as create:
			external.execute_asana({"operation": "create_task"}, record=None, outputs={}, name_prefix="[TEST] ")
		self.assertEqual(create.call_args.args[0]["name"], "[TEST] Solar AG")

	def test_in_app_notification_text_is_escaped(self):
		from finbyzai.workflow_builder.engine import _notification_log_text

		text = _notification_log_text("<img src=x onerror=alert(1)>", "Hi <b>\nthere")
		self.assertNotIn("<img", text["subject"])
		self.assertEqual(text["email_content"], "Hi &lt;b&gt;<br>there")

	def test_failed_existing_enrolment_leaves_no_partial_writes(self):
		from unittest.mock import patch

		from finbyzai.workflow_builder import engine, existing_enrollment

		marker = f"wf-review-{frappe.generate_hash(length=8)}"

		def enroll(workflow_name, doctype, name, **kwargs):
			# A database write, then a failure for one record.
			frappe.db.set_default(f"{marker}-{name}", "written")
			if name == "bad":
				raise RuntimeError("enrol failed")
			return {"run": name}

		version = frappe._dict(primary_doctype="Lead", graph_json="{}", execution_user="Administrator")
		real_get_doc = frappe.get_doc

		def get_doc(*args, **kwargs):
			return version if args[:1] == ("Automation Workflow Version",) else real_get_doc(*args, **kwargs)

		with patch("frappe.get_doc", side_effect=get_doc), \
				patch.object(existing_enrollment, "matching_records", return_value={"names": ["good", "bad"], "count": 2}), \
				patch.object(engine, "enroll", side_effect=enroll), \
				patch.object(frappe, "log_error"):
			result = existing_enrollment.enroll_existing("WF-1", "WF-1-v1")
		self.assertEqual(result["enrolled"], 1)
		self.assertEqual(frappe.db.get_default(f"{marker}-good"), "written")
		self.assertIsNone(frappe.db.get_default(f"{marker}-bad"))



class TestCreateTodoStep(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.lead = frappe.get_doc({"doctype": "Lead", "first_name": f"Todo {frappe.generate_hash(length=6)}"}).insert()

	def _step(self, config):
		from unittest.mock import MagicMock, patch

		from finbyzai.workflow_builder import engine

		node = {"id": "todo", "type": "action.create_todo", "config": config}
		run = MagicMock()
		run.record_key = f"Lead:{self.lead.name}"
		with (
			patch.object(engine, "check_execution_permission"),
			patch.object(engine, "_claim_effect", return_value=(MagicMock(), False)),
			patch.object(engine, "current_execution_user", return_value="Administrator"),
		):
			return engine._execute_action(run, MagicMock(), node, self.lead, self.lead, {})

	def test_creates_the_todo_and_renders_placeholders(self):
		result = self._step({"allocated_to": "Administrator", "description": "Call {{ doc.first_name }}"})
		todo = frappe.db.get_value("ToDo", result["name"], ["allocated_to", "description"], as_dict=True)
		self.assertEqual(todo.allocated_to, "Administrator")
		self.assertIn(self.lead.first_name, todo.description)

	def test_empty_user_is_a_clear_error(self):
		from finbyzai.workflow_builder.errors import AutomationError

		with self.assertRaises(AutomationError):
			self._step({"allocated_to": ""})

	def test_second_todo_for_the_same_user_is_reported_not_faked(self):
		from finbyzai.workflow_builder.errors import AutomationError

		self._step({"allocated_to": "Administrator"})
		with self.assertRaises(AutomationError):
			self._step({"allocated_to": "Administrator"})


class TestTemplateFallbackIsLogged(IntegrationTestCase):
	def test_bad_placeholder_keeps_text_and_logs(self):
		from unittest.mock import MagicMock, patch

		from finbyzai.workflow_builder.engine import _render_record_text

		logger = MagicMock()
		with patch.object(frappe, "logger", return_value=logger):
			text = _render_record_text("Hello {{ doc.name ", frappe._dict(name="X"))
		self.assertEqual(text, "Hello {{ doc.name ")
		logger.warning.assert_called_once()


class TestBackfillReleasesTheWorkflowLock(IntegrationTestCase):
	def test_backfill_commits_in_small_batches(self):
		from unittest.mock import patch

		from finbyzai.workflow_builder import engine, existing_enrollment

		version = frappe._dict(primary_doctype="Lead", graph_json="{}", execution_user="Administrator")
		real_get_doc = frappe.get_doc

		def get_doc(*args, **kwargs):
			return version if args[:1] == ("Automation Workflow Version",) else real_get_doc(*args, **kwargs)

		names = [f"L-{index}" for index in range(45)]
		with (
			patch("frappe.get_doc", side_effect=get_doc),
			patch.object(existing_enrollment, "matching_records", return_value={"names": names, "count": 45}),
			patch.object(engine, "enroll", return_value="RUN"),
			patch.object(frappe.db, "commit") as commit,
		):
			result = existing_enrollment.enroll_existing("WF-1", "WF-1-v1")
		self.assertEqual(result["enrolled"], 45)
		# 45 records at 20 per batch: committed after the 20th and 40th.
		self.assertEqual(commit.call_count, 2)


class TestLowFindings(IntegrationTestCase):
	def test_portal_login_stops_on_an_unexpected_failure(self):
		from types import SimpleNamespace
		from unittest.mock import patch

		from finbyzai.workflow_builder import integrations

		manager = SimpleNamespace(user_type="Website User", user="person@example.com")
		with (
			patch("customer_portal.utils.portal.get_current_customer_name", side_effect=RuntimeError("boom")),
			patch.object(frappe, "log_error") as log_error,
			patch.object(integrations, "_signal") as signal,
		):
			integrations.capture_customer_portal_login(manager)
		log_error.assert_called_once()
		signal.assert_not_called()

	def test_in_segment_without_finbyzreach_matches_nobody(self):
		import sys
		from unittest.mock import patch

		from finbyzai.workflow_builder import existing_enrollment
		from finbyzai.workflow_builder.schema import evaluate_expression

		expression = {"kind": "predicate", "field": "name", "operator": "in_segment", "value": "SEG-1"}
		record = frappe._dict(doctype="Lead", name="LEAD-1")
		with patch.dict(sys.modules, {"finbyzreach.segment_service": None}):
			self.assertFalse(evaluate_expression(expression, record))
			self.assertEqual(existing_enrollment._matching_rows("Lead", expression, "Administrator"), set())
