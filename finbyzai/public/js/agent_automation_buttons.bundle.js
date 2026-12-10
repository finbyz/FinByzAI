// Adds "Run <automation>" to forms and to the list Actions menu, for each enabled Agent
// Automation that shows a Run button for the record type. The server decides who may run:
// it lists only automations whose agent the user may use, and checks every record.
(() => {
	const METHOD = "finbyzai.hub.agent_runtime.";
	const cache = {};
	// one in-flight run per automation at a time, so a duplicate click cannot fire a
	// second, overlapping run while the first is still polling for completion.
	const running = {};
	const POLL_MS = 1500;
	const MAX_POLLS = 400; // ~10 minutes

	const automations = async (doctype) => {
		if (!cache[doctype]) {
			cache[doctype] = frappe
				.xcall(METHOD + "button_automations", { doctype }, "GET")
				.catch(() => []);
		}
		return cache[doctype];
	};

	const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

	const poll_until_done = async (key) => {
		for (let attempt = 0; attempt < MAX_POLLS; attempt++) {
			await sleep(POLL_MS);
			let state;
			try {
				state = await frappe.xcall(METHOD + "bulk_status", { key }, "GET");
			} catch (e) {
				return null; // the caller may no longer own this key, or it expired; stop quietly
			}
			if (state && state.finished) return state;
		}
		return null;
	};

	const run = async (automation, names, done) => {
		if (!names || !names.length) {
			frappe.show_alert({ message: __("Select at least one record first."), indicator: "orange" });
			return;
		}
		if (running[automation.name]) {
			frappe.show_alert({ message: __("{0} is already running.", [automation.title]), indicator: "orange" });
			return;
		}
		running[automation.name] = true;
		try {
			const idempotency_key = `${automation.name}:${frappe.utils.get_random(10)}`;
			const result = await frappe.xcall(METHOD + "run_for_records", {
				automation: automation.name,
				record_names: names,
				idempotency_key,
			});
			if (result.queued) {
				frappe.show_alert({
					message: __("{0} runs on {1} records in the background.", [automation.title, result.count]),
					indicator: "blue",
				});
				const state = await poll_until_done(result.key);
				if (state) {
					frappe.show_alert({
						message: __("{0}: {1} started, {2} skipped.", [automation.title, state.enrolled, state.skipped]),
						indicator: state.enrolled ? "green" : "orange",
					});
				}
			} else {
				frappe.show_alert({
					message: __("{0}: {1} started, {2} skipped.", [automation.title, result.enrolled, result.skipped_count]),
					indicator: result.enrolled ? "green" : "orange",
				});
			}
		} finally {
			running[automation.name] = false;
			if (done) done();
		}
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
