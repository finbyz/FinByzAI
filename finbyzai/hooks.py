import os
os.environ["PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION"] = "python"

app_name = "finbyzai"
app_title = "FinByz AI"
app_publisher = "FinByz Tech Pvt Ltd"
app_description = "AI hub for Frappe and ERPNext on top of Frappe Flow: AI Studio, workflow automation, knowledge, channels, MCP tools and a usage ledger"

# ERPNext is optional (only the business-hours delay reads its Holiday List when one is chosen).
required_apps = ["frappe"]
app_email = "info@finbyz.tech"
app_license = "gpl-3.0"

on_session_creation = "finbyzai.workflow_builder.integrations.capture_customer_portal_login"

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/finbyzai/css/finbyzai.css"
# app_include_js = "/assets/finbyzai/js/finbyzai.js"
app_include_js = ["agent_automation_buttons.bundle.js"]

# include js, css files in header of web template
# web_include_css = "/assets/finbyzai/css/finbyzai.css"
# web_include_js = "/assets/finbyzai/js/finbyzai.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "finbyzai/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_js = {"doctype" : "public/js/doctype.js"}
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "finbyzai.utils.jinja_methods",
# 	"filters": "finbyzai.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "finbyzai.install.before_install"
# A tile on the apps screen that opens the FinByz AI workspace (its rail is dock/finbyzai).
add_to_apps_screen = [
	{
		"name": "finbyzai",
		"logo": "/assets/finbyzai/images/finbyzai-logo.svg",
		"title": "FinByz AI",
		"route": "/desk/finbyz-ai",
		"has_permission": "finbyzai.hub.access.can_open_app",
		"sequence_id": 20,
	}
]

after_install = "finbyzai.install.after_install"

after_migrate = ["finbyzai.install.after_migrate", "finbyzai.hub.setup.after_migrate"]

# Frappe Flow (FinByzAI hub)
# --------------------------
# the probe agent and trigger sync only with `finbyzai_hub_probe` in site config
flow_agents = [
	"finbyzai.hub.probe.agents",
	"finbyzai.flow_jobs.knowledge_tests.agents",
]
flow_tools = [
	"finbyzai.hub.probe.hub_probe_echo",
	"finbyzai.hub.probe.hub_probe_server_time",
	"finbyzai.workflow_builder.flow_tools.enroll_in_workflow",
	"finbyzai.hub.email_tool.send_email",
]
flow_triggers = ["finbyzai.hub.probe.triggers"]
finbyzai_runtime_tools = ["finbyzai.hub.probe.runtime_tool_source", "finbyzai.hub.mcp.runtime_tool_source"]
finbyzai_prompts = ["finbyzai.hub.builtin_functions.prompts"]
finbyzai_functions = ["finbyzai.hub.builtin_functions.functions"]

# Uninstallation
# ------------

# before_uninstall = "finbyzai.uninstall.before_uninstall"
# after_uninstall = "finbyzai.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "finbyzai.utils.before_app_install"
# after_app_install = "finbyzai.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "finbyzai.utils.before_app_uninstall"
# after_app_uninstall = "finbyzai.utils.after_app_uninstall"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "finbyzai.notifications.get_notification_config"

# Permissions
# -----------
# Permissions evaluated in scripted ways

# permission_query_conditions = {
# 	"Event": "frappe.desk.doctype.event.event.get_permission_query_conditions",
# }
#
# has_permission = {
# 	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

# Doctypes with a `workflow` link. Their rows follow read access to that workflow (WF-10),
# so an Operator or Viewer cannot list incidents or dead letters of a workflow they cannot open.
WORKFLOW_SCOPED_DOCTYPES = [
	"Automation AI Attempt",
	"Automation Audit Event",
	"Automation Backfill Job",
	"Automation Dead Letter",
	"Automation Enrollment Decision",
	"Automation Enrollment Ledger",
	"Automation Human Approval",
	"Automation Inbound Webhook",
	"Automation Incident",
	"Automation Metric Daily",
	"Automation Policy Evaluation",
	"Automation Schedule",
	"Automation Suppression Rule",
	"Automation Trigger Match",
	"Automation Workflow Comment",
]

