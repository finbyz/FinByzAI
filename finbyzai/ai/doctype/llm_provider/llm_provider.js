// Copyright (c) 2025, sandeep and contributors
// For license information, please see license.txt

frappe.ui.form.on("LLM Provider", {
	refresh(frm) {
		frm.set_intro(
			__("Provider keys moved to Flow. Edit them in {0}. This record is read-only.", [
				`<a href="/app/flow-provider">${__("Flow Provider")}</a>`,
			]),
			"yellow"
		);
		frm.disable_form();
	},
});
