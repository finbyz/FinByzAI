import re

import frappe
from frappe import _
from frappe.model.document import Document

ORIGIN = re.compile(r"^https?://[a-z0-9.-]+(:\d+)?$", re.IGNORECASE)


class AIAPIKey(Document):
	def before_insert(self):
		from finbyzai.hub import api_keys

		key_id, secret, secret_hash = api_keys.new_credentials(self.key_type)
		self.key_id, self.secret_hash = key_id, secret_hash
		self.flags.full_key = f"{key_id}.{secret}" if secret else key_id

	def after_insert(self):
		self.show_key_once()

	def validate(self):
		if not self.is_new() and (self.has_value_changed("key_id") or self.has_value_changed("secret_hash")):
			frappe.throw(_("The key cannot be changed. Make a new key, or use Rotate Secret."))
		self.check_origins()
		self.check_public()
		self.check_who_sets_owner()
		self.check_owner_rights()

	def on_update(self):
		from finbyzai.hub import api_keys

		api_keys.clear_cors_cache()

	def on_trash(self):
		from finbyzai.hub import api_keys

		api_keys.clear_cors_cache()

	def check_origins(self):
		for origin in (self.allowed_origins or "").splitlines():
			if origin.strip() and not ORIGIN.match(origin.strip()):
				frappe.throw(_("{0} is not an origin. Write it like https://www.example.com, with no path.").format(origin))
			if origin.strip().lower().startswith("http://") and "localhost" not in origin and "127.0.0.1" not in origin:
				frappe.throw(_("{0}: allowed origins must use https.").format(origin))

	def check_public(self):
		if self.key_type != "Public":
			return
		self.scope_run_function = self.scope_read_runs = 0
		self.scope_chat = 1
		if len(self.allowed_agents) != 1 or self.allowed_functions:
			frappe.throw(_("A public key reaches exactly one agent and no AI Function."))
		if not (self.allowed_origins or "").strip():
			frappe.throw(_("A public key needs at least one allowed origin."))

	# Simple fields that narrow or widen what a key can do. Changing any of these on someone
	# else's key always needs the owner-right check, even if the key is disabled at the same time.
	PERMISSION_FIELDS = (
		"owner_user", "key_type", "allowed_origins", "scope_chat", "scope_run_function",
		"scope_read_runs", "visitor_limit_per_hour", "ip_limit_per_hour", "rate_limit_per_minute",
	)
	# Child-table fields: compared by row identity, not `has_value_changed` (unreliable for tables).
	PERMISSION_TABLE_FIELDS = ("allowed_agents", "allowed_functions")

	def check_who_sets_owner(self):
		"""Calls run as the owner, so nobody may make a key that gives them more than their own rights."""
		if self.owner_user == "Guest":
			frappe.throw(_("A key cannot be owned by Guest."))
		# Anyone who may write keys can still switch a key of another user off, and only off:
		# no other permission-relevant field may change in the same save.
		switching_off_only = (
			not self.is_new()
			and self.has_value_changed("enabled")
			and not self.enabled
			and not any(self.has_value_changed(field) for field in self.PERMISSION_FIELDS)
			and not any(self._table_changed(field) for field in self.PERMISSION_TABLE_FIELDS)
		)
		if not switching_off_only:
			self.require_right_to_act_as_owner()

	def _table_changed(self, fieldname: str) -> bool:
		before = self.get_doc_before_save()
		previous_rows = {row.name for row in (before.get(fieldname) if before else [])}
		current_rows = {row.name for row in (self.get(fieldname) or [])}
		if previous_rows != current_rows:
			return True
		before_by_name = {row.name: row for row in (before.get(fieldname) if before else [])}
		for row in self.get(fieldname) or []:
			other = before_by_name.get(row.name)
			if other is None or row.as_dict(no_default_fields=True) != other.as_dict(no_default_fields=True):
				return True
		return False

	def require_right_to_act_as_owner(self):
		user = frappe.session.user
		if self.owner_user == user:
			return
		if self.owner_user != "Administrator" and "System Manager" in frappe.get_roles(user):
			return
		frappe.throw(
			_("You cannot make or change a key that runs as {0}. Set yourself as the owner.").format(self.owner_user),
			frappe.PermissionError,
		)

	def check_owner_rights(self):
		"""A key only narrows its owner's rights: the owner must be able to read everything listed."""
		for row in self.allowed_agents:
			if not frappe.has_permission("Flow Agent", "read", row.agent, user=self.owner_user):
				frappe.throw(_("{0} cannot read the agent {1}, so the key cannot reach it.").format(self.owner_user, row.agent))
		for row in self.allowed_functions:
			if not frappe.has_permission("AI Function", "read", row.function, user=self.owner_user):
				frappe.throw(_("{0} cannot read the AI Function {1}, so the key cannot reach it.").format(self.owner_user, row.function))

	def show_key_once(self):
		full_key = self.flags.full_key
		if full_key and not frappe.flags.in_test:
			frappe.msgprint(
				_("Copy the key now. It is not shown again:<br><code>{0}</code>").format(full_key),
				title=_("API Key"),
			)

	@frappe.whitelist()
	def rotate_secret(self):
		"""A new secret for a secret key. The old one stops working at once."""
		from finbyzai.hub import api_keys

		self.check_permission("write")
		self.require_right_to_act_as_owner()
		if self.key_type != "Secret":
			frappe.throw(_("A public key has no secret."))
		_key_id, secret, secret_hash = api_keys.new_credentials("Secret")
		self.db_set("secret_hash", secret_hash)
		self.flags.full_key = f"{self.key_id}.{secret}"
		self.show_key_once()
		return self.flags.full_key if frappe.flags.in_test else None
