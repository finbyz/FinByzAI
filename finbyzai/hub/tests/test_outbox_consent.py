"""TASK41812 follow-up: workflow email and SMS leave through the Channel Outbox, and
consent.can_send also checks the workflow's Automation Suppression Rules."""

import contextlib
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from finbyzai.hub.channels import consent, outbox
from finbyzai.workflow_builder.errors import AutomationError, AutomationTransientError
from finbyzai.workflow_builder.external import (
	AutomationUnknownCommitError,
	queue_email,
	send_frappe_sms,
)

WORKFLOW = "outbox-consent-test-workflow"
LEAD = ("Lead", "outbox-consent-test-lead")
BLOCK_ADA = {"kind": "predicate", "field": "first_name", "operator": "eq", "value": "Ada"}


def _rule(**values):
	doc = frappe.get_doc(
		{
			"doctype": "Automation Suppression Rule",
			"workflow": WORKFLOW,
			"title": "No Ada",
			"enabled": 1,
			"condition_json": frappe.as_json(BLOCK_ADA),
			**values,
		}
	)
	return doc.insert(ignore_permissions=True, ignore_links=True).name


def _consent(status, *, channel="ALL", purpose="ALL", recipient=None):
	return frappe.get_doc(
		{
			"doctype": "Automation Consent Record",
			"record_doctype": LEAD[0],
			"record_name": LEAD[1],
			"channel": channel,
			"purpose": purpose,
			"recipient": recipient,
			"status": status,
			"effective_at": add_to_date(now_datetime(), seconds=-5),
		}
	).insert(ignore_permissions=True, ignore_links=True).name


class _Clean(IntegrationTestCase):
	"""The runner rolls back only after the whole module, so each test starts clean."""

	def setUp(self):
		frappe.db.delete("Automation Suppression Rule", {"workflow": WORKFLOW})
		frappe.db.delete("Automation Consent Record", {"record_name": LEAD[1]})
		frappe.db.delete(outbox.OUTBOX, {"reference_name": LEAD[1]})
		frappe.db.delete(outbox.OUTBOX, {"send_key": ("like", "k-%")})


def _row(key):
	return frappe.db.get_value(
		outbox.OUTBOX, {"send_key": key}, ["status", "channel", "attempts", "provider_id", "last_error"], as_dict=True
	)


class TestSuppressionInCanSend(_Clean):
	def test_a_matching_rule_of_the_workflow_blocks_the_send(self):
		_rule()
		decision = consent.can_send(LEAD, "SMS", "workflow", workflow=WORKFLOW, record=frappe._dict(first_name="Ada"))
		self.assertFalse(decision.allowed)
		self.assertEqual(decision.code, "suppressed")
		self.assertIn("No Ada", decision.reason)

	def test_a_rule_that_does_not_match_or_is_off_or_expired_lets_it_through(self):
		_rule()
		_rule(title="Off", enabled=0, condition_json=frappe.as_json({**BLOCK_ADA, "value": "Bob"}))
		_rule(title="Old", valid_until=add_to_date(now_datetime(), days=-1), condition_json=frappe.as_json({**BLOCK_ADA, "value": "Bob"}))
		bob = frappe._dict(first_name="Bob")
		self.assertTrue(consent.can_send(LEAD, "SMS", "workflow", workflow=WORKFLOW, record=bob))
		# another workflow's rule never applies
		self.assertTrue(consent.can_send(LEAD, "SMS", "workflow", workflow="other", record=frappe._dict(first_name="Ada")))

	def test_the_engine_enrolment_check_uses_the_same_lookup(self):
		from finbyzai.workflow_builder import engine

		name = _rule()
		self.assertEqual(engine._matching_suppression(WORKFLOW, frappe._dict(first_name="Ada")).name, name)
		self.assertIsNone(engine._matching_suppression(WORKFLOW, frappe._dict(first_name="Bob")))

	def test_require_grant_and_recipient(self):
		self.assertEqual(consent.can_send(LEAD, "SMS", "workflow", require_grant=True).code, "no_grant")
		_consent("GRANTED", channel="SMS", purpose="workflow", recipient="+41790000001")
		self.assertTrue(consent.can_send(LEAD, "SMS", "workflow", recipient="+41790000001", require_grant=True))
		# a grant for one number does not cover another
		self.assertFalse(consent.can_send(LEAD, "SMS", "workflow", recipient="+41790000002", require_grant=True))

	def test_stop_blocks_every_purpose(self):
		_consent("REVOKED")
		self.assertEqual(consent.can_send(LEAD, "EMAIL", "workflow").code, "stop")


