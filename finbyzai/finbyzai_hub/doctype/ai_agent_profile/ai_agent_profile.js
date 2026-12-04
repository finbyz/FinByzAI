frappe.ui.form.on("AI Agent Profile", {
	refresh(frm) {
		const html = frm.fields_dict.widget_snippet;
		if (!html) return;
		if (frm.is_new() || !frm.doc.widget_enabled || !frm.doc.widget_key) {
			html.$wrapper.html(
				`<p class="text-muted">${__("Turn the widget on and choose its public key to get the snippet.")}</p>`
			);
			return;
		}
		const src = frm.doc.__onload?.widget_script || "";
		const snippet =
			`<script src="${src}"\n` +
			`  data-agent="${frm.doc.agent}"\n` +
			`  data-key="[[public key id of ${frm.doc.widget_key}]]" async></script>`;
		html.$wrapper.html(
			`<p>${__("Paste this before the closing body tag of a page on one of the key's allowed origins:")}</p>` +
				`<pre class="finbyzai-snippet"></pre>` +
				`<p class="text-muted">${__("The live preview works when this site's own address is one of the key's allowed origins.")}</p>` +
				`<button class="btn btn-default btn-sm finbyzai-preview">${__("Live Preview")}</button>`
		);
		html.$wrapper.find(".finbyzai-snippet").text(snippet);
		html.$wrapper.find(".finbyzai-preview").on("click", async () => {
			const key = await frappe.db.get_value("AI API Key", frm.doc.widget_key, "key_id");
			const old = document.getElementById("finbyzai-widget-host");
			if (old) old.remove();
			const tag = document.createElement("script");
			tag.src = src;
			tag.async = true;
			tag.dataset.agent = frm.doc.agent;
			tag.dataset.key = key.message.key_id;
			document.body.appendChild(tag);
		});
	},
});
