frappe.listview_settings["AI Agent"] = {
  add_fields: ["ai_function", "flow_agent", "disabled"],
  has_indicator_for_draft: 1,
  get_indicator(doc) {
    if (doc.disabled) return [__("Off"), "gray", "disabled,=,1"];
    if (doc.ai_function) return [__("Moved to AI Function"), "blue", "ai_function,is,set"];
    if (doc.flow_agent) return [__("Moved to Agent"), "blue", "flow_agent,is,set"];
    return [__("Old engine"), "orange", "ai_function,is,not set"];
  },
};
