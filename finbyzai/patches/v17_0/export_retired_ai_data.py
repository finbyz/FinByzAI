"""Keep a private copy of the retired AI doctypes' data before later patches drop them."""

import frappe

from finbyzai.hub.retired_export import export, latest_export


def execute():
	if latest_export():
		return
	try:
		name = export()
	except Exception:
		# the tables stay until this export exists: the drop patches check latest_export()
		frappe.log_error(title="Export of retired AI data failed")
		return
	if name:
		print(f"Retired AI data exported to File {name}")
