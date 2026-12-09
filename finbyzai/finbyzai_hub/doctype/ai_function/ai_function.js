frappe.ui.form.on("AI Function", {
	refresh(frm) {
		if (frm.is_new()) return;
		if (frm.doc.is_system_generated) {
			frm.set_intro(__("Shipped by {0}. You can change the model and switch it on or off.", [frm.doc.engine]), "blue");
		}
		frm.add_custom_button(__("Test"), () => {
			const d = new frappe.ui.Dialog({
				title: __("Test {0}", [frm.doc.name]),
				fields: [
					{ fieldname: "inputs", fieldtype: "Code", options: "JSON", label: __("Inputs (JSON)"), default: "{}" },
					{ fieldname: "result", fieldtype: "HTML" },
				],
				primary_action_label: __("Run"),
				primary_action({ inputs }) {
					d.fields_dict.result.$wrapper.html(`<p class="text-muted">${__("Running...")}</p>`);
					frm.call("test", { inputs }).then(({ message: r }) => {
						const output = typeof r.output === "string" ? r.output : JSON.stringify(r.output, null, 2);
						d.fields_dict.result.$wrapper.html(`
							<pre style="white-space: pre-wrap">${frappe.utils.escape_html(output || "")}</pre>
							<p>${__("Confidence")}: ${r.confidence ?? "-"} · ${__("Tokens")}: ${r.tokens ?? "-"} · ${__("Cost")}: ${r.cost ?? __("unknown")} · <a href="/app/ai-call/${r.ai_call}">${__("AI Call")}</a></p>`);
					});
				},
			});
			d.show();
		});
	},
});
