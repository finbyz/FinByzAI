import frappe
from frappe import _
from frappe.query_builder.functions import Count, Sum

GROUPS = {"Day": "call_date", "Engine": "engine", "Agent": "agent", "User": "user", "Model": "model"}
SUMS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "total_tokens", "cost")


def execute(filters=None):
	filters = frappe._dict(filters or {})
	group = GROUPS.get(filters.group_by) or "call_date"
	call = frappe.qb.DocType("AI Call")
	query = (
		frappe.qb.from_(call)
		.select(call[group].as_("group_value"), Count("*").as_("calls"), *[Sum(call[f]).as_(f) for f in SUMS])
		.where(call.call_date[filters.from_date : filters.to_date])
		.groupby(call[group])
		.orderby(call[group])
	)
	for field in ("engine", "agent", "user", "model"):
		if filters.get(field):
			query = query.where(call[field] == filters.get(field))
	return _columns(filters.group_by or "Day"), query.run(as_dict=True)


def _columns(group_by):
	columns = [
		{"fieldname": "group_value", "label": _(group_by), "fieldtype": "Date" if group_by == "Day" else "Data", "width": 200},
		{"fieldname": "calls", "label": _("Calls"), "fieldtype": "Int", "width": 90},
	]
	for field in SUMS[:-1]:
		columns.append({"fieldname": field, "label": _(field.replace("_", " ").title()), "fieldtype": "Int", "width": 130})
	columns.append({"fieldname": "cost", "label": _("Cost (USD)"), "fieldtype": "Float", "precision": 4, "width": 120})
	return columns
