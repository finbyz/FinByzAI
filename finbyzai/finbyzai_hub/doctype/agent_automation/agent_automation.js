frappe.ui.form.on("Agent Automation", {
	refresh(frm) {
		if (frm.is_new() || frm.is_dirty()) return;
		const color = { Active: "green", Paused: "orange", Error: "red" }[frm.doc.status] || "gray";
		frm.page.set_indicator(__(frm.doc.status), color);
		frm.add_custom_button(__("Open Workflow Draft"), async () => {
			const { message } = await frappe.call({
				method: "finbyzai.finbyzai_hub.doctype.agent_automation.agent_automation.open_workflow_draft",
				type: "POST",
				args: { name: frm.doc.name },
				freeze: true,
			});
			if (message?.workflow) window.location.assign("/workflow/" + encodeURIComponent(message.workflow));
		});
	},
});
