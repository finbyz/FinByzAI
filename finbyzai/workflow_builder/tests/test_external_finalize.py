"""A send step whose run cannot be continued must not hang as WF_UNKNOWN_COMMIT.

On UAT (25.11.2026) every send-email step released by a timer failed while the
run was being continued (a lock conflict on the daily metric row). The rollback
also removed the queued email, yet the effect stayed PROCESSING and was
quarantined 15 minutes later with no reason. Five dead outbox events from
08.10.2026 also kept runtime health red, so every publish needed "Force publish".
"""

import json
import sys
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from finbyzai.workflow_builder import engine
from finbyzai.workflow_builder.authoring import create_workflow_record, publish_workflow, save_workflow_draft
from finbyzai.workflow_builder.engine import (
	enroll,
	execute_token,
	recover_stale_external_effects,
	release_due_timers,
)
from finbyzai.workflow_builder.events import runtime_health

LOCK_CONFLICT = "(1020, \"Record has changed since last read in table 'tabAutomation Metric Daily'\")"


class TestExternalFinalize(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		for target in ("automation_enabled", "workflow_runtime_allowed"):
			patcher = patch.object(engine, target, return_value=True)
			patcher.start()
			self.addCleanup(patcher.stop)

	def email_run(self, label: str, *, subscription_topic: str = "Transactional"):
		lead = frappe.get_doc(
			{
				"doctype": "Lead",
				"first_name": label,
				"email_id": f"finalize-{frappe.generate_hash(length=8)}@example.com",
			}
		).insert()
		created = create_workflow_record(label, "Lead")
		graph = created["graph"]
		graph["nodes"].append(
			{
				"id": "email",
				"type": "action.send_email",
				"type_version": 2,
				"config": {
					"content_mode": "inline",
					"recipient": {"kind": "record_field", "field": "email_id"},
					"subject": {"kind": "literal", "value": "Finalize check"},
					"subscription_topic": subscription_topic,
					"message": {"kind": "literal", "value": "Sent once the run can continue."},
				},
			}
		)
		graph["edges"] = [
			{"id": "edge-email", "source": "trigger-1", "source_handle": "default", "target": "email"}
		]
		save_workflow_draft(created["workflow"], 0, graph)
		publish_workflow(created["workflow"], 1)
		with patch.object(frappe, "enqueue"):
			run_name = enroll(created["workflow"], "Lead", lead.name, source="MANUAL", occurrence_key=label)
			while token_name := frappe.db.get_value(
				"Automation Run Token", {"run": run_name, "status": "READY"}, "name"
			):
				execute_token(token_name)
		token_name = frappe.db.get_value(
			"Automation Run Token", {"run": run_name, "node_id": "email", "status": "WAITING"}, "name"
		)
		ledger_name = frappe.db.get_value("Automation Effect Ledger", {"run": run_name, "status": "PENDING"}, "name")
		self.assertTrue(token_name and ledger_name)
		return lead, run_name, token_name, ledger_name

	def _email_run_for_send_claim(self, label):
		# Provider I/O is mocked. The fixture has no email subscription policy.
		consent = SimpleNamespace(policy_ready=lambda: False)
		with patch.dict(sys.modules, {"finbyzreach.consent": consent}):
			return self.email_run(label, subscription_topic="")

	def test_send_claim_prevents_a_second_delivery_for_the_same_effect(self):
		lead, _run_name, token_name, ledger_name = self._email_run_for_send_claim("Send claim")

		def fake_send(_node_type, *_args, claim_send, **_kwargs):
			key = claim_send({"recipient": lead.email_id, "message": "Resolved email"})
			expected = frappe.utils.sha256_hash(engine.canonical_json([
				frappe.db.get_value("Automation Effect Ledger", ledger_name, "effect_key"),
				"action.send_email",
				{"message": "Resolved email", "recipient": lead.email_id},
			]))
			self.assertEqual(key, expected)
			self.assertEqual(
				json.loads(frappe.db.get_value("Automation Effect Ledger", ledger_name, "result_json"))["_send_key"],
				key,
			)
			return {"status": "COMPLETE", "output": {"email_queue": "queue-test"}}

		with patch("finbyzai.workflow_builder.external.execute_external", side_effect=fake_send) as send:
			engine.execute_external_effect(ledger_name, token_name)
			engine.execute_external_effect(ledger_name, token_name)
		send.assert_called_once()
		ledger = frappe.get_doc("Automation Effect Ledger", ledger_name)
		self.assertEqual(ledger.status, "COMPLETED")
		self.assertEqual(json.loads(ledger.result_json)["email_queue"], "queue-test")
		self.assertTrue(json.loads(ledger.result_json)["_send_key"])

	def test_unknown_send_keeps_the_durable_key_and_stops_retry(self):
		from finbyzai.workflow_builder.external import AutomationUnknownCommitError

		lead, _run_name, token_name, ledger_name = self._email_run_for_send_claim("Unknown send claim")

		def fake_send(_node_type, *_args, claim_send, **_kwargs):
			claim_send({"recipient": lead.email_id})
			raise AutomationUnknownCommitError("Test provider ambiguity")

		with patch("finbyzai.workflow_builder.external.execute_external", side_effect=fake_send) as send:
			engine.execute_external_effect(ledger_name, token_name)
			engine.execute_external_effect(ledger_name, token_name)
		send.assert_called_once()
		ledger = frappe.get_doc("Automation Effect Ledger", ledger_name)
		self.assertEqual(ledger.status, "UNKNOWN_COMMIT")
		self.assertTrue(json.loads(ledger.result_json)["_send_key"])

	def queued_emails(self, lead) -> int:
		return frappe.db.count(
			"Comment", {"reference_doctype": "Lead", "reference_name": lead.name, "content": "queued email"}
		)

	def fake_queue_email(self, lead):
		"""Stand in for Email Queue: a row written in the step's own transaction."""

		def send(_node_type, *_args, **_kwargs):
			row = frappe.get_doc(
				{
					"doctype": "Comment",
					"comment_type": "Info",
					"reference_doctype": "Lead",
					"reference_name": lead.name,
					"content": "queued email",
				}
			).insert(ignore_permissions=True)
			return {"status": "COMPLETE", "output": {"email_queue": row.name}}

		return patch("finbyzai.workflow_builder.external.execute_external", side_effect=send)

	def test_lock_conflict_after_queueing_retries_the_email_instead_of_hanging(self):
		lead, run_name, token_name, ledger_name = self.email_run("Finalize conflict")

		with (
			self.fake_queue_email(lead),
			patch.object(engine, "_finish_or_continue", side_effect=frappe.QueryDeadlockError(LOCK_CONFLICT)),
			patch.object(frappe, "log_error") as log_error,
		):
			engine.execute_external_effect(ledger_name, token_name)

		# The rollback removed the queued email, so nothing was delivered and the
		# step takes the ordinary retry path with the real reason.
		self.assertEqual(self.queued_emails(lead), 0)
		self.assertEqual(frappe.db.get_value("Automation Effect Ledger", ledger_name, "status"), "FAILED")
		run = frappe.db.get_value("Automation Run", run_name, ["status", "error_code"], as_dict=True)
		self.assertEqual(run.status, "WAITING")
		self.assertNotEqual(run.error_code, "WF_UNKNOWN_COMMIT")
		attempt = frappe.db.get_value(
			"Automation Action Attempt",
			{"run": run_name, "node_id": "email"},
			["status", "error_message"],
			order_by="attempt_no desc",
			as_dict=True,
		)
		self.assertEqual(attempt.status, "FAILED")
		self.assertIn("Record has changed since last read", attempt.error_message)
		log_error.assert_called_once()

		# Nothing is left for the stale sweeper to quarantine.
		frappe.db.set_value(
			"Automation Effect Ledger",
			ledger_name,
			"modified",
			add_to_date(now_datetime(), minutes=-60),
			update_modified=False,
		)
		self.assertEqual(recover_stale_external_effects(), 0)

		# The retry delivers the email exactly once and completes the run.
		timer = frappe.db.get_value(
			"Automation Timer", {"run": run_name, "timer_type": "RETRY", "status": "ACTIVE"}, "name"
		)
		self.assertIsNotNone(timer)
		frappe.db.set_value("Automation Timer", timer, "due_at", "2000-01-01 00:00:00")
		with patch.object(frappe, "enqueue"):
			self.assertEqual(release_due_timers(), 1)
			execute_token(token_name)
		self.assertEqual(frappe.db.get_value("Automation Effect Ledger", ledger_name, "status"), "PENDING")
		with self.fake_queue_email(lead):
			engine.execute_external_effect(ledger_name, token_name)
		self.assertEqual(frappe.db.get_value("Automation Effect Ledger", ledger_name, "status"), "COMPLETED")
		self.assertEqual(self.queued_emails(lead), 1)
		self.assertEqual(frappe.db.get_value("Automation Run", run_name, "status"), "COMPLETED")

	def test_provider_action_keeps_unknown_state_but_records_the_reason(self):
		lead, run_name, token_name, ledger_name = self.email_run("Finalize provider")

		# Treat the step like a provider call (webhook, SMS, Asana): its delivery
		# cannot be proven undone, so it must still need reconciliation.
		with (
			self.fake_queue_email(lead),
			patch.object(engine, "ROLLBACK_SAFE_EXTERNAL_NODE_TYPES", frozenset()),
			patch.object(engine, "_finish_or_continue", side_effect=frappe.QueryDeadlockError(LOCK_CONFLICT)),
			patch.object(frappe, "log_error"),
		):
			engine.execute_external_effect(ledger_name, token_name)

		ledger = frappe.db.get_value("Automation Effect Ledger", ledger_name, ["status", "result_json"], as_dict=True)
		self.assertEqual(ledger.status, "PROCESSING")
		self.assertIn("Record has changed", json.loads(ledger.result_json)["finalize_error"])
		self.assertIn("Record has changed", frappe.db.get_value("Automation Run Token", token_name, "error_message"))
		self.assertTrue(
			frappe.db.exists(
				"Automation Run Event", {"run": run_name, "event_type": "EXTERNAL_EFFECT_FINALIZE_FAILED"}
			)
		)

		frappe.db.set_value(
			"Automation Effect Ledger",
			ledger_name,
			"modified",
			add_to_date(now_datetime(), minutes=-60),
			update_modified=False,
		)
		# The finish keeps failing, so the sweeper cannot complete it either.
		with (
			patch.object(engine, "_finish_or_continue", side_effect=frappe.QueryDeadlockError(LOCK_CONFLICT)),
			patch.object(frappe, "log_error"),
		):
			self.assertGreaterEqual(recover_stale_external_effects(), 1)
		self.assertEqual(frappe.db.get_value("Automation Effect Ledger", ledger_name, "status"), "UNKNOWN_COMMIT")
		run = frappe.db.get_value("Automation Run", run_name, ["error_code", "error_message"], as_dict=True)
		self.assertEqual(run.error_code, "WF_UNKNOWN_COMMIT")
		self.assertIn("Last error:", run.error_message)
		self.assertIn("Record has changed", run.error_message)

	def test_delivered_provider_result_is_kept_and_the_finish_is_retried(self):
		lead, run_name, token_name, ledger_name = self.email_run("Finalize retry")
		real = engine._finish_or_continue
		calls = {"n": 0}

		def flaky(*args, **kwargs):
			calls["n"] += 1
			if calls["n"] == 1:
				raise frappe.QueryDeadlockError(LOCK_CONFLICT)
			return real(*args, **kwargs)

		with (
			self.fake_queue_email(lead),
			patch.object(engine, "ROLLBACK_SAFE_EXTERNAL_NODE_TYPES", frozenset()),
			patch.object(engine, "_finish_or_continue", side_effect=flaky),
			patch.object(frappe, "log_error"),
		):
			engine.execute_external_effect(ledger_name, token_name)

		self.assertEqual(calls["n"], 2)
		self.assertEqual(frappe.db.get_value("Automation Effect Ledger", ledger_name, "status"), "COMPLETED")
		self.assertEqual(frappe.db.get_value("Automation Run", run_name, "status"), "COMPLETED")

	def test_sweeper_finishes_an_effect_whose_provider_result_was_kept(self):
		lead, run_name, token_name, ledger_name = self.email_run("Finalize sweep")
		with (
			self.fake_queue_email(lead),
			patch.object(engine, "ROLLBACK_SAFE_EXTERNAL_NODE_TYPES", frozenset()),
			patch.object(engine, "_finish_or_continue", side_effect=frappe.QueryDeadlockError(LOCK_CONFLICT)),
			patch.object(frappe, "log_error"),
		):
			engine.execute_external_effect(ledger_name, token_name)
		self.assertEqual(frappe.db.get_value("Automation Effect Ledger", ledger_name, "status"), "PROCESSING")
		frappe.db.set_value(
			"Automation Effect Ledger", ledger_name, "modified",
			add_to_date(now_datetime(), minutes=-60), update_modified=False,
		)
		self.assertGreaterEqual(recover_stale_external_effects(), 1)
		self.assertEqual(frappe.db.get_value("Automation Effect Ledger", ledger_name, "status"), "COMPLETED")
		self.assertNotEqual(frappe.db.get_value("Automation Run", run_name, "error_code"), "WF_UNKNOWN_COMMIT")

	def test_direct_unknown_commit_leaves_the_run_reason_and_an_incident(self):
		from finbyzai.workflow_builder.external import AutomationUnknownCommitError

		lead, run_name, token_name, ledger_name = self.email_run("Finalize unknown")
		with patch(
			"finbyzai.workflow_builder.external.execute_external",
			side_effect=AutomationUnknownCommitError("provider timed out after send"),
		):
			engine.execute_external_effect(ledger_name, token_name)
		self.assertEqual(frappe.db.get_value("Automation Effect Ledger", ledger_name, "status"), "UNKNOWN_COMMIT")
		run = frappe.db.get_value("Automation Run", run_name, ["error_code", "error_message"], as_dict=True)
		self.assertEqual(run.error_code, "WF_UNKNOWN_COMMIT")
		self.assertIn("timed out", run.error_message)
		self.assertTrue(frappe.db.exists("Automation Incident", {"last_message": ["like", "%timed out%"]}))

	def test_only_recent_dead_outbox_events_make_runtime_unhealthy(self):
		frappe.db.delete("Automation Outbox Event", {"status": "DEAD"})
		event = frappe.get_doc(
			{
				"doctype": "Automation Outbox Event",
				"event_id": frappe.generate_hash(length=32),
				"event_type": "ON_UPDATE",
				"object_doctype": "User",
				"object_name": "Administrator",
				"status": "DEAD",
				"error_code": "QueryDeadlockError",
			}
		).insert(ignore_permissions=True)
		self.assertIn("OUTBOX_DEAD", runtime_health()["reasons"])

		frappe.db.set_value(
			"Automation Outbox Event",
			event.name,
			"modified",
			add_to_date(now_datetime(), days=-30),
			update_modified=False,
		)
		health = runtime_health()
		self.assertNotIn("OUTBOX_DEAD", health["reasons"])
		self.assertEqual(health["outbox"]["DEAD"], 1)
		self.assertEqual(health["outbox_recent_dead"], 0)


class TestFailureCode(IntegrationTestCase):
	def test_non_automation_errors_are_named_by_class(self):
		from finbyzai.workflow_builder.errors import AutomationError

		self.assertEqual(engine._failure_code(AutomationError("x")), "WF_VALIDATION_ERROR")
		self.assertEqual(engine._failure_code(TypeError("x")), "TypeError")
		self.assertEqual(engine._failure_code(frappe.MandatoryError("x")), "MandatoryError")

	def test_unexpected_failure_logs_a_traceback_and_keeps_its_own_code(self):
		from unittest.mock import MagicMock

		run, token, attempt = MagicMock(), MagicMock(), MagicMock()
		run.name, run.workflow, run.workflow_version = "RUN-X", "WF-X", "V-X"
		token.attempts, token.node_id = 1, "n1"
		with (
			patch.object(frappe, "log_error") as log_error,
			patch.object(engine, "increment_metric"),
			patch.object(engine, "record_incident") as incident,
			patch.object(engine, "_append_event"),
			patch.object(engine, "_resolve_subflow_if_any"),
		):
			engine._handle_failure(run, token, attempt, KeyError("missing"))
		log_error.assert_called_once()
		self.assertEqual(run.error_code, "KeyError")
		self.assertEqual(incident.call_args.kwargs["error_code"], "KeyError")
