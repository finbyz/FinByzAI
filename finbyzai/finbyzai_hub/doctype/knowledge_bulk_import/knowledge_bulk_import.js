frappe.ui.form.on("Knowledge Bulk Import", {
	refresh(frm) {
		if (frm.is_new()) return;
		if (frm.doc.status === "Draft") frm.add_custom_button(__("Start"), () => frm.call("start").then(() => frm.reload_doc()));
		if (["Queued", "Running", "Done"].includes(frm.doc.status))
			frm.add_custom_button(__("Refresh Status"), () => frm.call("refresh_status").then(() => frm.reload_doc()));
	},
});
