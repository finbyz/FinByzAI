import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.workflow_builder import commerce, engine, events, integrations, authoring
from finbyzai.workflow_builder.registry import business_event_catalog, node_catalog
from finbyzai.workflow_builder.schema import event_filter_matches, resolve_value


class TestCommerceEventData(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")

	def source(self, doctype="Sales Order"):
		return frappe.get_doc({"doctype": doctype, "name": "WF-ORDER-DATA", "customer": "CUSTOMER-1", "grand_total": 1234.50,
			"currency": "CHF", "items": [{"item_code": "SOLAR-A", "qty": 2}, {"item_code": "SOLAR-B", "qty": 1}]})

	def test_created_order_payload_and_event_filters_include_amount_and_articles(self):
		with patch.object(integrations, "_signal") as emit:
			integrations.capture_sales_order_created(self.source())
		payload = emit.call_args.args[3]
		self.assertEqual(payload["amount"], 1234.50)
		self.assertEqual(payload["item_codes"], ["SOLAR-A", "SOLAR-B"])
		condition = {"kind": "all", "children": [
			{"kind": "predicate", "field": "amount", "operator": "gte", "value": 1000},
			{"kind": "predicate", "field": "item_codes", "operator": "contains_any", "value": ["SOLAR-B"]},
		]}
		self.assertTrue(event_filter_matches(condition, payload))
		for topic in commerce.TOPICS:
			fields = next(row for row in business_event_catalog("Customer", "trigger") if row["topic"] == topic)["filter_fields"]
			self.assertTrue({"amount", "currency", "item_codes", "total_quantity"} <= {field["fieldname"] for field in fields})

	def test_abandoned_cart_payload_loads_article_rows_and_amount(self):
		row = frappe._dict(name="CART-1", quotation_to="Customer", party_name="CUSTOMER-1", grand_total=500,
			currency="CHF", total_qty=3)
		def get_all(doctype, **kwargs):
			if doctype == "Quotation":
				return [row]
			if doctype == "Quotation Item":
				return [frappe._dict(parent="CART-1", item_code="SOLAR-A", qty=3)]
			return []
		with patch.object(integrations, "_runtime_ready", return_value=True), \
			patch.object(integrations, "_active_abandoned_cart_thresholds", return_value=[24]), \
			patch.object(frappe, "get_all", side_effect=get_all), \
			patch.object(frappe.db, "exists", return_value=False), patch.object(integrations, "_signal") as emit:
			self.assertEqual(integrations.capture_abandoned_shopping_carts(), 1)
		self.assertEqual(emit.call_args.args[3]["item_codes"], ["SOLAR-A"])
		self.assertEqual(emit.call_args.args[3]["amount"], 500)

	def test_source_order_permission_is_checked_before_values_are_retained(self):
		with patch.object(frappe, "get_doc", return_value=self.source()), patch.object(frappe, "has_permission", return_value=False):
			with self.assertRaises(frappe.PermissionError):
				commerce.event_context("commerce.order.created", {"sales_order": "SO-1"}, "restricted@example.com")

	def test_event_values_survive_enrolment_and_are_available_to_later_steps(self):
		customer = frappe.db.get_value("Customer", {}, "name")
		self.assertTrue(customer, "A local test Customer is required")
		created = authoring.create_workflow_record("Order data outputs", "Customer", trigger_type="trigger.event")
		trigger = created["graph"]["nodes"][0]
		trigger["config"] = {"events": [{"id": "order", "event_topic": "commerce.order.created", "event_filter": None}], "condition": None}
		authoring.save_workflow_draft(created["workflow"], 0, created["graph"])
		authoring.publish_workflow(created["workflow"], 1)
		source = self.source()
		real_get_doc = frappe.get_doc
		def get_doc(*args, **kwargs):
			if args[:2] == ("Sales Order", source.name):
				return source
			return real_get_doc(*args, **kwargs)
		payload = {"sales_order": source.name, **commerce.order_values(source), "secret_extra": "must not be retained"}
		with patch.object(frappe, "get_doc", side_effect=get_doc), patch.object(engine, "workflow_runtime_allowed", return_value=True):
			run_name = engine.enroll(created["workflow"], "Customer", customer, source="EVENT:commerce.order.created",
				occurrence_key=frappe.generate_hash(length=12), event_topic="commerce.order.created", event_payload=payload)
			token_name = frappe.db.get_value("Automation Run Token", {"run": run_name, "node_id": trigger["id"]}, "name")
			engine.execute_token(token_name)
		output = json.loads(frappe.db.get_value("Automation Run Token", token_name, "output_json"))
		self.assertNotIn("secret_extra", output["event_payload"])
		self.assertEqual(resolve_value({"kind": "node_output", "node_id": trigger["id"], "path": "event_payload.amount"},
			record={}, outputs={trigger["id"]: output}), 1234.50)
		self.assertIn("event_payload.item_codes", next(row for row in node_catalog(primary_doctype="Customer") if row["type"] == "trigger.event")["output_paths"])
