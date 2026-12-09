"""after_migrate for the hub: roles, the unique key on Flow usage rows, audit fields."""

import frappe

ROLES = ("FinByzAI Manager", "FinByzAI User")


def after_migrate() -> None:
	for role in ROLES:
		if not frappe.db.exists("Role", role):
			frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(ignore_permissions=True)
	from finbyzai.hub import engines, ledger, registry, usage

	usage.ensure_unique_seq()
	ledger.sync_audit_fields()
	engines.sync()  # first: functions and prompts of an engine that needs a newer hub are skipped
	registry.sync()
	# after fixtures: another app's fixtures may ship these agents without the link
	try:
		from finbyzai.patches.v16_0.link_agents_to_ai_functions import link_agents

		link_agents()
		from finbyzai.hub.agent_conversion import relink_converted

		relink_converted()
	except Exception:
		frappe.log_error(title="FinByzAI hub after_migrate: agent links")
