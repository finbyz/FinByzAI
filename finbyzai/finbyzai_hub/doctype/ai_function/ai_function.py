import json

import frappe
from frappe import _
from frappe.model.document import Document

# what a site may change on a function an app ships
SITE_FIELDS = {"model", "fallback_model", "image_llm", "enabled", "modified", "modified_by"}


class AIFunction(Document):
	def validate(self):
		self._validate_prepare_inputs()
		self._validate_locked()
		self._validate_models()
		if self.output_schema:
			try:
				schema = json.loads(self.output_schema)
			except ValueError:
				frappe.throw(_("Output JSON Schema must be valid JSON."))
			if not isinstance(schema, dict):
				frappe.throw(_("Output JSON Schema must be a JSON object."))

	def _validate_models(self):
		if self.image_llm:
			if self.kind != "Image":
				self.image_llm = None
			elif not frappe.db.get_value("LLM", self.image_llm, "supports_image_generation"):
				frappe.throw(_("{0} does not generate images.").format(self.image_llm))
		if self.enabled and not (self.model or self.image_llm):
			frappe.throw(_("Set a Model, or an Image Model for an Image function."), frappe.MandatoryError)

	def _validate_prepare_inputs(self):
		if self.flags.from_app_sync:
			return
		if (self.is_new() and self.is_system_generated) or (not self.is_new() and self.has_value_changed("is_system_generated")):
			frappe.throw(_("Only app sync may mark an AI Function as system generated."))
		if self.prepare_inputs and (self.is_new() or self.has_value_changed("prepare_inputs")):
			from finbyzai.hub.registry import HUB_PREPARE_INPUTS

			if self.prepare_inputs not in HUB_PREPARE_INPUTS:
				frappe.throw(_("Only app-synced AI Functions may set prepare_inputs, apart from the hub's own page handlers."))

	def _validate_locked(self):
		if not self.is_system_generated or self.flags.from_app_sync or self.is_new():
			return
		before = self.get_doc_before_save()
		if not before:
			return
		changed = [
			field.fieldname
			for field in self.meta.fields
			if field.fieldname not in SITE_FIELDS
			and field.fieldtype not in ("Section Break", "Column Break", "Table MultiSelect")
			and self.get(field.fieldname) != before.get(field.fieldname)
		]
		if changed:
			frappe.throw(
				_("{0} is shipped by an app. You can only change its model and switch it on or off.").format(self.name),
				title=_("Locked Function"),
			)

	def on_trash(self):
		if self.is_system_generated and not self.flags.from_app_sync:
			frappe.throw(_("{0} is shipped by an app. Switch it off instead.").format(self.name))

	def labels(self) -> list[str]:
		return [line.strip() for line in (self.allowed_labels or "").splitlines() if line.strip()]

	@frappe.whitelist(methods=["POST"])
	def test(self, inputs: str | None = None):
		from finbyzai.hub.api import test_function

		return test_function(self.name, inputs or "{}")
