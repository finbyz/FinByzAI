frappe.ui.form.on("Channel Conversation", {
	refresh(frm) {
		if (frm.doc.status === "Handed off") {
			frm.add_custom_button(__("Release to AI"), () =>
				frm.call("release_to_ai").then(() => frm.reload_doc())
			);
		}
	},
});
