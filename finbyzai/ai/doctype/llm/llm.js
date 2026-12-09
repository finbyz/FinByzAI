// Copyright (c) 2025, sandeep and contributors
// For license information, please see license.txt

frappe.ui.form.on("LLM", {
	refresh(frm) {
		frm.set_intro(
			__("Model settings moved to Flow. Edit models in {0}. This record is read-only.", [
				`<a href="/app/flow-model">${__("Flow Model")}</a>`,
			]),
			"yellow"
		);
		frm.disable_form();
	},
});
