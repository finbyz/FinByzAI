"""Which doctypes any workflow listens to, so a save of any other doctype costs no query.

doc_events "*" runs `events._capture` on every insert and update of every doctype. Without
this check, a save on a doctype that nothing listens to ran about 7 queries (TASK41818,
measured on Sales Invoice). A doctype listens when it has:

- an active Automation Trigger Subscription (primary_doctype),
- an active wait timer on it (record_doctype or source_doctype), or
- an active Automation Run on one of its records (record_doctype).

Each worker keeps the set in memory with the Redis generation it was built at. When a
doctype starts to listen, the generation goes up, right away and again after commit, so
every worker rebuilds before its next check. A doctype that stops listening stays in the
set until the hourly `prune`; an extra doctype only costs the old queries.
"""

from __future__ import annotations

import frappe

GENERATION_KEY = "finbyzai_workflow_listener_generation"
ACTIVE_RUN_STATUSES = ("QUEUED", "RUNNING", "WAITING")
WAIT_TIMER_TYPES = ("TIMEOUT", "EVENT_WAIT")

# {site: (generation, doctypes)}, per worker process
_built: dict[str, tuple[int, frozenset[str]]] = {}


def is_listening(doctype: str) -> bool:
	return doctype in listening_doctypes()


def listening_doctypes() -> frozenset[str]:
	generation = _generation()
	built = _built.get(frappe.local.site)
	if built and built[0] == generation:
		return built[1]
	# read the generation before the database: a listener committed after this read
	# bumps it again, so the next check rebuilds
	doctypes = frozenset(_query())
	_built[frappe.local.site] = (generation, doctypes)
	return doctypes


def _query() -> set[str]:
	doctypes: set[str] = set()
	if frappe.db.table_exists("Automation Trigger Subscription"):
		doctypes.update(
			frappe.get_all("Automation Trigger Subscription", filters={"active": 1}, pluck="primary_doctype", distinct=True)
		)
	if frappe.db.table_exists("Automation Timer"):
		for field in ("record_doctype", "source_doctype"):
			doctypes.update(
				frappe.get_all(
					"Automation Timer",
					filters={"status": "ACTIVE", "timer_type": ("in", WAIT_TIMER_TYPES), field: ("is", "set")},
					pluck=field,
					distinct=True,
				)
			)
	if frappe.db.table_exists("Automation Run"):
		doctypes.update(
			frappe.get_all(
				"Automation Run",
				filters={"status": ("in", ACTIVE_RUN_STATUSES)},
				pluck="record_doctype",
				distinct=True,
			)
		)
	doctypes.discard(None)
	doctypes.discard("")
	return doctypes


def started_listening(*doctypes: str | None) -> None:
	"""Call when a doctype may have gained a listener. Cheap when it already listens."""
	wanted = {doctype for doctype in doctypes if doctype}
	if not wanted or wanted <= listening_doctypes():
		return
	bump()


def bump() -> None:
	"""Make every worker rebuild: now, and after this transaction commits."""
	_incr()
	frappe.db.after_commit.add(_incr)


def prune() -> None:
	"""Hourly: drop doctypes that no longer listen."""
	_incr()


# --- doc_events of the listener doctypes -----------------------------------------------


def on_subscription_change(doc, method=None) -> None:
	if doc.active:
		started_listening(doc.primary_doctype)


def on_timer_change(doc, method=None) -> None:
	if doc.status == "ACTIVE" and doc.timer_type in WAIT_TIMER_TYPES:
		started_listening(doc.record_doctype, doc.source_doctype)


def on_run_change(doc, method=None) -> None:
	if doc.status in ACTIVE_RUN_STATUSES:
		started_listening(doc.record_doctype)


# --- redis --------------------------------------------------------------------------


def _generation() -> int:
	# raw get on a site key (make_key): get_value would keep a stale copy for the request
	return int(frappe.cache.get(frappe.cache.make_key(GENERATION_KEY)) or 0)  # nosemgrep: frappe-cache-breaks-multitenancy


def _incr() -> None:
	frappe.cache.incr(frappe.cache.make_key(GENERATION_KEY))
