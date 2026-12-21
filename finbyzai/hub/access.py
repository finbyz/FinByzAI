"""Who may open FinByz AI: the apps-screen tile, the desk workspace and Studio (/ai)."""

import frappe

from finbyzai.workflow_builder.constants import AUTOMATION_ROLES

HUB_ROLES = {"FinByzAI User", "FinByzAI Manager", "System Manager"}
# Studio holds the workflow builder too, so anyone who may open a workflow may open Studio.
STUDIO_ROLES = HUB_ROLES | set().union(*AUTOMATION_ROLES.values())


def can_open_app() -> bool:
	"""The apps-screen tile shows only to people who can use something behind it."""
	return frappe.session.user != "Guest" and bool(STUDIO_ROLES & set(frappe.get_roles()))
