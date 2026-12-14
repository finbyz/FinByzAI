import frappe


def execute():
	"""Image AI Functions used an LLM record. They now use a Flow Model: carry the old choice over
	when a Flow Model of the same name exists. The next app sync picks one for the rest."""
	if not frappe.db.has_column("AI Function", "image_llm"):
		return
	rows = frappe.db.get_all(
		"AI Function", filters={"kind": "Image", "image_llm": ["is", "set"]}, fields=["name", "image_llm", "model"]
	)
	for row in rows:
		if not row.model and frappe.db.get_value("Flow Model", row.image_llm, "enabled"):
			frappe.db.set_value("AI Function", row.name, "model", row.image_llm, update_modified=False)
