import smtplib
from unittest.mock import MagicMock, patch

from frappe.tests import IntegrationTestCase

from finbyzai.workflow_builder import engine


def _server(rcpt_codes):
	"""A fake SMTP connection that answers each RCPT with the next code."""
	server = MagicMock()
	server.__enter__.return_value = server
	server.rcpt.side_effect = [(code, b"reply") for code in rcpt_codes]
	return server


class TestEmailVerification(IntegrationTestCase):
	def _status(self, rcpt_codes=None, error=None):
		with patch.object(engine, "_mail_servers", return_value=["mx.example.test"]), patch(
			"smtplib.SMTP", return_value=_server(rcpt_codes or [])
		) as smtp:
			if error:
				smtp.side_effect = error
			return engine._mailbox_status("kaho@example.test")

	def test_mailbox_is_confirmed_when_only_the_real_address_is_accepted(self):
		self.assertEqual(self._status([250, 550]), "confirmed")

	def test_unknown_mailbox_is_not_found(self):
		self.assertEqual(self._status([550]), "not_found")

	def test_catch_all_domain_is_unconfirmed(self):
		self.assertEqual(self._status([250, 250]), "unconfirmed")

	def test_temporary_error_and_blocked_port_are_unconfirmed(self):
		self.assertEqual(self._status([451]), "unconfirmed")
		self.assertEqual(self._status(error=OSError("port 25 blocked")), "unconfirmed")
		self.assertEqual(self._status(error=smtplib.SMTPConnectError(421, "busy")), "unconfirmed")

	def test_mailbox_not_found_makes_the_address_invalid(self):
		with patch.object(engine, "_email_check_reason", return_value=None), patch.object(engine, "_mailbox_status", return_value="not_found"):
			result = engine._email_verification("kaho@example.test", True)
		self.assertEqual((result["valid"], result["reason"], result["mailbox"]), (False, "MAILBOX_NOT_FOUND", "not_found"))

	def test_unconfirmed_mailbox_is_never_a_rejection(self):
		with patch.object(engine, "_email_check_reason", return_value=None), patch.object(engine, "_mailbox_status", return_value="unconfirmed"):
			result = engine._email_verification("kaho@example.test", True)
		self.assertEqual((result["valid"], result["mailbox"]), (True, "unconfirmed"))

	def test_mail_server_is_not_asked_unless_requested_or_the_domain_failed(self):
		with patch.object(engine, "_mailbox_status") as probe, patch.object(engine, "_email_check_reason", return_value=None):
			self.assertEqual(engine._email_verification("kaho@example.test")["mailbox"], "not_checked")
		with patch.object(engine, "_mailbox_status") as probe, patch.object(engine, "_email_check_reason", return_value="DOMAIN_NOT_FOUND"):
			self.assertEqual(engine._email_verification("kaho@nowhere.test", True)["mailbox"], "not_checked")
		probe.assert_not_called()
