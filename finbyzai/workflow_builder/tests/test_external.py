from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe
import requests
from frappe.tests import IntegrationTestCase

from finbyzai.workflow_builder.errors import AutomationError, AutomationTransientError
from finbyzai.workflow_builder.external import (
	_sender_address,
	AutomationUnknownCommitError,
	MAX_WEBHOOK_RESPONSE_BYTES,
	_create_outbound_communication,
	_consume_rate_limit,
	_native_email_recipient_exclusion,
	_normalise_sms_recipient,
	_post_pinned,
	_safe_webhook_url,
	_send_sms_via_frappe_gateway,
	execute_asana,
	execute_external,
	queue_email,
	repair_email_queue_communication,
	send_instagram_message,
	send_frappe_sms,
	transport_readiness,
)
from finbyzai.workflow_builder.engine import _claim_effect
from finbyzai.workflow_builder.schema import canonical_json


class TestAutomationExternalSafety(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		# Most tests here cover the pre-migration email path; the policy path has its own tests below.
		patcher = patch("finbyzreach.consent.policy_ready", return_value=False)
		patcher.start()
		self.addCleanup(patcher.stop)

	def _policy_email(self, email_type, *, consent_required, reach_reason=None):
		"""Run queue_email on the policy path up to the point where it would build the message."""

		class Reached(Exception):
			pass

		run = SimpleNamespace(record_doctype="Lead", record_name="LEAD-1")
		config = {
			"content_mode": "template",
			"email_template": "Welcome",
			"recipient": {"kind": "literal", "value": "person@example.com"},
			"subscription_topic": email_type,
		}
		content = {"subject": "Hi", "message": "<p>Hi</p>", "raw_html": True, "email_template": "Welcome", "email_type": email_type}
		policy = frappe._dict(available=True, consent_required=consent_required)
		with (
			patch("finbyzai.workflow_builder.external.external_actions_enabled", return_value=True),
			patch("finbyzai.workflow_builder.external.resolve_email_content", return_value=content),
			patch("finbyzreach.consent.policy_ready", return_value=True),
			patch("finbyzreach.consent.email_policy", return_value=policy),
			patch("finbyzai.workflow_builder.external._reach_recipient_exclusion", return_value=reach_reason),
			patch("finbyzai.workflow_builder.external._native_email_recipient_exclusion", return_value=None) as native,
			patch("finbyzreach.subscription_preferences.address_urls", side_effect=Reached) as urls,
		):
			try:
				result = queue_email(run, config, record={}, outputs={})
			except Reached:
				result = None
		return result, native, urls

	def test_marketing_email_without_unsubscribe_link_is_skipped_with_an_incident_not_failed(self):
		run = SimpleNamespace(name="RUN-U", workflow="WF-U", record_doctype="Lead", record_name="LEAD-1")
		config = {
			"content_mode": "template", "email_template": "Welcome",
			"recipient": {"kind": "literal", "value": "person@example.com"},
			"subscription_topic": "Marketing E-Mails",
		}
		content = {"subject": "Hi", "message": "<p>No link here</p>", "raw_html": True,
			"email_template": "Welcome", "email_type": "Marketing E-Mails"}
		with (
			patch("finbyzai.workflow_builder.external.external_actions_enabled", return_value=True),
			patch("finbyzai.workflow_builder.external.resolve_email_content", return_value=content),
			patch("finbyzreach.consent.policy_ready", return_value=True),
			patch("finbyzreach.consent.email_policy", return_value=frappe._dict(available=True, consent_required=1)),
			patch("finbyzai.workflow_builder.external._reach_recipient_exclusion", return_value=None),
			patch("finbyzai.workflow_builder.external._native_email_recipient_exclusion", return_value=None),
			patch("finbyzreach.subscription_preferences.address_urls", return_value={"unsubscribe_url": "https://example.com/u?x=1"}),
			patch("finbyzai.workflow_builder.observability.record_incident") as incident,
		):
			result = queue_email(run, config, record={}, outputs={})
		self.assertTrue(result["suppressed"])
		self.assertIsNone(result["email_queue"])
		self.assertEqual(incident.call_args.kwargs["error_code"], "UNSUBSCRIBE_MISSING")
		self.assertEqual(incident.call_args.kwargs["run"], "RUN-U")

	def test_marketing_email_is_skipped_for_an_unsubscribed_contact(self):
		result, _native, urls = self._policy_email("Marketing E-Mails", consent_required=1, reach_reason="Unsubscribed")
		self.assertTrue(result["suppressed"])
		self.assertEqual(result["suppression_reason"], "Unsubscribed")
		urls.assert_not_called()

	def test_marketing_email_also_checks_native_opt_outs(self):
		_result, native, _urls = self._policy_email("Marketing E-Mails", consent_required=1)
		native.assert_called_once()

	def test_optional_consent_marketing_still_checks_native_opt_outs(self):
		_result, native, _urls = self._policy_email("Marketing E-Mails", consent_required=0)
		native.assert_called_once()

	def test_transactional_email_ignores_marketing_opt_outs(self):
		result, native, urls = self._policy_email("Transactional", consent_required=0)
		self.assertIsNone(result)  # reached message building: not suppressed
		urls.assert_called_once()
		native.assert_not_called()

	def _real_consent_boundary(self, status, *, test_recipient=None, consent_required=1,
			deliver_while_pending=0, email_type="Updates"):
		class ReachedMessageBuilding(Exception):
			pass

		run = SimpleNamespace(record_doctype="Lead", record_name="LEAD-1")
		config = {"recipient": {"kind": "literal", "value": "person@example.com"}, "subscription_topic": email_type}
		content = {"subject": "Hi", "message": "<p>Hi</p>", "raw_html": True, "email_type": email_type}
		policy = frappe._dict(available=True, name=email_type, consent_required=consent_required,
			deliver_while_pending=deliver_while_pending)
		with (
			patch("finbyzai.workflow_builder.external.external_actions_enabled", return_value=True),
			patch("finbyzai.workflow_builder.external.resolve_email_content", return_value=content),
			patch.object(frappe, "get_installed_apps", return_value=["finbyzreach"]),
			patch("finbyzreach.consent.policy_ready", return_value=True),
			patch("finbyzreach.consent.email_policy", return_value=policy),
			patch("finbyzreach.consent.suppressed_addresses", return_value={}),
			patch("finbyzreach.consent._", side_effect=lambda value: value),
			patch.object(
				frappe.db, "get_value",
				return_value=frappe._dict(status=status, confirmation_expires_on=None) if status else None,
			),
			patch("finbyzreach.email_marketing.test_recipient_exclusion",
				return_value="Unsubscribed" if status == "Unsubscribed" and email_type != "Transactional" else None),
			patch("finbyzai.workflow_builder.external._native_email_recipient_exclusion", return_value=None),
			patch("finbyzreach.subscription_preferences.address_urls", side_effect=ReachedMessageBuilding) as urls,
			patch("finbyzai.workflow_builder.external._create_outbound_communication") as communication,
			patch.object(frappe, "sendmail") as sendmail,
		):
			try:
				result = queue_email(run, config, record={}, outputs={}, test_recipient=test_recipient)
			except ReachedMessageBuilding:
				result = None
		communication.assert_not_called()
		sendmail.assert_not_called()
		return result, urls.called

	def test_normal_workflow_requires_real_consent_before_creating_mail_records(self):
		for status in (None, "Pending", "Unsubscribed", "Subscribed"):
			with self.subTest(status=status):
				result, reached = self._real_consent_boundary(status)
				self.assertEqual(reached, status == "Subscribed")
				if status != "Subscribed":
					self.assertTrue(result["suppressed"])
					self.assertIsNone(result["communication"])
					self.assertIsNone(result["email_queue"])

	def test_explicit_workflow_preview_keeps_reviewer_exemption_but_not_opt_outs(self):
		for status in (None, "Pending", "Unsubscribed"):
			with self.subTest(status=status):
				result, reached = self._real_consent_boundary(status, test_recipient="reviewer@example.com")
				self.assertEqual(reached, status != "Unsubscribed")
				if status == "Unsubscribed":
					self.assertTrue(result["suppressed"])

	def test_workflow_respects_pending_delivery_policy(self):
		result, reached = self._real_consent_boundary("Pending", deliver_while_pending=1)
		self.assertTrue(reached)
		self.assertIsNone(result)

	def test_optional_and_transactional_workflows_do_not_need_positive_consent(self):
		for email_type in ("Updates", "Transactional"):
			with self.subTest(email_type=email_type):
				result, reached = self._real_consent_boundary(None, consent_required=0, email_type=email_type)
				self.assertTrue(reached)
				self.assertIsNone(result)

	def test_workflow_email_creates_frappe_automated_message_for_record_timeline(self):
		run = SimpleNamespace(record_doctype="Lead", record_name="LEAD-1")
		communication = Mock()
		with (
			patch(
				"frappe.core.doctype.communication.email._make",
				return_value={"name": "COMMUNICATION-1"},
			) as make_communication,
			patch.object(frappe, "get_doc", return_value=communication) as get_doc,
		):
			name = _create_outbound_communication(
				run,
				sender="Megasol <hello@example.com>",
				recipient="person@example.com",
				subject="Hello Ada",
				message="<p>Welcome Ada</p>",
				email_template="Lead welcome",
			)

		self.assertEqual(name, "COMMUNICATION-1")
		make_communication.assert_called_once_with(
			doctype="Lead",
			name="LEAD-1",
			content="<p>Welcome Ada</p>",
			subject="Hello Ada",
			sender="Megasol <hello@example.com>",
			recipients=["person@example.com"],
			communication_medium="Email",
			send_email=False,
			email_template="Lead welcome",
			communication_type="Automated Message",
			add_signature=False,
		)
		get_doc.assert_called_once_with("Communication", "COMMUNICATION-1")
		communication.get_outgoing_email_account.assert_called_once_with()

	def test_legacy_workflow_email_repair_uses_sent_mime_and_is_idempotent(self):
		queue = SimpleNamespace(
			name="EMAIL-QUEUE-1",
			communication=None,
			reference_doctype="Lead",
			reference_name="LEAD-1",
			sender="Megasol <hello@example.com>",
			message=(
				"MIME-Version: 1.0\nSubject: Welcome Ada\nContent-Type: text/html; charset=utf-8\n\n"
				"<p>Exact sent body</p>"
			),
			recipients=[SimpleNamespace(recipient="person@example.com")],
			status="Sent",
			creation="2026-08-24 08:43:42",
			owner="Administrator",
			message_id="message-1@example.com",
			email_account="Outreach Account",
		)
		with (
			patch.object(frappe.db, "exists", side_effect=lambda doctype, name: doctype in {"Email Queue", "Lead"}),
			patch.object(frappe, "get_doc", return_value=queue),
			patch("finbyzai.workflow_builder.external._create_outbound_communication", return_value="COMMUNICATION-1") as create_communication,
			patch.object(frappe.db, "set_value") as set_value,
		):
			name = repair_email_queue_communication(queue.name)

		self.assertEqual(name, "COMMUNICATION-1")
		create_communication.assert_called_once()
		self.assertEqual(create_communication.call_args.kwargs["subject"], "Welcome Ada")
		self.assertEqual(create_communication.call_args.kwargs["message"], "<p>Exact sent body</p>")
		self.assertEqual(set_value.call_args_list[-1].args[:4], ("Email Queue", "EMAIL-QUEUE-1", "communication", "COMMUNICATION-1"))

	def test_native_email_suppression_honours_global_frappe_unsubscribe(self):
		run = SimpleNamespace(record_doctype="Lead", record_name="LEAD-1")
		with (
			patch.object(frappe.db, "exists", return_value=True) as exists,
			patch.object(frappe, "get_all") as get_all,
		):
			reason = _native_email_recipient_exclusion(run, "PERSON@EXAMPLE.COM")

		self.assertEqual(reason, "Globally unsubscribed")
		exists.assert_called_once_with(
			"Email Unsubscribe", {"email": "person@example.com", "global_unsubscribe": 1}
		)
		get_all.assert_not_called()

	def test_native_email_suppression_honours_standard_lead_opt_out(self):
		run = SimpleNamespace(record_doctype="Lead", record_name="LEAD-1")

		def get_all(doctype, **kwargs):
			if doctype == "Lead":
				return [SimpleNamespace(disabled=0, unsubscribed=1, status="Open")]
			return []

		with (
			patch.object(frappe.db, "exists", return_value=False),
			patch.object(frappe, "get_all", side_effect=get_all),
		):
			reason = _native_email_recipient_exclusion(run, "person@example.com")

		self.assertEqual(reason, "Lead unsubscribed")

	def _marketing_send(self, config, contents):
		"""Queue one marketing workflow email; returns the sent HTML and every content render."""
		urls = {
			"unsubscribe_url": "https://example.com/unsubscribe?x=1",
			"email_preference_center_url": "https://example.com/preferences?x=1",
		}
		renders = []

		def resolve(*_args, **kwargs):
			renders.append(kwargs.get("extra_context"))
			return contents(kwargs.get("extra_context"))

		run = SimpleNamespace(record_doctype="Lead", record_name="LEAD-1")
		policy = frappe._dict(available=True, consent_required=True)
		with (
			patch("finbyzai.workflow_builder.external.external_actions_enabled", return_value=True),
			patch("finbyzai.workflow_builder.external.resolve_email_content", side_effect=resolve),
			patch("finbyzreach.consent.policy_ready", return_value=True),
			patch("finbyzreach.consent.email_policy", return_value=policy),
			patch("finbyzreach.consent.add_list_headers"),
			patch("finbyzai.workflow_builder.external._reach_recipient_exclusion", return_value=None),
			patch("finbyzai.workflow_builder.external._native_email_recipient_exclusion", return_value=None),
			patch("finbyzreach.subscription_preferences.address_urls", return_value=urls),
			patch("finbyzai.workflow_builder.external._create_outbound_communication", return_value="COMM-1"),
			patch(
				"finbyzai.workflow_builder.external.decorate_workflow_email_links",
				side_effect=lambda message, _communication: (message, 0),
			),
			patch.object(frappe.db, "set_value"),
			patch.object(frappe, "sendmail", return_value=SimpleNamespace(name="QUEUE-1")) as sendmail,
		):
			queue_email(run, config, record={"language": "de"}, outputs={})
		return sendmail.call_args.kwargs["content"], renders

	def test_template_email_gets_its_own_working_unsubscribe_link_and_no_second_one(self):
		"""EM-11: the template's Unsubscribe block gets this recipient's link; no system footer."""
		config = {
			"content_mode": "template",
			"email_template": "Stammtisch DE",
			"recipient": {"kind": "literal", "value": "person@example.com"},
			"subscription_topic": "Stammtisch Newsletter",
		}

		def contents(extra_context):
			href = (extra_context or {}).get("unsubscribe_url") or "#"
			return {
				"content_mode": "template",
				"subject": "Hallo",
				"message": f'<html><body><p>Hallo</p><a href="{href}">Abmelden</a></body></html>',
				"raw_html": True,
				"email_template": "Stammtisch DE",
				"email_type": "Stammtisch Newsletter",
			}

		html, renders = self._marketing_send(config, contents)
		self.assertEqual(renders[0], None)
		self.assertEqual(renders[1]["unsubscribe_url"], "https://example.com/unsubscribe?x=1")
		self.assertEqual(html.count("https://example.com/unsubscribe?x=1"), 1)
		self.assertNotIn('href="#"', html)
		self.assertNotIn("email-preferences", html)

	def test_link_language_follows_the_email_not_the_person(self):
		"""CS-05: a French email links to the French pages, whatever language the record has."""
		from finbyzai.workflow_builder.external import _email_link_language

		with patch.object(frappe.db, "has_column", return_value=True), patch.object(frappe.db, "get_value", return_value="fr"):
			self.assertEqual(_email_link_language({"email_template": "Stammtisch FR"}, {"language": "de"}), "fr")
		with patch.object(frappe.db, "has_column", return_value=True), patch.object(frappe.db, "get_value", return_value=None):
			self.assertEqual(_email_link_language({"email_template": "Old email"}, {"language": "it"}), "it")
		self.assertEqual(_email_link_language({"email_template": None}, {}), "de")

	def test_email_action_uses_rendered_template_and_returns_traceable_outputs(self):
		run = SimpleNamespace(record_doctype="Lead", record_name="LEAD-1")
		config = {
			"content_mode": "template",
			"email_template": "Lead welcome",
			"recipient": {"kind": "literal", "value": "person@example.com"},
			"sender_name": "Megasol",
			"sender_email": "hello@example.com",
			"reply_to": "reply@example.com",
		}
		content = {
			"subject": "Hello Ada",
			"message": '<html><body><a href="https://example.com/welcome">Welcome Ada</a></body></html>',
			"raw_html": True,
			"email_template": "Lead welcome",
			"content_hash": "content-123",
		}
		tracked_message = (
			'<html><body><a href="https://example.com/tracked">Welcome Ada</a></body></html>'
		)
		tracked_raw_message = (
			'<html><body><a href="https://example.com/tracked">Welcome Ada</a>'
			'<div class="email-pixel" aria-hidden="true" '
			'style="display:none!important;max-height:0;overflow:hidden">'
			'<!--email_open_check--></div></body></html>'
		)
		queue = SimpleNamespace(name="EMAIL-QUEUE-1")
		with (
			patch("finbyzai.workflow_builder.external.external_actions_enabled", return_value=True),
			patch("finbyzai.workflow_builder.external._require_consent") as require_consent,
			patch("finbyzai.workflow_builder.external._native_email_recipient_exclusion", return_value=None),
			patch("finbyzai.workflow_builder.external._reach_recipient_exclusion", return_value=None),
			patch("finbyzai.workflow_builder.external.resolve_email_content", return_value=content),
			patch.object(frappe.db, "exists", return_value=True),
			patch("finbyzai.workflow_builder.external._create_outbound_communication", return_value="COMMUNICATION-1") as create_communication,
			patch(
				"finbyzai.workflow_builder.external.decorate_workflow_email_links",
				return_value=(tracked_message, 1),
			) as decorate_links,
			patch.object(frappe.db, "set_value") as set_value,
			patch.object(frappe, "sendmail", return_value=queue) as sendmail,
		):
			result = queue_email(run, config, record={"lead_name": "Ada"}, outputs={})

		require_consent.assert_not_called()
		create_communication.assert_called_once_with(
			run,
			sender="Megasol <hello@example.com>",
			recipient="person@example.com",
			subject="Hello Ada",
			message=content["message"],
			email_template="Lead welcome",
		)
		decorate_links.assert_called_once_with(content["message"], "COMMUNICATION-1")
		set_value.assert_called_once_with(
			"Communication",
			"COMMUNICATION-1",
			"content",
			tracked_raw_message,
			update_modified=False,
		)
		sendmail.assert_called_once_with(
			recipients=["person@example.com"],
			sender="Megasol <hello@example.com>",
			reply_to="reply@example.com",
			subject="Hello Ada",
			content=tracked_raw_message,
			delayed=True,
			reference_doctype="Lead",
			reference_name="LEAD-1",
			communication="COMMUNICATION-1",
			add_unsubscribe_link=1,
			unsubscribe_message="Unsubscribe",
			raw_html=True,
			add_css=False,
		)
		self.assertEqual(
			result,
			{
				"email_queue": "EMAIL-QUEUE-1",
				"communication": "COMMUNICATION-1",
				"recipient": "person@example.com",
				"sender": "Megasol <hello@example.com>",
				"reply_to": "reply@example.com",
				"email_template": "Lead welcome",
				"content_hash": "content-123",
				"subscription_topic": None,
				"suppressed": False,
				"suppression_reason": None,
			},
		)

	def test_email_action_completes_as_suppressed_for_reach_topic_opt_out(self):
		run = SimpleNamespace(record_doctype="Lead", record_name="LEAD-1")
		config = {
			"content_mode": "inline",
			"recipient": {"kind": "literal", "value": "person@example.com"},
			"subscription_topic": "Product Updates",
		}
		content = {"subject": "Hello", "message": "Body", "raw_html": False, "email_template": None, "content_hash": "hash"}
		with (
			patch("finbyzai.workflow_builder.external.external_actions_enabled", return_value=True),
			patch("finbyzai.workflow_builder.external.resolve_email_content", return_value=content),
			patch.object(frappe, "get_installed_apps", return_value=["finbyzreach"]),
			patch.object(frappe.db, "exists", return_value=True),
			patch("finbyzai.workflow_builder.external._native_email_recipient_exclusion", return_value=None),
			patch("finbyzai.workflow_builder.external._reach_recipient_exclusion", return_value="Unsubscribed from topic Product Updates"),
			patch.object(frappe, "sendmail") as sendmail,
		):
			result = queue_email(run, config, record={}, outputs={})

		self.assertTrue(result["suppressed"])
		self.assertEqual(result["suppression_reason"], "Unsubscribed from topic Product Updates")
		self.assertEqual(result["subscription_topic"], "Product Updates")
		self.assertIsNone(result["email_queue"])
		sendmail.assert_not_called()

	def test_email_action_rolls_back_communication_when_queue_creation_fails(self):
		run = SimpleNamespace(record_doctype="Lead", record_name="LEAD-1")
		config = {
			"content_mode": "inline",
			"recipient": {"kind": "literal", "value": "person@example.com"},
		}
		content = {
			"subject": "Hello",
			"message": "Body",
			"raw_html": False,
			"email_template": None,
			"content_hash": None,
		}
		with (
			patch("finbyzai.workflow_builder.external.external_actions_enabled", return_value=True),
			patch("finbyzai.workflow_builder.external.resolve_email_content", return_value=content),
			patch("finbyzai.workflow_builder.external._native_email_recipient_exclusion", return_value=None),
			patch("finbyzai.workflow_builder.external._create_outbound_communication", return_value="COMMUNICATION-1"),
			patch.object(frappe, "sendmail", return_value=None),
			patch.object(frappe.db, "rollback") as rollback,
			patch.object(frappe.db, "release_savepoint") as release_savepoint,
			self.assertRaisesRegex(AutomationError, "Email Queue"),
		):
			queue_email(run, config, record={}, outputs={})

		rollback.assert_called_once_with(save_point="automation_workflow_email")
		release_savepoint.assert_not_called()

	def test_email_action_enforces_native_global_opt_out_before_reach_topic_check(self):
		run = SimpleNamespace(record_doctype="Lead", record_name="LEAD-1")
		config = {
			"content_mode": "inline",
			"recipient": {"kind": "literal", "value": "person@example.com"},
			"subscription_topic": "Product Updates",
		}
		content = {"subject": "Hello", "message": "Body", "raw_html": False, "email_template": None, "content_hash": "hash"}
		with (
			patch("finbyzai.workflow_builder.external.external_actions_enabled", return_value=True),
			patch("finbyzai.workflow_builder.external.resolve_email_content", return_value=content),
			patch.object(frappe, "get_installed_apps", return_value=["finbyzreach"]),
			patch.object(frappe.db, "exists", return_value=True),
			patch("finbyzai.workflow_builder.external._native_email_recipient_exclusion", return_value="Globally unsubscribed"),
			patch("finbyzai.workflow_builder.external._reach_recipient_exclusion") as reach_check,
			patch.object(frappe, "sendmail") as sendmail,
		):
			result = queue_email(run, config, record={}, outputs={})

		self.assertTrue(result["suppressed"])
		self.assertEqual(result["suppression_reason"], "Globally unsubscribed")
		reach_check.assert_not_called()
		sendmail.assert_not_called()

	def test_non_lead_email_ignores_stale_reach_topic_and_uses_native_unsubscribe(self):
		run = SimpleNamespace(record_doctype="Customer", record_name="CUSTOMER-1")
		config = {
			"content_mode": "inline",
			"recipient": {"kind": "literal", "value": "person@example.com"},
			"subscription_topic": "Product Updates",
		}
		content = {"subject": "Hello", "message": "Body", "raw_html": False, "email_template": None, "content_hash": "hash"}
		with (
			patch("finbyzai.workflow_builder.external.external_actions_enabled", return_value=True),
			patch("finbyzai.workflow_builder.external.resolve_email_content", return_value=content),
			patch("finbyzai.workflow_builder.external._native_email_recipient_exclusion", return_value="Globally unsubscribed") as native_check,
			patch("finbyzai.workflow_builder.external._reach_recipient_exclusion") as reach_check,
			patch.object(frappe, "get_installed_apps") as installed_apps,
			patch.object(frappe.db, "exists") as exists,
			patch.object(frappe, "sendmail") as sendmail,
		):
			result = queue_email(run, config, record={}, outputs={})

		self.assertTrue(result["suppressed"])
		self.assertEqual(result["suppression_reason"], "Globally unsubscribed")
		self.assertIsNone(result["subscription_topic"])
		native_check.assert_called_once_with(run, "person@example.com")
		reach_check.assert_not_called()
		exists.assert_not_called()
		sendmail.assert_not_called()

	def test_non_lead_email_uses_global_unsubscribe_endpoint_with_exact_record_reference(self):
		run = SimpleNamespace(record_doctype="Customer", record_name="CUSTOMER-1")
		config = {
			"content_mode": "inline",
			"recipient": {"kind": "literal", "value": "person@example.com"},
		}
		content = {"subject": "Hello", "message": "Body", "raw_html": False, "email_template": None, "content_hash": "hash"}
		queue = SimpleNamespace(name="EMAIL-QUEUE-1")
		with (
			patch("finbyzai.workflow_builder.external.external_actions_enabled", return_value=True),
			patch("finbyzai.workflow_builder.external.resolve_email_content", return_value=content),
			patch("finbyzai.workflow_builder.external._native_email_recipient_exclusion", return_value=None),
			patch("finbyzai.workflow_builder.external._create_outbound_communication", return_value="COMMUNICATION-1"),
			patch("finbyzai.workflow_builder.external.decorate_workflow_email_links", return_value=("Body", 0)),
			patch.object(frappe, "sendmail", return_value=queue) as sendmail,
		):
			result = queue_email(run, config, record={}, outputs={})

		self.assertFalse(result["suppressed"])
		self.assertEqual(sendmail.call_args.kwargs["reference_doctype"], "Customer")
		self.assertEqual(sendmail.call_args.kwargs["reference_name"], "CUSTOMER-1")
		self.assertEqual(
			sendmail.call_args.kwargs["unsubscribe_method"],
			"/api/method/finbyzai.workflow_builder.integrations.unsubscribe_workflow_email",
		)

	def test_email_action_rechecks_outgoing_sender_at_execution_time(self):
		run = SimpleNamespace(record_doctype="Lead", record_name="LEAD-1")
		config = {
			"content_mode": "inline",
			"recipient": {"kind": "literal", "value": "person@example.com"},
			"sender_email": "disabled@example.com",
		}
		content = {
			"subject": "Hello",
			"message": "Body",
			"raw_html": False,
			"email_template": None,
			"content_hash": None,
		}
		with (
			patch("finbyzai.workflow_builder.external.external_actions_enabled", return_value=True),
			patch("finbyzai.workflow_builder.external.resolve_email_content", return_value=content),
			patch.object(frappe.db, "exists", return_value=False),
			patch.object(frappe, "sendmail") as sendmail,
			self.assertRaisesRegex(AutomationError, "enabled outgoing Email Account"),
		):
			queue_email(run, config, record={}, outputs={})
		sendmail.assert_not_called()

	def test_webhook_rate_limit_uses_one_atomic_redis_operation(self):
		with patch.object(frappe.cache, "eval", return_value=3) as evaluate:
			_consume_rate_limit("Provider A", 3)

		args = evaluate.call_args.args
		self.assertIn("redis.call('INCR', KEYS[1])", args[0])
		self.assertIn("redis.call('EXPIRE', KEYS[1], ARGV[1])", args[0])
		self.assertEqual(args[1:], (1, frappe.cache.make_key("automation:webhook-rate:Provider A"), 60))

		with patch.object(frappe.cache, "eval", return_value=4), self.assertRaisesRegex(
			AutomationTransientError, "rate limit reached"
		):
			_consume_rate_limit("Provider A", 3)

	def test_transport_readiness_is_configuration_aware_and_never_claims_live_delivery(self):
		def get_all(doctype, **kwargs):
			if doctype == "Email Account":
				return [SimpleNamespace(name="Default Outgoing", default_outgoing=1)]
			if doctype == "Automation Integration Secret":
				return [SimpleNamespace(name="UAT Webhook")]
			return []

		sms = SimpleNamespace(sms_gateway_url="https://sms.example.test", message_parameter="message", receiver_parameter="to")
		with (
			patch.object(frappe, "get_all", side_effect=get_all),
			patch.object(frappe, "get_hooks", return_value=[]),
			patch.object(frappe, "get_single", return_value=sms),
		):
			readiness = transport_readiness()

		self.assertTrue(all(readiness[name]["configured"] for name in ("email", "sms", "webhook")))
		self.assertFalse(any(readiness[name]["live_verified"] for name in ("email", "sms", "webhook")))

	def test_consent_doctype_supports_every_external_channel(self):
		field = frappe.get_meta("Automation Consent Record").get_field("channel")
		# The hub's channel gateway made this a free Data field, so a new channel needs no
		# schema change. A Select must still list every external channel.
		self.assertIn(field.fieldtype, {"Data", "Select"})
		if field.fieldtype == "Select":
			self.assertEqual(set((field.options or "").splitlines()), {"EMAIL", "SMS", "WEBHOOK", "INSTAGRAM"})

	def test_instagram_action_builds_meta_payload_and_uses_instagram_consent(self):
		run = SimpleNamespace(record_doctype="Lead", record_name="LEAD-1")
		config = {
			"integration_secret": "Meta",
			"url": "https://graph.facebook.com/v23.0/me/messages",
			"recipient_id": {"kind": "record_field", "field": "instagram_id"},
			"last_inbound_at": {"kind": "record_field", "field": "last_instagram_message_at"},
			"message": {"kind": "literal", "value": "Hello from the workflow"},
			"purpose": "support",
			"require_consent": 1,
		}
		with patch("finbyzai.workflow_builder.external.send_webhook", return_value={"status_code": 200}) as webhook:
			result = send_instagram_message(
				run,
				config,
				record={"instagram_id": "17841400000000000", "last_instagram_message_at": frappe.utils.now_datetime()},
				outputs={},
				effect_key="instagram-effect",
			)

		forwarded = webhook.call_args.args[1]
		self.assertEqual(forwarded["_consent_channel"], "INSTAGRAM")
		self.assertEqual(forwarded["consent_recipient"], "17841400000000000")
		self.assertEqual(
			forwarded["payload"],
			{"recipient": {"id": "17841400000000000"}, "message": {"text": "Hello from the workflow"}},
		)
		self.assertEqual(result["recipient_id"], "17841400000000000")

	def test_instagram_dm_is_skipped_outside_the_24_hour_window(self):
		run = SimpleNamespace(record_doctype="Lead", record_name="LEAD-1")
		base = {
			"integration_secret": "Meta",
			"url": "https://graph.facebook.com/v23.0/me/messages",
			"recipient_id": {"kind": "record_field", "field": "instagram_id"},
			"last_inbound_at": {"kind": "record_field", "field": "last_instagram_message_at"},
			"message": {"kind": "literal", "value": "Hello"},
		}
		old = frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-30)
		for last_inbound in (old, None):
			with self.subTest(last_inbound=last_inbound), patch("finbyzai.workflow_builder.external.send_webhook") as webhook:
				result = send_instagram_message(
					run, base, record={"instagram_id": "1784", "last_instagram_message_at": last_inbound}, outputs={}, effect_key="k"
				)
			webhook.assert_not_called()
			self.assertTrue(result["skipped"])
			self.assertEqual(result["reason"], "OUTSIDE_24H_WINDOW")

	def test_asana_action_uses_installed_integration_and_returns_stable_output(self):
		settings = SimpleNamespace(enabled=1, workspace_gid="workspace-1")
		payload = {"name": "Follow up", "notes": "Created from FinbyzAI"}
		response = {"gid": "task-1", "name": "Follow up", "permalink_url": "https://app.asana.com/0/task-1"}
		with (
			patch.object(frappe, "get_installed_apps", return_value=["asana_integration"]),
			patch.object(frappe, "get_cached_doc", return_value=settings),
			patch("asana_integration.client.create_task", return_value=response) as create_task,
		):
			result = execute_asana(
				{"operation": "create_task", "payload": payload},
				record={},
				outputs={},
			)

		create_task.assert_called_once_with({**payload, "workspace": "workspace-1"})
		self.assertEqual(result, {**response, "operation": "create_task"})

	def test_asana_update_retries_when_the_new_task_is_not_visible_yet(self):
		settings = SimpleNamespace(enabled=1, workspace_gid="workspace-1")
		class NotYet(Exception):
			status = 404

		with (
			patch.object(frappe, "get_installed_apps", return_value=["asana_integration"]),
			patch.object(frappe, "get_cached_doc", return_value=settings),
			patch("asana_integration.client.update_task", side_effect=NotYet("not found")),
			self.assertRaises(AutomationTransientError),
		):
			execute_asana(
				{"operation": "update_task", "target_gid": "task-1", "payload": {"notes": "x"}},
				record={},
				outputs={},
			)

	def test_webhook_response_is_bounded_and_connection_is_released(self):
		response = Mock(status=200)
		response.read.return_value = b"x" * (MAX_WEBHOOK_RESPONSE_BYTES + 1)
		pool = Mock()
		pool.request.return_value = response
		with patch("finbyzai.workflow_builder.external.urllib3.HTTPSConnectionPool", return_value=pool), self.assertRaisesRegex(AutomationError, "1 MiB"):
			_post_pinned("https://api.example.com/events", "api.example.com", ("93.184.216.34",), b"{}", {})
		response.read.assert_called_once_with(MAX_WEBHOOK_RESPONSE_BYTES + 1, cache_content=False)
		response.release_conn.assert_called_once()
		pool.close.assert_called_once()

	def test_webhook_requires_exact_allowlisted_https_host(self):
		with self.assertRaises(AutomationError):
			_safe_webhook_url("http://api.example.com/events", {"api.example.com"})
		with self.assertRaises(AutomationError):
			_safe_webhook_url("https://127.0.0.1/events", {"127.0.0.1"})
		with self.assertRaises(AutomationError):
			_safe_webhook_url("https://other.example.com/events", {"api.example.com"})

	def test_webhook_rejects_private_dns_and_accepts_public_dns(self):
		with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("10.0.0.5", 443))]), self.assertRaises(AutomationError):
			_safe_webhook_url("https://api.example.com/events", {"api.example.com"})
		with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]):
			url, host, addresses = _safe_webhook_url("https://api.example.com/events", {"api.example.com"})
		self.assertEqual(url, "https://api.example.com/events")
		self.assertEqual(host, "api.example.com")
		self.assertEqual(addresses, ("93.184.216.34",))

	def test_sms_recipient_is_normalised_and_validated(self):
		self.assertEqual(_normalise_sms_recipient(" +41 (79) 123-45-67 "), "+41791234567")
		for invalid in ("", "not-a-number", "+12"):
			with self.assertRaises(AutomationError):
				_normalise_sms_recipient(invalid)

	def test_sms_requires_complete_gateway_settings(self):
		settings = SimpleNamespace(sms_gateway_url="", message_parameter="message", receiver_parameter="to")
		with patch("frappe.get_doc", return_value=settings), self.assertRaises(AutomationError):
			_send_sms_via_frappe_gateway("+41791234567", "Hello")

	def test_sms_gateway_has_timeout_and_reports_success(self):
		settings = SimpleNamespace(
			sms_gateway_url="https://sms.example.test/send",
			message_parameter="message",
			receiver_parameter="to",
			use_post=1,
			get=Mock(return_value=[]),
		)
		response = SimpleNamespace(status_code=202)
		with (
			patch("frappe.get_doc", return_value=settings),
			patch("frappe.core.doctype.sms_settings.sms_settings.get_headers", return_value={"Accept": "*/*"}),
			patch("requests.request", return_value=response) as request,
			patch("frappe.core.doctype.sms_settings.sms_settings.create_sms_log") as create_log,
		):
			self.assertEqual(_send_sms_via_frappe_gateway("+41791234567", "Hello"), 202)
		request.assert_called_once_with(
			"POST",
			"https://sms.example.test/send",
			headers={"Accept": "*/*"},
			timeout=(5, 20),
			data={"message": "Hello", "to": "+41791234567"},
		)
		create_log.assert_called_once()

	def test_sms_transport_errors_have_safe_retry_semantics(self):
		settings = SimpleNamespace(
			sms_gateway_url="https://sms.example.test/send",
			message_parameter="message",
			receiver_parameter="to",
			use_post=0,
			get=Mock(return_value=[]),
		)
		common = (
			patch("frappe.get_doc", return_value=settings),
			patch("frappe.core.doctype.sms_settings.sms_settings.get_headers", return_value={}),
		)
		with common[0], common[1], patch("requests.request", side_effect=requests.ConnectTimeout()):
			with self.assertRaises(AutomationTransientError):
				_send_sms_via_frappe_gateway("+41791234567", "Hello")
		with (
			patch("frappe.get_doc", return_value=settings),
			patch("frappe.core.doctype.sms_settings.sms_settings.get_headers", return_value={}),
			patch("requests.request", side_effect=requests.ReadTimeout()),
			self.assertRaises(AutomationUnknownCommitError),
		):
			_send_sms_via_frappe_gateway("+41791234567", "Hello")

	def test_sms_defaults_to_consent_and_returns_truthful_status(self):
		run = SimpleNamespace(record_doctype="Lead", record_name="LEAD-1")
		config = {
			"recipient": {"kind": "literal", "value": "+41 79 123 45 67"},
			"message": {"kind": "literal", "value": "Hello"},
		}
		with (
			patch("finbyzai.workflow_builder.external.external_actions_enabled", return_value=True),
			patch("finbyzai.workflow_builder.external._require_consent") as require_consent,
			patch("frappe.get_hooks", return_value=[]),
			patch("finbyzai.workflow_builder.external._send_sms_via_frappe_gateway", return_value=202),
		):
			result = send_frappe_sms(run, config, record={}, outputs={})
		require_consent.assert_called_once_with(
			run,
			channel="SMS",
			purpose="workflow",
			recipient="+41791234567",
			required=True,
		)
		self.assertEqual(result, {"recipient": "+41791234567", "status": "SENT", "status_code": 202, "consent_check": True})

	def test_external_dispatcher_returns_engine_result_contract(self):
		provider_output = {"status_code": 204, "response_hash": "abc"}
		with patch("finbyzai.workflow_builder.external.send_webhook", return_value=provider_output):
			result = execute_external(
				"action.webhook",
				object(),
				{},
				record={},
				outputs={},
				effect_key="effect-1",
			)
		self.assertEqual(result, {"status": "COMPLETE", "output": provider_output})

	def test_failed_effect_is_rearmed_for_safe_retry(self):
		payload = {"type": "action.send_email", "config": {"subject": "Retry"}}
		ledger = SimpleNamespace(
			status="FAILED",
			request_hash=frappe.utils.sha256_hash(canonical_json(payload)),
			result_json='{"error": "consent missing"}',
			completed_at=frappe.utils.now_datetime(),
			save=Mock(),
		)
		run = SimpleNamespace(name="ARUN-RETRY")
		token = SimpleNamespace(occurrence=1)
		node = {"id": "email"}
		with (
			patch("frappe.db.get_value", return_value="AEF-RETRY"),
			patch("frappe.get_doc", return_value=ledger),
		):
			result, completed = _claim_effect(run, token, node, payload)
		self.assertIs(result, ledger)
		self.assertFalse(completed)
		self.assertEqual(ledger.status, "STARTED")
		self.assertIsNone(ledger.result_json)
		self.assertIsNone(ledger.completed_at)
		ledger.save.assert_called_once_with(ignore_permissions=True)


