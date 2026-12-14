"""Create the Flow knowledge bases and the first test questions, when the site has an embedding model."""

import frappe

from finbyzai.hub.knowledge_setup import setup


def execute():
	try:
		report = setup()
	except Exception:
		# never fail a migrate: run finbyzai.hub.knowledge_setup.setup again once it is fixed
		frappe.log_error(title="Knowledge setup failed")
		return
	skipped = {step: why for step, why in report.items() if why.startswith("skipped")}
	if skipped:
		frappe.log_error(
			title="Knowledge setup is incomplete",
			message="\n".join(f"{step}: {why}" for step, why in skipped.items()),
		)
