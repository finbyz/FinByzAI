"""The save-time "does anything listen to this doctype" check (TASK41818).

End to end (publish, then a save enrolls) is covered by test_events and test_authoring;
these tests cover the cache itself.
"""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.workflow_builder import events, listeners

DOCTYPE = "Note"  # nothing on the test site listens to Notes


class TestListeners(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("wf_listener_test")
		self.addCleanup(frappe.db.rollback, save_point="wf_listener_test")
		listeners._built.clear()
		self.addCleanup(listeners._built.clear)
		frappe.db.set_single_value("Automation Settings", "enabled", 1)
		frappe.clear_document_cache("Automation Settings", "Automation Settings")
		self.addCleanup(frappe.clear_document_cache, "Automation Settings", "Automation Settings")
		frappe.db.delete("Automation Trigger Subscription", {"primary_doctype": DOCTYPE})
		frappe.db.delete("Automation Timer", {"record_doctype": DOCTYPE})
		frappe.db.delete("Automation Run", {"record_doctype": DOCTYPE})
		listeners.bump()

	def test_a_save_nothing_listens_to_runs_no_query(self):
		self.assertFalse(listeners.is_listening(DOCTYPE))
		doc = frappe._dict(doctype=DOCTYPE, name="n-1", flags=frappe._dict())
		with patch.object(frappe.db, "sql", side_effect=AssertionError("query on an unlistened save")):
			events._capture(doc, "ON_UPDATE")
			events._capture(doc, "AFTER_INSERT")

	def test_a_new_subscription_listens_at_once(self):
		self.assertFalse(listeners.is_listening(DOCTYPE))  # this worker builds its set
		subscription = frappe.get_doc(
			{
				"doctype": "Automation Trigger Subscription",
				"workflow": "wf-x",
				"workflow_version": "wf-x-v1",
				"trigger_node_id": "t1",
				"primary_doctype": DOCTYPE,
				"event_type": "AFTER_INSERT",
				"active": 1,
			}
		)
		subscription.db_insert()  # no hooks: the worker's set does not know yet
		self.assertFalse(listeners.is_listening(DOCTYPE))
		listeners.on_subscription_change(subscription)  # what after_insert runs
		self.assertTrue(listeners.is_listening(DOCTYPE))

	def test_switching_a_subscription_on_with_set_value_is_seen(self):
		frappe.get_doc(
			{
				"doctype": "Automation Trigger Subscription",
				"workflow": "wf-y",
				"workflow_version": "wf-y-v1",
				"trigger_node_id": "t1",
				"primary_doctype": DOCTYPE,
				"event_type": "ON_UPDATE",
				"active": 0,
			}
		).db_insert()
		self.assertFalse(listeners.is_listening(DOCTYPE))
		frappe.db.set_value("Automation Trigger Subscription", {"workflow": "wf-y"}, "active", 1)
		listeners.bump()  # as authoring does after its set_value
		self.assertTrue(listeners.is_listening(DOCTYPE))

	def test_wait_timers_and_active_runs_listen(self):
		timer = frappe._dict(status="ACTIVE", timer_type="EVENT_WAIT", record_doctype="ToDo", source_doctype=DOCTYPE)
		run = frappe._dict(status="WAITING", record_doctype=DOCTYPE)
		with patch.object(listeners, "_query", return_value=set()):
			listeners.bump()
			self.assertFalse(listeners.is_listening(DOCTYPE))
		with patch.object(listeners, "bump") as bump:
			listeners.on_timer_change(timer)
			listeners.on_run_change(run)
			listeners.on_run_change(frappe._dict(status="COMPLETED", record_doctype=DOCTYPE))
			listeners.on_timer_change(frappe._dict(status="ACTIVE", timer_type="DELAY", record_doctype=DOCTYPE))
		self.assertEqual(bump.call_count, 2)

	def test_a_known_listener_does_not_bump(self):
		with patch.object(listeners, "_query", return_value={DOCTYPE}):
			listeners.bump()
			with patch.object(listeners, "_incr") as incr:
				listeners.started_listening(DOCTYPE)
				listeners.started_listening(None)
			incr.assert_not_called()

	def test_other_workers_rebuild_after_a_bump(self):
		generation = listeners._generation()
		listeners.listening_doctypes()
		listeners.bump()
		self.assertEqual(listeners._generation(), generation + 1)
		with patch.object(listeners, "_query", return_value={"X"}) as query:
			self.assertEqual(listeners.listening_doctypes(), frozenset({"X"}))
			listeners.listening_doctypes()
		query.assert_called_once()
