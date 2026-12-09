frappe.ui.form.on("Knowledge Sitemap", {
	refresh(frm) {
		if (frm.is_new()) return;
		frm.add_custom_button(__("Sync Now"), () =>
			frm.call("sync_now").then(() => frappe.show_alert(__("Sync queued")))
		);
	},
});