class TestDeliver(_Clean):
	def test_sent_once_and_a_second_call_is_refused(self):
		transmit = Mock(return_value=SimpleNamespace(name="EQ-1"))
		outbox.deliver("k-sent", transmit, channel="EMAIL", contacts=[LEAD], reference=LEAD)
		self.assertEqual(_row("k-sent").status, "Sent")
		self.assertEqual(_row("k-sent").provider_id, "EQ-1")
		self.assertEqual(_row("k-sent").channel, "EMAIL")
		with self.assertRaises(outbox.OutboxRefused) as refused:
			outbox.deliver("k-sent", transmit, channel="EMAIL", contacts=[LEAD])
		self.assertEqual(refused.exception.status, "Ambiguous")
		transmit.assert_called_once()

	def test_stop_blocks_before_the_transport(self):
		_consent("REVOKED")
		transmit = Mock()
		with self.assertRaises(outbox.OutboxRefused) as refused:
			outbox.deliver("k-stop", transmit, channel="SMS", contacts=[LEAD])
		self.assertEqual(refused.exception.status, "Blocked")
		self.assertEqual(_row("k-stop").status, "Blocked")
		transmit.assert_not_called()

	def test_transient_retries_and_ambiguous_is_never_sent_again(self):
		classify = {AutomationTransientError: "Retry", AutomationUnknownCommitError: "Ambiguous"}.get
		flaky = Mock(side_effect=[AutomationTransientError("busy"), AutomationUnknownCommitError("timeout")])
		for _attempt in range(2):
			with self.assertRaises(AutomationError):
				outbox.deliver("k-flaky", flaky, channel="SMS", contacts=[LEAD], classify=lambda e: classify(type(e)))
			if _attempt == 0:
				self.assertEqual(_row("k-flaky").status, "Retry")
		row = _row("k-flaky")
		self.assertEqual((row.status, row.attempts), ("Ambiguous", 2))
		with self.assertRaises(outbox.OutboxRefused):
			outbox.deliver("k-flaky", flaky, channel="SMS", contacts=[LEAD])
		self.assertEqual(flaky.call_count, 2)

	def test_the_scheduler_leaves_workflow_rows_to_their_run(self):
		with self.assertRaises(AutomationTransientError):
			outbox.deliver(
				"k-due", Mock(side_effect=AutomationTransientError("busy")), channel="SMS", contacts=[LEAD],
				classify=lambda e: "Retry",
			)
		frappe.db.set_value(outbox.OUTBOX, {"send_key": "k-due"}, "modified", add_to_date(now_datetime(), minutes=-5))
		with patch("frappe.enqueue") as enqueue:
			outbox.process_due()
		self.assertNotIn(
			frappe.db.get_value(outbox.OUTBOX, {"send_key": "k-due"}, "name"),
			[call.kwargs.get("name") for call in enqueue.call_args_list],
		)


