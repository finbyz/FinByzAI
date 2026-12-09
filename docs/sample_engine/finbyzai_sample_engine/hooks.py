app_name = "finbyzai_sample_engine"
app_title = "FinByzAI Sample Engine"
app_publisher = "FinByz Tech Pvt Ltd"
app_description = "A sample FinByzAI engine: one of each piece an engine can add"
app_license = "mit"
required_apps = ["finbyzai"]

# --- the engine ----------------------------------------------------------------------
# One entry: this app. The hub skips every finbyzai_* hook below when the site's
# FinByzAI does not match requires_finbyzai.
finbyzai_engines = [
	{
		"title": "Sample Engine",
		"description": "Counts and summarises Notes. A template for new engines.",
		"icon": "file-text",
		"settings_doctype": "Sample Engine Settings",
		"requires_finbyzai": ">=16.1",
	}
]

finbyzai_workflow_nodes = ["finbyzai_sample_engine.engine.workflow_nodes"]
finbyzai_functions = ["finbyzai_sample_engine.engine.functions"]
finbyzai_prompts = ["finbyzai_sample_engine.engine.prompts"]
finbyzai_studio_pages = [
	{
		"route": "sample-engine",
		"label": "Sample Engine",
		"module": "/assets/finbyzai_sample_engine/js/studio_page.js",
		"agent_tab": "Note stats",
		"roles": ["FinByzAI Manager", "FinByzAI User"],
	}
]

# --- Flow's own hooks: agents, tools and triggers -------------------------------------
flow_agents = ["finbyzai_sample_engine.engine.agents"]
flow_tools = ["finbyzai_sample_engine.engine.note_word_count"]
flow_triggers = ["finbyzai_sample_engine.engine.triggers"]

after_install = "finbyzai_sample_engine.engine.after_install"
after_migrate = ["finbyzai_sample_engine.engine.after_install"]
