frappe.ui.form.on("AI Prompt", {
	refresh(frm) {
		if (frm.is_new()) return;
		frm.add_custom_button(__("New Version"), () => {
			frappe.new_doc("AI Prompt Version", { prompt: frm.doc.name });
		});
	},
});
