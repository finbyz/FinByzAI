"""Order/cart values exposed by workflow events and durable trigger outputs."""

import json

import frappe
from frappe.utils import flt

from .errors import AutomationPermissionError, AutomationError

TOPICS = {"commerce.order.created", "commerce.order.abandoned"}
OUTPUT_PATHS = ["event_topic", "event_payload", "event_payload.amount", "event_payload.currency",
	"event_payload.item_codes", "event_payload.total_quantity", "event_payload.sales_order", "event_payload.cart_id"]
FILTER_FIELDS = [
	{"fieldname": "amount", "label": "Order/cart amount", "fieldtype": "Currency"},
	{"fieldname": "currency", "label": "Order/cart currency", "fieldtype": "Data"},
	{"fieldname": "item_codes", "label": "Articles", "fieldtype": "Table MultiSelect", "options": "Item"},
	{"fieldname": "total_quantity", "label": "Total quantity", "fieldtype": "Float"},
]


def order_values(doc) -> dict:
	items = doc.get("items") or []
	return {
		"amount": flt(doc.get("grand_total")),
		"currency": str(doc.get("currency") or ""),
		"item_codes": sorted({str(row.get("item_code")) for row in items if row.get("item_code")}),
		"total_quantity": flt(doc.get("total_qty")) if doc.get("total_qty") is not None else sum(flt(row.get("qty")) for row in items),
	}


def event_context(topic: str | None, payload: dict | None, execution_user: str) -> dict:
	if topic not in TOPICS:
		return {}
	payload = payload or {}
	doctype, key = ("Sales Order", "sales_order") if topic == "commerce.order.created" else ("Quotation", "cart_id")
	name = payload.get(key)
	if not name:
		raise AutomationError("An order event must identify its Sales Order or cart.")
	source = frappe.get_doc(doctype, name)
	if not frappe.has_permission(doctype, "read", doc=source, user=execution_user):
		raise AutomationPermissionError("The workflow execution user cannot read the order or cart.")
	from frappe.model import get_permitted_fields
	from .registry import assert_field_access
	for field in ("grand_total", "currency", "items"):
		assert_field_access(doctype, field, permission_type="read", user=execution_user)
	child_fields = set(get_permitted_fields(f"{doctype} Item", parenttype=doctype, user=execution_user))
	if not {"item_code", "qty"}.issubset(child_fields):
		raise AutomationPermissionError("The workflow execution user cannot read the order articles.")
	# Store only the public commerce contract, never arbitrary provider fields.
	values = order_values(source)
	values.update({field["fieldname"]: payload[field["fieldname"]] for field in FILTER_FIELDS if field["fieldname"] in payload})
	values[key] = name
	context = {"event_topic": topic, "event_payload": values}
	if len(json.dumps(context, default=str).encode()) > 262144:
		raise AutomationError("Order event data exceeds 256 KB.")
	return context
