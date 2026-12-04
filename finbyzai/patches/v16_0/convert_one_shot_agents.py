import json

import frappe

from finbyzai.hub import registry
from finbyzai.hub.agent_conversion import convert_existing


def execute():
	"""Move the site's own one-shot agents to AI Functions. Agents with tools, knowledge or
	memory, and any whose behaviour could change, stay as they are."""
	registry.sync()  # shipped functions first, so no agent takes one of their names
	report = convert_existing()
	if not report:
		return
	text = json.dumps(report, indent=1, ensure_ascii=False)
	converted = sum(value.startswith("converted") for value in report.values())
	print(f"AI Agents moved to AI Functions: {converted} of {len(report)}. See Error Log for the list.")
	frappe.log_error(title="AI Agent conversion report", message=text)
