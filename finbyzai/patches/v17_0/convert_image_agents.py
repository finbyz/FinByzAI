import json

import frappe

from finbyzai.hub.agent_conversion import convert_image_agents


def execute():
	"""Move one-shot agents that read the caller's image, such as the Business Card Extractor,
	to AI Functions. convert_one_shot_agents ran before functions could take an image."""
	report = convert_image_agents()
	if report:
		frappe.log_error(title="AI Agent image conversion report", message=json.dumps(report, indent=1, ensure_ascii=False))