class TestWorkflowSendsUseTheOutbox(_Clean):
	RUN = SimpleNamespace(name="RUN-OUTBOX-1", workflow=WORKFLOW, record_doctype=LEAD[0], record_name=LEAD[1])

	def _sms(self, record=None, effect_key="effect-sms"):
		config = {
			"recipient": {"kind": "literal", "value": "+41 79 000 00 01"},
			"message": {"kind": "literal", "value": "Hello"},
			"require_consent": 0,
		}
		with (
			patch("finbyzai.workflow_builder.external.external_actions_enabled", return_value=True),
			patch("frappe.get_hooks", return_value=[]),
			patch("finbyzai.workflow_builder.external._send_sms_via_frappe_gateway", return_value=202) as gateway,
		):
			try:
				return send_frappe_sms(self.RUN, config, record=record or frappe._dict(first_name="Bob"), outputs={}, effect_key=effect_key), gateway
			except AutomationError as exc:
				return exc, gateway

	def test_sms_is_recorded_in_the_outbox(self):
		result, gateway = self._sms()
		self.assertEqual(result["status"], "SENT")
		gateway.assert_called_once()
		row = frappe.get_all(outbox.OUTBOX, filters={"source_name": self.RUN.name}, fields=["status", "channel", "provider_id", "reference_name"])
		self.assertEqual(row, [{"status": "Sent", "channel": "SMS", "provider_id": "202", "reference_name": LEAD[1]}])

	def test_a_suppression_rule_stops_the_sms_at_send_time(self):
		_rule()
		result, gateway = self._sms(record=frappe._dict(first_name="Ada"), effect_key="effect-sms-2")
		self.assertIsInstance(result, AutomationError)
		self.assertIn("No Ada", str(result))
		gateway.assert_not_called()

	def test_a_resent_sms_step_that_may_have_gone_out_is_not_sent_again(self):
		_result, gateway = self._sms(effect_key="effect-sms-3")
		again, gateway_again = self._sms(effect_key="effect-sms-3")
		self.assertIsInstance(again, AutomationUnknownCommitError)
		gateway_again.assert_not_called()

	def test_email_is_recorded_and_a_stop_suppresses_it(self):
		content = {"subject": "Hi", "message": "<p>Hi</p>", "raw_html": False, "email_template": None, "content_hash": "h"}
		config = {"recipient": {"kind": "literal", "value": "ada@example.com"}}
		patches = (
			patch("finbyzai.workflow_builder.external.external_actions_enabled", return_value=True),
			patch("finbyzai.workflow_builder.external.resolve_email_content", return_value=content),
			patch("finbyzai.workflow_builder.external._native_email_recipient_exclusion", return_value=None),
			patch("finbyzai.workflow_builder.external._reach_recipient_exclusion", return_value=None),
			# keep the Reach policy path out of this test; the outbox is what is checked
			patch("finbyzreach.consent.policy_ready", return_value=False)
			if "finbyzreach" in frappe.get_installed_apps()
			else contextlib.nullcontext(),
			patch("finbyzai.workflow_builder.external._create_outbound_communication", return_value=None),
			patch("finbyzai.workflow_builder.external.decorate_workflow_email_links", side_effect=lambda m, c: (m, 0)),
		)
		with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
			with patch.object(frappe, "sendmail", return_value=SimpleNamespace(name="EQ-OUT-1")) as sendmail:
				result = queue_email(self.RUN, config, record=frappe._dict(first_name="Bob"), outputs={}, effect_key="effect-mail")
			self.assertEqual(result["email_queue"], "EQ-OUT-1")
			sendmail.assert_called_once()
			self.assertEqual(
				frappe.db.get_value(outbox.OUTBOX, {"source_name": self.RUN.name, "channel": "EMAIL"}, ["status", "provider_id"]),
				("Sent", "EQ-OUT-1"),
			)
			_consent("REVOKED")
			with patch.object(frappe, "sendmail") as sendmail:
				blocked = queue_email(self.RUN, config, record=frappe._dict(first_name="Bob"), outputs={}, effect_key="effect-mail-2")
			sendmail.assert_not_called()
			self.assertTrue(blocked["suppressed"])
			self.assertEqual(blocked["suppression_reason"], "The contact sent STOP.")
