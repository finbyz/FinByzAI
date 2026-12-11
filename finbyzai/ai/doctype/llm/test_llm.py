# Copyright (c) 2025, Finbyz Tech Pvt Ltd and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from finbyzai.ai.doctype.llm.llm import model_credentials


class TestLLM(FrappeTestCase):
	def test_fallback_to_legacy_provider_logs_a_warning_when_flow_model_is_disabled(self):
		"""AI-L6: silently falling back to the legacy LLM Provider key when a Flow Model of the
		same name exists but is disabled (or has no key yet) must be logged, not silent."""
		if not frappe.db.exists("LLM Provider", "hubtest-legacy-provider"):
			frappe.get_doc({
				"doctype": "LLM Provider",
				"provider": "hubtest-legacy-provider",
				"api_key": "legacy-key",
			}).insert(ignore_permissions=True)
		if not frappe.db.exists("Flow Model", "hubtest-disabled-model"):
			frappe.get_doc({
				"doctype": "Flow Model",
				"title": "hubtest-disabled-model",
				"model_id": "openai/hubtest-disabled-model",
				"enabled": 0,
			}).insert(ignore_permissions=True)
		frappe.cache.delete_value("finbyzai:llm_legacy_fallback_warned:hubtest-disabled-model")
		with patch("frappe.log_error") as log_error:
			api_key, _api_base = model_credentials("hubtest-disabled-model", "hubtest-legacy-provider")
			# A second call in the same day does not log again.
			model_credentials("hubtest-disabled-model", "hubtest-legacy-provider")
		self.assertEqual(api_key, "legacy-key")
		self.assertEqual(log_error.call_count, 1)
