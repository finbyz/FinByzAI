import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

CONTENT_FIELDS = ("prompt", "system_text", "user_template")


class AIPromptVersion(Document):
	def before_insert(self):
		from frappe.query_builder.functions import Max

		table = frappe.qb.DocType("AI Prompt Version")
		last = frappe.qb.from_(table).select(Max(table.version)).where(table.prompt == self.prompt).run()[0][0]
		self.version = (last or 0) + 1
		if not self.flags.allow_status:
			self.status = "Draft"

	def validate(self):
		from finbyzai.hub.functions import template_variables

		before = self.get_doc_before_save()
		if before and before.status != "Draft":
			changed = [field for field in CONTENT_FIELDS if self.get(field) != before.get(field)]
			if changed:
				frappe.throw(
					_("Version {0} was published, so its text is fixed. Make a new version instead.").format(self.name),
					title=_("Published Prompt"),
				)
		if before and self.status != before.status and not self.flags.allow_status:
			frappe.throw(_("Use Publish to change the status of a prompt version."))
		self.variables = ", ".join(template_variables(self.system_text, self.user_template))

	def on_trash(self):
		if self.status != "Draft":
			frappe.throw(_("Only draft prompt versions can be deleted."))

	@frappe.whitelist(methods=["POST"])
	def publish(self):
		"""Make this the one published version of its prompt. Publishing an older version is the rollback."""
		frappe.has_permission("AI Prompt", "write", self.prompt, throw=True)
		publish_version(self.name)


def publish_version(name: str) -> None:
	doc = frappe.get_doc("AI Prompt Version", name, for_update=True)
	current = frappe.db.get_value("AI Prompt", doc.prompt, "published_version")
	if current and current != doc.name:
		previous = frappe.get_doc("AI Prompt Version", current)
		previous.status = "Retired"
		previous.flags.allow_status = True
		previous.save(ignore_permissions=True)
	doc.status = "Published"
	doc.published_by = frappe.session.user
	doc.published_on = now_datetime()
	doc.flags.allow_status = True
	doc.save(ignore_permissions=True)
	frappe.db.set_value("AI Prompt", doc.prompt, "published_version", doc.name)
