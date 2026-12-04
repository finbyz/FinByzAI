frappe.ui.form.on("MCP Server", {
	refresh(frm) {
		if (frm.is_new()) return;
		frm.add_custom_button(__("Sync Tools"), () =>
			frappe.call({
				method: "finbyzai.hub.mcp.sync_now",
				args: { server: frm.doc.name },
				freeze: true,
				freeze_message: __("Reading the tool list..."),
			}).then((r) => {
				const c = r.message || {};
				frappe.show_alert({
					message: __("Tools: {0} added, {1} updated, {2} removed", [c.added, c.updated, c.removed]),
					indicator: "green",
				});
				frm.reload_doc();
			})
		);
		if (frm.doc.auth_type === "OAuth") {
			frm.add_custom_button(__("Sign In"), () =>
				frappe.call({ method: "finbyzai.hub.mcp_oauth.login_url", args: { server: frm.doc.name } }).then((r) => {
					if (r.message) window.open(r.message, "_blank", "noopener");
				})
			);
			frm.add_custom_button(__("Sign Out"), () =>
				frappe.call({ method: "finbyzai.hub.mcp_oauth.logout", args: { server: frm.doc.name } }).then(() =>
					frm.reload_doc()
				)
			);
		}
	},
});