class TestWorkflowEmailTypeMessage(IntegrationTestCase):
	"""WF-30: a mismatch between the e-mail's type and the step's type names both types."""

	def test_mismatch_names_both_types(self):
		run = SimpleNamespace(record_doctype="Lead", record_name="LEAD-1")
		config = {"content_mode": "template", "email_template": "Lead welcome", "subscription_topic": "Transactional",
			"recipient": {"kind": "literal", "value": "person@example.com"}}
		content = {"subject": "Hi", "message": "<p>Hi</p>", "email_template": "Lead welcome", "email_type": "Stammtisch Newsletter", "content_hash": "x"}
		with patch("finbyzai.workflow_builder.external.external_actions_enabled", return_value=True), \
			patch("finbyzai.workflow_builder.external.resolve_email_content", return_value=content), \
			patch("finbyzreach.consent.policy_ready", return_value=True):
			with self.assertRaisesRegex(AutomationError, "Stammtisch Newsletter.*Transactional"):
				queue_email(run, config, record={}, outputs={})


class TestWorkflowEmailSender(IntegrationTestCase):
	"""WF-30: the sender name set on the step is not dropped when no address is set."""

	def _sent_from(self, own, step=None, defaults=None):
		"""Run queue_email with the sender the email carries and return what reaches Frappe's sendmail."""
		run = SimpleNamespace(record_doctype="Lead", record_name="LEAD-1", name="RUN-1", workflow="AWF-1")
		config = {"content_mode": "template", "email_template": "Welcome", "recipient": {"kind": "literal", "value": "person@example.com"}, **(step or {})}
		content = {"subject": "Hi", "message": "<p>Hi</p>", "raw_html": True, "email_template": "Welcome", "content_hash": "h", "sender": own}
		with (
			patch("finbyzai.workflow_builder.external.external_actions_enabled", return_value=True),
			patch("finbyzai.workflow_builder.external._native_email_recipient_exclusion", return_value=None),
			patch("finbyzai.workflow_builder.external._reach_recipient_exclusion", return_value=None),
			patch("finbyzai.workflow_builder.external.resolve_email_content", return_value=content),
			patch.object(frappe.db, "exists", return_value=True),
			patch("finbyzai.workflow_builder.external._create_outbound_communication", return_value="C-1"),
			patch("finbyzai.workflow_builder.external.decorate_workflow_email_links", return_value=("<p>Hi</p>", 0)),
			patch.object(frappe.db, "set_value"),
			patch.object(frappe, "sendmail", return_value=SimpleNamespace(name="Q-1")) as sendmail,
			patch("finbyzreach.consent.policy_ready", return_value=False),
		):
			queue_email(run, config, record={}, outputs={}, workflow_settings={"communication": defaults or {}})
		return sendmail.call_args.kwargs["sender"], sendmail.call_args.kwargs["reply_to"]

	def test_the_senders_of_the_email_win_over_the_step_and_the_workflow(self):
		own = {"email": "info@example.com", "name": "Megasol Energie AG", "reply_to": "sales@example.com"}
		step = {"sender_email": "step@example.com", "sender_name": "Step", "reply_to": "step-reply@example.com"}
		defaults = {"default_sender_email": "default@example.com", "default_sender_name": "Default"}
		self.assertEqual(self._sent_from(own, step, defaults), ("Megasol Energie AG <info@example.com>", "sales@example.com"))

	def test_the_step_and_then_the_workflow_fill_what_the_email_leaves_empty(self):
		empty = {"email": "", "name": "", "reply_to": ""}
		step = {"sender_email": "step@example.com", "sender_name": "Step", "reply_to": "step-reply@example.com"}
		self.assertEqual(self._sent_from(empty, step), ("Step <step@example.com>", "step-reply@example.com"))
		defaults = {"default_sender_email": "default@example.com", "default_sender_name": "Default"}
		self.assertEqual(self._sent_from(empty, None, defaults), ("Default <default@example.com>", None))
		# An email with only a name keeps its name on the step's address.
		self.assertEqual(self._sent_from({"email": "", "name": "Megasol", "reply_to": ""}, step), ("Megasol <step@example.com>", "step-reply@example.com"))

	def test_name_and_address_are_both_used(self):
		self.assertEqual(_sender_address("Megasol Energie AG", "info@example.com"), "Megasol Energie AG <info@example.com>")

	def test_name_without_address_is_shown_on_the_default_outgoing_account(self):
		account = SimpleNamespace(email_id="crm@mail.example.com")
		with patch("frappe.email.doctype.email_account.email_account.EmailAccount.find_outgoing", return_value=account):
			self.assertEqual(_sender_address("Megasol Energie AG", ""), "Megasol Energie AG <crm@mail.example.com>")

	def test_no_name_keeps_the_plain_address_and_nothing_is_invented(self):
		self.assertEqual(_sender_address("", "info@example.com"), "info@example.com")
		with patch("frappe.email.doctype.email_account.email_account.EmailAccount.find_outgoing", return_value=None):
			self.assertEqual(_sender_address("Megasol Energie AG", ""), "")


class TestSmsDeliverySafety(IntegrationTestCase):
	def test_sms_ambiguous_outcomes_are_quarantined(self):
		settings = SimpleNamespace(
			sms_gateway_url="https://sms.example.test/send",
			message_parameter="message",
			receiver_parameter="to",
			use_post=1,
			get=Mock(return_value=[]),
		)
		with (
			patch("frappe.get_doc", return_value=settings),
			patch("frappe.core.doctype.sms_settings.sms_settings.get_headers", return_value={}),
			patch("requests.request") as request,
			patch("frappe.core.doctype.sms_settings.sms_settings.create_sms_log") as log,
		):
			request.return_value.status_code = 502
			with self.assertRaises(AutomationUnknownCommitError):
				_send_sms_via_frappe_gateway("+41791234567", "Hello")
			log.assert_not_called()

			request.return_value.status_code = 202
			log.side_effect = RuntimeError("log failure")
			with self.assertRaises(AutomationUnknownCommitError):
				_send_sms_via_frappe_gateway("+41791234567", "Hello")
