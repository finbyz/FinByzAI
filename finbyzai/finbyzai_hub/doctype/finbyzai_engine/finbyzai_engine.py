from frappe.model.document import Document


class FinByzAIEngine(Document):
	"""One installed engine app. Rows are written by `finbyzai.hub.engines.sync` after
	migrate; a manager may only switch an engine on or off."""

	def validate(self):
		if self.flags.from_sync or self.is_new():
			return
		before = self.get_doc_before_save()
		if not before:
			return
		# everything but Enabled comes from the engine app
		for df in self.meta.fields:
			if df.fieldname != "enabled" and not df.is_virtual:
				self.set(df.fieldname, before.get(df.fieldname))

	def on_update(self):
		from finbyzai.hub.engines import clear_cache

		clear_cache()
