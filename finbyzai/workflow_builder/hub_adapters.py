"""The one place where workflow steps reach the hub contracts (parent TASK41804).

The real modules (`finbyzai.hub.flow_bridge`, `.ledger`, `.functions`) come from
subtasks 1 to 3. Until they are merged, the functions below behave as safe stand-ins
with the same names and arguments, so workflow steps can be built and tested now.
When a real module exists it is used automatically; nothing here needs to change.

Only `finbyzai.hub.flow_bridge` may import `frappe.flow`. This file never does.
"""

import importlib
from contextlib import contextmanager

import frappe
from frappe import _


class HubNotReady(frappe.ValidationError):
	"""A hub module this step needs has not been merged yet."""


def _load(name: str):
	module_name = f"finbyzai.hub.{name}"
	try:
		return importlib.import_module(module_name)
	except ModuleNotFoundError as exc:
		if exc.name in {module_name, "finbyzai.hub"}:
			return None
		raise


def _require(name: str):
	module = _load(name)
	if module is None:
		raise HubNotReady(_("The AI hub module {0} is not installed yet.").format(name))
	return module


def start_agent_run(agent, input, *, run_as=None, reference_doctype=None, reference_name=None, on_complete=None):
	return _require("flow_bridge").start_agent_run(
		agent,
		input,
		run_as=run_as,
		reference_doctype=reference_doctype,
		reference_name=reference_name,
		on_complete=on_complete,
	)


def get_run(name):
	return _require("flow_bridge").get_run(name)


def run_function(name, inputs, *, reference_doctype=None, reference_name=None) -> dict:
	"""Returns {"output", "confidence", "ai_call"}."""
	return _require("functions").run_function(
		name, inputs, reference_doctype=reference_doctype, reference_name=reference_name
	)


def check_budget(**kwargs) -> None:
	"""Raises the hub's BudgetExceeded when a limit is hit. A no-op until the ledger exists."""
	module = _load("ledger")
	if module is not None:
		module.check_budget(**kwargs)


def is_budget_exceeded(exc: BaseException) -> bool:
	return type(exc).__name__ == "BudgetExceeded"


@contextmanager
def ai_context(**kwargs):
	"""Stamps records created inside it as AI-touched. A no-op until the ledger exists."""
	module = _load("ledger")
	if module is None:
		yield
		return
	with module.ai_context(**kwargs):
		yield
