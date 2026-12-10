"""Regression tests for M8: shortened stream budget and the concurrent-stream cap."""
import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.hub.api import v1


class TestStreamSafety(IntegrationTestCase):
	def test_stream_seconds_is_short(self):
		# Was 55s; a handful of concurrent guest SSE connections at that length could
		# exhaust the Gunicorn worker pool. Keep it short.
		self.assertLessEqual(v1.STREAM_SECONDS, 20)
		self.assertGreater(v1.STREAM_SECONDS, 0)

	def tearDown(self):
		frappe.cache.delete(frappe.cache.make_key(v1.STREAM_CONCURRENCY_KEY, shared=True))

	def test_stream_over_cap_is_refused_without_holding_a_worker(self):
		bucket = frappe.cache.make_key(v1.STREAM_CONCURRENCY_KEY, shared=True)
		frappe.cache.delete(bucket)
		frappe.cache.set(bucket, v1.MAX_CONCURRENT_STREAMS)

		events = list(v1._stream("does-not-matter"))
		joined = "".join(events)
		self.assertIn("event: busy", joined)
		self.assertIn("event: done", joined)
		self.assertNotIn("event: run", joined)
		# refusing a slot must not leave the counter incremented
		self.assertEqual(int(frappe.cache.get(bucket) or 0), v1.MAX_CONCURRENT_STREAMS)

	def test_stream_slot_is_released_after_use(self):
		bucket = frappe.cache.make_key(v1.STREAM_CONCURRENCY_KEY, shared=True)
		frappe.cache.delete(bucket)
		with v1._stream_slot() as acquired:
			self.assertTrue(acquired)
			self.assertEqual(int(frappe.cache.get(bucket) or 0), 1)
		self.assertEqual(int(frappe.cache.get(bucket) or 0), 0)
