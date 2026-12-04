frappe.query_reports["AI Usage"] = {
	filters: [
		{ fieldname: "from_date", label: __("From Date"), fieldtype: "Date", default: frappe.datetime.add_days(frappe.datetime.get_today(), -30), reqd: 1 },
		{ fieldname: "to_date", label: __("To Date"), fieldtype: "Date", default: frappe.datetime.get_today(), reqd: 1 },
		{ fieldname: "group_by", label: __("Group By"), fieldtype: "Select", options: "Day\nEngine\nAgent\nUser\nModel", default: "Day", reqd: 1 },
		{ fieldname: "engine", label: __("Engine"), fieldtype: "Data" },
		{ fieldname: "agent", label: __("Agent"), fieldtype: "Link", options: "Flow Agent" },
		{ fieldname: "user", label: __("User"), fieldtype: "Link", options: "User" },
		{ fieldname: "model", label: __("Model"), fieldtype: "Data" },
	],
};
