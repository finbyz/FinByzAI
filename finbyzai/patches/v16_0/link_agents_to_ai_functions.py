import frappe

# one-shot agents that now run as hub AI Functions (TASK41807)
CONVERTED = {
	"Job Skills Extractor": "job_skills_extractor",
	"FAQs Agent": "faq_generator",
	"Meeting MOM Generation Agent": "meeting_mom",
}


def execute():
	from finbyzai.hub import registry

	registry.sync()  # the functions must exist before agents link to them
	link_agents()


def link_agents():
	for agent, function in CONVERTED.items():
		if frappe.db.exists("AI Agent", agent) and frappe.db.exists("AI Function", function):
			frappe.db.set_value("AI Agent", agent, "ai_function", function, update_modified=False)
