"""One-shot jobs that run as Flow Agents: inputs in, checked fields out.

An app describes each job once as a `FlowTask` and lists `TASK.agent()` in its `flow_agents` hook.
Callers use `TASK.run({...})` and read the result as before, such as `result.summary`. The run is a
normal Flow Run, so its cost reaches the AI Call ledger through `hub.usage`.

A run waits for the flow server, so call `run` from a background job, never in a web request.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import frappe
from frappe import _

from finbyzai.hub import flow_bridge
from finbyzai.hub.functions import FunctionError, as_attributes, parse_json, render

RUN_AS_KEY = "finbyzai_flow_run_as"


@dataclass(frozen=True)
class FlowTask:
	app: str
	name: str
	description: str
	model: str
	instructions: str  # fixed text only: what changes per run belongs in `template`
	template: str  # Jinja message, filled from the inputs of each run
	schema: dict | None = None  # JSON schema of the answer; None returns plain text
	tools: tuple = ()
	web: bool = False  # the agent may search the web and open public pages
	max_iterations: int = 10
	timeout: int = flow_bridge.RUN_WAIT_SECONDS

	@property
	def agent_name(self) -> str:
		return f"{self.app}/{self.name}"

	def agent(self):
		"""The declaration for the app's `flow_agents` hook."""
		instructions = self.instructions.strip()
		if self.schema:
			instructions += (
				"\n\nReply with one JSON object only, no other text. It must match this JSON schema:\n"
				+ json.dumps(self.schema)
			)
		agent = flow_bridge.Agent(
			name=self.name,
			model=self.model,
			description=self.description,
			instructions=instructions,
			tools=[*self.tools, *(flow_bridge.web_tools() if self.web else [])],
			max_iterations=self.max_iterations,
			auto_approve=True,
		)
		# Flow takes the app from the module that builds the Agent, which is always this one
		agent.app, agent.name = self.app, self.agent_name
		return agent

	def run(
		self,
		inputs: dict[str, Any],
		*,
		reference_doctype: str | None = None,
		reference_name: str | None = None,
		model: str | None = None,
	) -> Any:
		"""The checked answer, with attribute access. Raises FunctionError when it stays invalid.
		`model` is the Flow Model for this run; without it the agent's own model is used.
		The answer of a web task also has `flow_session`, for `flow_bridge.tool_text`."""
		message = render(self.template, inputs).strip()
		ask = {
			"run_as": run_as_user(),
			"reference_doctype": reference_doctype,
			"reference_name": reference_name,
			"timeout": self.timeout,
		}
		title = f"{self.name}: {reference_name}" if reference_name else self.name
		session = flow_bridge.new_job_session(self.agent_name, title[:140], run_as=ask["run_as"], model=model)
		run = flow_bridge.run_and_wait(self.agent_name, message, session=session, **ask)
		if not self.schema:
			return run.output or ""
		value, problem = parse_json(run.output or "", self.schema)
		if problem:
			# one repair in the same session, where the model still sees the inputs
			repair = f"That reply was not valid: {problem}. Reply again with the corrected JSON object only."
			run = flow_bridge.run_and_wait(self.agent_name, repair, session=run.session, **ask)
			value, problem = parse_json(run.output or "", self.schema)
		if problem:
			frappe.throw(_("{0} gave no valid JSON: {1}").format(self.agent_name, problem), FunctionError)
		if self.web and isinstance(value, dict):
			value["flow_session"] = run.session
		return as_attributes(value)


def run_as_user() -> str:
	"""The service user that owns these runs: a normal user with the Flow User role only."""
	user = frappe.conf.get(RUN_AS_KEY)
	if not user or user == "Administrator" or not frappe.db.get_value("User", user, "enabled"):
		frappe.throw(_("Set {0} in site config to an enabled user with the Flow User role.").format(RUN_AS_KEY))
	return user
