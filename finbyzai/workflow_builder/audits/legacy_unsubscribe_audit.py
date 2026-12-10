"""M4 — read-only diagnostic: which already-published workflows would now fail at send
time with UNSUBSCRIBE_MISSING, after queue_email (workflow_builder/external.py) started
raising for non-Transactional action.send_email nodes/templates lacking an unsubscribe link.

This module is NOT wired into any patch or scheduler, and is NOT imported anywhere.
Run it from a bench console, e.g.:

    bench --site <site> console
    >>> from finbyzai.workflow_builder.audits.legacy_unsubscribe_audit import audit_legacy_unsubscribe_violations
    >>> audit_legacy_unsubscribe_violations()

or non-interactively:

    bench --site <site> execute finbyzai.workflow_builder.audits.legacy_unsubscribe_audit.audit_legacy_unsubscribe_violations

It only reads data (frappe.get_all / frappe.db.get_value) and returns a list of findings.
It never calls .save()/.insert()/.db_set() and never modifies graph_hash or any other field.

The violation logic here must mirror authoring.py's validate_graph EM-11 / WF-31 checks
(content_mode, subscription_topic / template custom_email_type, email_has_unsubscribe) as of
the time this audit was written, so "would fail at send time" here agrees with what a fresh
publish would now be blocked on.
"""

from __future__ import annotations

import frappe


def _resolved_email_type(config: dict) -> str:
	subscription_topic = str(config.get("subscription_topic") or "").strip()
	if subscription_topic:
		return subscription_topic
	email_template = config.get("email_template")
	if email_template and frappe.db.has_column("Email Template", "custom_email_type"):
		return frappe.db.get_value("Email Template", email_template, "custom_email_type") or ""
	return ""


def _node_violates(node: dict) -> tuple[bool, str]:
	"""Mirrors authoring.py's EM-11/WF-31 checks for one action.send_email node.
	Returns (violates, reason)."""
	from finbyzreach.consent import TRANSACTIONAL, email_has_unsubscribe

	config = node.get("config") or {}
	if not isinstance(config, dict):
		return False, ""

	content_mode = str(config.get("content_mode") or ("template" if config.get("email_template") else "inline"))
	chosen_type = _resolved_email_type(config)

	# WF quick-email rule: an inline email with a non-Transactional type has no unsubscribe
	# link at all (the system adds none for quick emails).
	if content_mode == "inline" and chosen_type and chosen_type != TRANSACTIONAL:
		return True, f"inline email, type={chosen_type!r}, no unsubscribe block possible"

	# Template-based email: the template body itself must carry {{ unsubscribe_url }}.
	if config.get("email_template"):
		template_html = frappe.db.get_value(
			"Email Template", config.get("email_template"), ["use_html", "response_html", "response"], as_dict=True
		)
		if not template_html:
			return False, ""
		source = (template_html.response_html if template_html.use_html else template_html.response) or ""
		if chosen_type and chosen_type != TRANSACTIONAL and not email_has_unsubscribe(source):
			return True, f"template {config.get('email_template')!r}, type={chosen_type!r}, no unsubscribe link in body"

	return False, ""


def _send_email_nodes(graph_json: str):
	graph = frappe.parse_json(graph_json or "{}") or {}
	nodes = graph.get("nodes")
	for node in nodes if isinstance(nodes, list) else []:
		if isinstance(node, dict) and node.get("type") == "action.send_email":
			yield node


def audit_legacy_unsubscribe_violations() -> list[dict]:
	"""Read-only. Scans every ACTIVE Automation Workflow's published active_version graph
	for action.send_email nodes that would now be blocked by UNSUBSCRIBE_MISSING at send
	time. Returns a list of {workflow, version, node_id, reason} dicts. Modifies nothing."""
	findings = []

	if "finbyzreach" not in frappe.get_installed_apps():
		return findings

	workflows = frappe.get_all(
		"Automation Workflow",
		filters={"status": "ACTIVE"},
		fields=["name", "active_version"],
	)
	for workflow in workflows:
		if not workflow.active_version:
			continue
		graph_json = frappe.db.get_value("Automation Workflow Version", workflow.active_version, "graph_json")
		if not graph_json:
			continue
		for node in _send_email_nodes(graph_json):
			try:
				violates, reason = _node_violates(node)
			except Exception as exc:  # defensive: a bad node must not abort the audit
				frappe.log_error(title="Legacy unsubscribe audit: node check failed",
					message=f"workflow={workflow.name} version={workflow.active_version} node={node.get('id')}: {exc}")
				continue
			if violates:
				findings.append({
					"workflow": workflow.name,
					"version": workflow.active_version,
					"node_id": node.get("id"),
					"reason": reason,
				})

	return findings


if __name__ == "__main__":
	import json

	print(json.dumps(audit_legacy_unsubscribe_violations(), indent=2))