permission_query_conditions = {
    "Automation Workflow": "finbyzai.workflow_builder.access.workflow_query_conditions",
    "Automation Run": "finbyzai.workflow_builder.access.run_query_conditions",
    "Automation Workflow Version": "finbyzai.workflow_builder.access.version_query_conditions",
    "Automation Workflow Draft": "finbyzai.workflow_builder.access.draft_query_conditions",
    "AI Conversation": (
        "finbyzai.ai.doctype.ai_conversation.ai_conversation."
        "get_permission_query_conditions"
    ),
}
permission_query_conditions.update(
	{doctype: "finbyzai.workflow_builder.access.scoped_query_conditions" for doctype in WORKFLOW_SCOPED_DOCTYPES}
)

has_permission = {
    "Automation Workflow": "finbyzai.workflow_builder.access.has_permission",
    "Automation Workflow Draft": "finbyzai.workflow_builder.access.has_draft_permission",
    "Automation Run": "finbyzai.workflow_builder.access.has_child_permission",
    "Automation Workflow Version": "finbyzai.workflow_builder.access.has_child_permission",
    "AI Conversation": (
        "finbyzai.ai.doctype.ai_conversation.ai_conversation.has_permission"
    ),
}
has_permission.update(
	{doctype: "finbyzai.workflow_builder.access.has_child_permission" for doctype in WORKFLOW_SCOPED_DOCTYPES}
)

# Workflow history intentionally keeps the original DocType/name after a source
# record is deleted. These audit and runtime rows must not become artificial
# blockers for normal Frappe deletion (including action.delete_record). Frappe
# will continue to reject deletion when any non-automation business document is
# linked to the source record.
ignore_links_on_delete = [
	"Automation AI Attempt",
	"Automation AI Support Session",
	"Automation Human Approval",
	"Automation Consent Record",
	"Automation Enrollment Decision",
	"Automation Enrollment Ledger",
	"Automation Outbox Event",
	"Automation Policy Evaluation",
	"Automation Run",
]

# DocType Class
# ---------------
# Override standard doctype classes

# override_doctype_class = {
# 	"ToDo": "custom_app.overrides.CustomToDo"
# }

# Forms Pro announces a completed submission once its target record is saved
# and linked. Subscribing here keeps the dependency one-way: Forms Pro does not
# know this app exists.
fp_form_submitted = ["finbyzai.workflow_builder.integrations.capture_fp_form_submission"]

doc_events = {
	"*": {
		"before_insert": "finbyzai.hub.ledger.stamp_ai_source",
		"before_save": "finbyzai.hub.ledger.stamp_ai_source",
		"after_insert": "finbyzai.workflow_builder.events.capture_after_insert",
		"on_update": [
			"finbyzai.workflow_builder.events.capture_on_update",
			"finbyzai.workflow_builder.integrations.capture_web_form_submission",
		],
	},
	"Flow Run": {
		"on_update": [
			"finbyzai.hub.usage.on_flow_run_update",
			"finbyzai.hub.channels.outbox.on_flow_run_update",
		],
	},
	"Comment": {
		"after_insert": "finbyzai.hub.channels.handoff.relay_staff_comment",
	},
	# keep the save-time "does anything listen to this doctype" check current
	"Automation Trigger Subscription": {
		"after_insert": "finbyzai.workflow_builder.listeners.on_subscription_change",
		"on_update": "finbyzai.workflow_builder.listeners.on_subscription_change",
	},
	"Automation Timer": {
		"after_insert": "finbyzai.workflow_builder.listeners.on_timer_change",
		"on_update": "finbyzai.workflow_builder.listeners.on_timer_change",
	},
	"Automation Run": {
		"after_insert": "finbyzai.workflow_builder.listeners.on_run_change",
		"on_update": "finbyzai.workflow_builder.listeners.on_run_change",
	},
	"Call Log": {
		"after_insert": "finbyzai.workflow_builder.integrations.capture_aircall_inbound_call",
		"on_update": "finbyzai.workflow_builder.integrations.capture_aircall_inbound_call",
	},
	"Email Group Member": {
		"after_insert": "finbyzai.workflow_builder.integrations.capture_email_group_membership",
		"on_update": "finbyzai.workflow_builder.integrations.capture_email_group_membership",
	},
	"Communication": {
		"after_insert": "finbyzai.workflow_builder.integrations.capture_communication_event",
		"on_update": "finbyzai.workflow_builder.integrations.capture_communication_event",
	},
	"Email Tracking Event": {
		"after_insert": "finbyzai.workflow_builder.integrations.capture_email_tracking_event",
	},
	"Email Unsubscribe": {
		"after_insert": "finbyzai.workflow_builder.integrations.capture_email_unsubscribe",
	},
	"Email Subscription Preference": {
		"after_insert": "finbyzai.workflow_builder.integrations.capture_subscription_unsubscribe",
		"on_update": "finbyzai.workflow_builder.integrations.capture_subscription_unsubscribe",
	},
	"Lead": {
		"on_update": "finbyzai.workflow_builder.integrations.capture_lead_qualified",
	},
	"Sales Order": {
		"after_insert": "finbyzai.workflow_builder.integrations.capture_sales_order_created",
	},
	"Form": {
		"on_trash": "finbyzai.workflow_builder.integrations.guard_form_deletion",
		"before_save": "finbyzai.workflow_builder.integrations.guard_form_target_change",
	},
	"Web Page": {
		"on_update": "finbyzai.ai.doctype.knowledge_base.knowledge_base.update_ai_links_on_route_change"
	},
	"Blog Post": {
		"on_update": "finbyzai.ai.doctype.knowledge_base.knowledge_base.update_ai_links_on_route_change"
	},
	"Website Item": {
		"on_update": "finbyzai.ai.doctype.knowledge_base.knowledge_base.update_ai_links_on_route_change"
	},
	"Website Item Group": {
		"on_update": "finbyzai.ai.doctype.knowledge_base.knowledge_base.update_ai_links_on_route_change"
	}
}

