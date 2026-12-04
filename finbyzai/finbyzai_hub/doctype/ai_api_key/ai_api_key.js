frappe.ui.form.on("AI API Key", {
	refresh(frm) {
		if (!frm.is_new() && frm.doc.key_type === "Secret") {
			frm.add_custom_button(__("Rotate Secret"), () =>
				frappe.confirm(__("The old secret stops working at once. Continue?"), () =>
					frm.call("rotate_secret")
				)
			);
		}
	},
});
