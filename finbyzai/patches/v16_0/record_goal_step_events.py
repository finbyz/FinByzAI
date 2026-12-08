import json

import frappe

from finbyzai.workflow_builder.engine import _append_event


def execute():
	"""WF-51: runs that ended on a "goal reached" step get the goal event they were missing."""
	rows = frappe.db.sql(
		"""select n.run, n.node_id, n.payload_json, c.occurred_at
		from `tabAutomation Run Event` n
		join `tabAutomation Run Event` c on c.run = n.run and c.event_type = 'RUN_COMPLETED' and c.node_id = n.node_id
		where n.event_type = 'NODE_COMPLETED' and n.payload_json like '%%"goal"%%'
		and not exists (select 1 from `tabAutomation Run Event` g where g.run = n.run and g.event_type = 'RUN_GOAL_MET')""",
		as_dict=True,
	)
	for row in rows:
		try:
			payload = json.loads(row.payload_json or "{}")
		except ValueError:
			continue
		if not isinstance(payload, dict) or not payload.get("terminate_path") or "goal" not in payload:
			continue
		_append_event(
			row.run, "RUN_GOAL_MET", node_id=row.node_id, payload={"reason_code": "GOAL_STEP", "goal": payload.get("goal")},
			# The goal was met when the run completed, not when this patch ran.
			occurred_at=row.occurred_at,
		)