# Scheduled Tasks
# ---------------

scheduler_events = {
	"all": [
		"finbyzai.workflow_builder.observability.aggregate_metric_deltas",
		"finbyzai.workflow_builder.events.dispatch_pending_outbox",
		"finbyzai.workflow_builder.engine.recover_stale_external_effects",
		"finbyzai.workflow_builder.engine.recover_orphaned_active_runs",
		"finbyzai.workflow_builder.engine.release_due_timers",
		"finbyzai.workflow_builder.engine.dispatch_ready_tokens",
		"finbyzai.workflow_builder.flow_steps.expire_flow_waits",
		"finbyzai.workflow_builder.bulk.dispatch_ready_backfills",
		"finbyzai.workflow_builder.bulk.dispatch_due_schedules",
		"finbyzai.hub.channels.outbox.process_due",
	],
	"hourly": [
		"finbyzai.hub.usage.collect_missed_usage",
		"finbyzai.hub.usage.rebuild_daily",
		"finbyzai.hub.mcp.sync_all",
		"finbyzai.hub.engines.refresh_spend",
		"finbyzai.workflow_builder.listeners.prune",
		"finbyzai.ai.doctype.knowledge_base.knowledge_base.process_queued_knowledge_bases",
		"finbyzai.workflow_builder.integrations.capture_abandoned_shopping_carts",
		"finbyzai.workflow_builder.maintenance.run_scheduled_log_cleanup",
		"finbyzai.workflow_builder.approvals.expire_due_approvals",
	],
	"daily": [
		"finbyzai.hub.sitemap.sync_all",
	],
}

# Testing
# -------

# before_tests = "finbyzai.install.before_tests"

# Overriding Methods
# ------------------------------
#
# override_whitelisted_methods = {
# 	"frappe.desk.doctype.event.event.get_events": "finbyzai.event.get_events"
# }
override_whitelisted_methods = {
	"frappe.core.doctype.communication.email.mark_email_as_seen": (
		"finbyzai.workflow_builder.tracking.mark_workflow_email_as_seen"
	),
	"finbyzreach.email_marketing.update_subscription_preferences": (
		"finbyzai.workflow_builder.integrations.update_reach_subscription_preferences"
	),
}
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "finbyzai.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["finbyzai.utils.before_request"]
# after_request = ["finbyzai.utils.after_request"]

# Job Events
# ----------
# before_job = ["finbyzai.utils.before_job"]
# after_job = ["finbyzai.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"finbyzai.auth.validate"
# ]

fixtures = [
    {
        "doctype": "Custom Field",
        "filters": [
            ["module", "=", "FinByz AI"]
        ]
    },
    {
        # "Generate Email Image" - the only AI Tool in module "AI" - is bound
        # to the Email Builder Copilot agent's tools table and called directly
        # by finbyzreach's image_gen.py. It was not previously exported, so a
        # fresh install had no tool for the AI Agent record to reference.
        "doctype": "AI Tool",
        "filters": [
            ["module", "=", "AI"]
        ]
    }
]

website_route_rules = [
	{"from_route": "/workflow/<path:app_path>", "to_route": "workflow"},
	{"from_route": "/ai/<path:app_path>", "to_route": "ai"},
]

# the chat widget calls the public API from the origins of its public keys
before_request = ["finbyzai.hub.api_keys.set_cors"]
