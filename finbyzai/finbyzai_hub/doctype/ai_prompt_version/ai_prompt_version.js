frappe.ui.form.on("AI Prompt Version", {
	refresh(frm) {
		if (frm.is_new() || frm.doc.status === "Published") return;
		frm.add_custom_button(frm.doc.status === "Retired" ? __("Publish Again (Rollback)") : __("Publish"), () =>
			frm.call("publish").then(() => frm.reload_doc())
		);
		if (frm.doc.status !== "Draft") frm.disable_form();
	},
});
