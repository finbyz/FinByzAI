import frappe

# one-shot agents that now run as hub AI Functions (TASK41807)
# Empty on purpose (8 Dec 2026): linking a live agent to a shipped function replaced the site's own
# prompt and switched its model (MOM transcripts would have gone to DeepSeek). convert_existing()
# converts these agents from the site's own record instead, keeping prompt and model.
CONVERTED: dict[str, str] = {}


def execute():
	from finbyzai.hub import registry

	registry.sync()  # the functions must exist before agents link to them
	link_agents()


def link_agents():
	for agent, function in CONVERTED.items():
		if frappe.db.exists("AI Agent", agent) and frappe.db.exists("AI Function", function):
			frappe.db.set_value("AI Agent", agent, "ai_function", function, update_modified=False)
