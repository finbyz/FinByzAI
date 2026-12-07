// Adds "Run <automation>" to forms and to the list Actions menu, for each enabled Agent
// Automation that shows a Run button for the record type. The server decides who may run:
// it lists only automations whose agent the user may use, and checks every record.
(() => {
	const METHOD = "finbyzai.hub.agent_runtime.";
	const cache = {};

	const automations = async (doctype) => {
		if (!cache[doctype]) {
			cache[doctype] = frappe
				.xcall(METHOD + "button_automations", { doctype }, "GET")
				.catch(() => []);
		}
		return cache[doctype];
	};

	const run = async (automation, names, done) => {
		const result = await frappe.xcall(METHOD + "run_for_records", {
			automation: automation.name,
			record_names: names,
		});
		if (result.queued) {
			frappe.show_alert({
				message: __("{0} runs on {1} records in the background.", [automation.title, result.count]),
				indicator: "blue",
			});
		} else {
			frappe.show_alert({
				message: __("{0}: {1} started, {2} skipped.", [automation.title, result.enrolled, result.skipped_count]),
				indicator: result.enrolled ? "green" : "orange",
			});
		}
		if (done) done();
	};

	$(document).on("form-refresh", async (event, frm) => {
		if (!frm || frm.is_new() || !frm.doc.name) return;
		for (const automation of await automations(frm.doctype)) {
			frm.add_custom_button(
				__("Run {0}", [automation.title]),
				() => run(automation, [frm.doc.name], () => frm.reload_doc()),
				__("AI")
			);
		}
	});

	const addListActions = async () => {
		const list = window.cur_list;
		if (!list || !list.doctype || list.__finbyzai_actions) return;
		list.__finbyzai_actions = true;
		for (const automation of await automations(list.doctype)) {
			list.page.add_actions_menu_item(
				__("Run {0}", [automation.title]),
				() => run(automation, list.get_checked_items(true), () => list.refresh()),
				false
			);
		}
	};
	// the list view is built after the route changes
	frappe.router.on("change", () => setTimeout(addListActions, 600));
})();
