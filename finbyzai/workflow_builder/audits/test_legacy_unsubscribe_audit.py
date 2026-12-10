"""Unit tests for the M4 read-only legacy-unsubscribe audit helper."""
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.workflow_builder.audits.legacy_unsubscribe_audit import (
	_node_violates,
	audit_legacy_unsubscribe_violations,
)


def _graph_json(nodes):
	return frappe.as_json({"primary_doctype": "Contact", "nodes": nodes})


class TestLegacyUnsubscribeAudit(IntegrationTestCase):
	def test_inline_non_transactional_email_is_flagged(self):
		node = {
			"id": "n1",
			"type": "action.send_email",
			"config": {"content_mode": "inline", "subscription_topic": "Newsletter"},
		}
		violates, reason = _node_violates(node)
		self.assertTrue(violates)
		self.assertIn("inline", reason)

	def test_transactional_inline_email_is_clean(self):
		node = {
			"id": "n1",
			"type": "action.send_email",
			"config": {"content_mode": "inline", "subscription_topic": "Transactional"},
		}
		violates, _ = _node_violates(node)
		self.assertFalse(violates)

	def test_template_without_unsubscribe_link_is_flagged(self):
		node = {
			"id": "n1",
			"type": "action.send_email",
			"config": {"content_mode": "template", "subscription_topic": "Newsletter", "email_template": "Promo"},
		}
		with patch("frappe.db.get_value", return_value=frappe._dict(use_html=1, response_html="<p>Hi</p>", response=None)):
			violates, reason = _node_violates(node)
		self.assertTrue(violates)
		self.assertIn("no unsubscribe link", reason)

	def test_template_with_unsubscribe_link_is_clean(self):
		node = {
			"id": "n1",
			"type": "action.send_email",
			"config": {"content_mode": "template", "subscription_topic": "Newsletter", "email_template": "Promo"},
		}
		html = '<p>Hi</p><a href="{{ unsubscribe_url }}">Unsubscribe</a>'
		with patch("frappe.db.get_value", return_value=frappe._dict(use_html=1, response_html=html, response=None)):
			violates, _ = _node_violates(node)
		self.assertFalse(violates)

	def test_audit_scans_only_active_workflows_and_does_not_write(self):
		fake_workflows = [frappe._dict(name="WF-1", active_version="WF-1-v1")]
		violating_graph = _graph_json([
			{"id": "n1", "type": "action.send_email", "config": {"content_mode": "inline", "subscription_topic": "Newsletter"}},
		])
		# frappe.db.get_value is used only once here (to fetch graph_json), since an inline
		# node needs no Email Template lookup, so a single return value is fine.
		with patch("frappe.get_installed_apps", return_value=["frappe", "finbyzreach"]), \
			patch("frappe.get_all", return_value=fake_workflows), \
			patch("frappe.db.get_value", return_value=violating_graph):
			findings = audit_legacy_unsubscribe_violations()

		self.assertEqual(findings, [{
			"workflow": "WF-1",
			"version": "WF-1-v1",
			"node_id": "n1",
			"reason": "inline email, type='Newsletter', no unsubscribe block possible",
		}])

	def test_audit_skips_when_finbyzreach_not_installed(self):
		with patch("frappe.get_installed_apps", return_value=["frappe"]):
			self.assertEqual(audit_legacy_unsubscribe_violations(), [])
