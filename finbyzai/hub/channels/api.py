"""The webhook: one URL per gateway, `/api/method/finbyzai.hub.channels.api.webhook?gateway=NAME`."""

from __future__ import annotations

import frappe
from frappe import _

from finbyzai.hub import channels


@frappe.whitelist(allow_guest=True, methods=["GET", "POST"])  # nosemgrep: guest-whitelisted-method -- the gateway's adapter verifies every request before anything is read
def webhook(gateway: str):
	"""Verify the request with the gateway's adapter, normalise it, and process the messages
	in a background job so the provider gets its answer at once."""
	if not frappe.db.get_value("Channel Gateway", gateway, "enabled"):
		frappe.throw(_("Not found."), frappe.DoesNotExistError)
	adapter = channels.get_adapter(frappe.db.get_value("Channel Gateway", gateway, "adapter"))
	if not adapter.verify(frappe.request):
		frappe.throw(_("Not allowed."), frappe.AuthenticationError)
	messages = adapter.normalise(frappe.request)
	if messages:
		frappe.enqueue(
			"finbyzai.hub.channels.pipeline.receive_job",
			gateway=gateway,
			messages=[
				{**m.__dict__, "timestamp": str(m.timestamp) if m.timestamp else None} for m in messages
			],
			queue="short",
			enqueue_after_commit=True,
		)
	return "ok"
