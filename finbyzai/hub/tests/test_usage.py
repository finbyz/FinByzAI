"""Regression tests for M5: collect_missed_usage ordering/pagination and per-session rollback."""
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.hub import usage


def _make_agent():
	suffix = frappe.generate_hash(length=8)
	model = frappe.get_doc(
		{"doctype": "Flow Model", "title": f"Usage Test Model {suffix}", "model_id": "openai/gpt-4o-mini", "enabled": 1}
	).insert(ignore_permissions=True)
	return (
		frappe.get_doc(
			{
				"doctype": "Flow Agent",
				"title": f"Usage Test Agent {suffix}",
				"model": model.name,
				"instructions": "x",
				"enabled": 1,
			}
		)
		.insert(ignore_permissions=True)
		.name
	)


def _new_session(agent):
	return frappe.get_doc({"doctype": "Flow Session", "agent": agent, "title": "test"}).insert(ignore_permissions=True).name


def _new_run(session, status="Completed"):
	return (
		frappe.get_doc({"doctype": "Flow Run", "source": "Manual", "session": session, "status": status})
		.insert(ignore_permissions=True)
		.name
	)


class TestCollectMissedUsage(IntegrationTestCase):
	def setUp(self):
		frappe.cache.delete_value(usage.MISSED_USAGE_CURSOR_KEY)
		self.agent = _make_agent()
		self._sessions = []

	def tearDown(self):
		frappe.cache.delete_value(usage.MISSED_USAGE_CURSOR_KEY)
		if self._sessions:
			frappe.db.delete("Flow Run", {"session": ["in", self._sessions]})
			frappe.db.delete("Flow Session", {"name": ["in", self._sessions]})
		frappe.db.delete("Flow Agent", {"name": self.agent})
		frappe.db.commit()

	def _make_sessions(self, count):
		sessions = []
		for _ in range(count):
			session = _new_session(self.agent)
			_new_run(session)
			sessions.append(session)
		self._sessions.extend(sessions)
		return sessions

	def test_backlog_larger_than_limit_eventually_covers_every_session(self):
		sessions = self._make_sessions(60)
		seen_order = []

		def fake_collect_session_usage(session, flow_run=None, *, client=None):
			seen_order.append(session)
			return 1

		with patch.object(usage, "collect_session_usage", side_effect=fake_collect_session_usage):
			# Backlog of 60 with a page size of 50: one call alone should not reach everyone...
			usage.collect_missed_usage(days=2, limit=50)
			self.assertEqual(len(seen_order), 50)
			remaining = set(sessions) - set(seen_order)
			self.assertEqual(len(remaining), 10)
			# ...but a second call, using the cached cursor, must make forward progress and
			# reach the rest instead of retrying the same oldest 50 sessions again.
			usage.collect_missed_usage(days=2, limit=50)

		self.assertEqual(set(seen_order), set(sessions))
		# no session was processed twice across the two calls
		self.assertEqual(len(seen_order), len(set(seen_order)))

	def test_mid_batch_exception_does_not_block_other_sessions(self):
		sessions = self._make_sessions(3)
		bad_session = sessions[1]

		def fake_collect_session_usage(session, flow_run=None, *, client=None):
			if session == bad_session:
				raise RuntimeError("boom")
			return 1

		with patch.object(usage, "collect_session_usage", side_effect=fake_collect_session_usage), \
			 patch.object(frappe, "log_error") as mock_log_error:
			written = usage.collect_missed_usage(days=2, limit=50)

		self.assertEqual(written, 2)
		self.assertTrue(mock_log_error.called)
