"""AgentService: the old AI Agent entry point, kept for callers in other apps.

An agent linked to a hub AI Function or a Flow agent runs there. Only an agent not moved
yet runs on the old LangChain engine (legacy_agent_service), imported on its first use, so
LangChain loads only while such agents are still called. Each legacy run is logged, so the
log shows when none is left and LangChain can go (TASK41818).
"""

from __future__ import annotations

import warnings

import frappe
from frappe.model.document import Document

LEGACY_LOG = "finbyzai.legacy_agents"


class AgentService:
	def __init__(self, agent: str | Document) -> None:
		try:
			self.agent_doc = frappe.get_doc("AI Agent", agent) if isinstance(agent, str) else agent
		except Exception as e:
			frappe.log_error(title="Failed to initialize AgentService", message=f"Agent: {agent!r}\nError: {e}")
			raise
		self._legacy = None

	def invoke(self, query=None, **kwargs):
		if self.agent_doc.get("disabled"):
			frappe.throw(
				frappe._(
					"AI Agent {0} is disabled. Enable it, or use the AI Function or Flow Agent that replaces it."
				).format(self.agent_doc.name),
				frappe.ValidationError,
			)
		if self.agent_doc.get("ai_function"):
			_deprecated(self.agent_doc.name, f"AI Function {self.agent_doc.ai_function}")
			return self._invoke_ai_function(query, **kwargs)
		if self.agent_doc.get("flow_agent"):
			_deprecated(self.agent_doc.name, f"Flow Agent {self.agent_doc.flow_agent}")
			return self._invoke_flow_agent(query, **kwargs)
		return self.legacy.invoke(query, **kwargs)

	@property
	def legacy(self):
		"""The old LangChain engine for this agent. Importing it loads LangChain."""
		if self._legacy is None:
			from finbyzai.ai.agent.legacy_agent_service import LegacyAgentService

			frappe.logger(LEGACY_LOG).info(f"AI Agent {self.agent_doc.name!r} runs on the old LangChain engine")
			self._legacy = LegacyAgentService(self.agent_doc)
		return self._legacy

	def __getattr__(self, name):
		# get_llm, get_tools, conversation_id ...: only the old engine has them
		if name.startswith("_") or name == "agent_doc":
			raise AttributeError(name)
		return getattr(self.legacy, name)

	def as_tool(self, name: str | None = None, description: str | None = None):
		"""This agent as a LangChain tool for an old-engine agent. It wraps this service, not
		the legacy one, so a linked agent still runs on the hub."""
		from finbyzai.ai.agent.agent_as_tool import AgentAsTool

		return AgentAsTool(
			agent_service=self,
			name=name or f"{self.agent_doc.name}_tool",
			description=description or f"Tool that executes the {self.agent_doc.name} agent",
		)

	def _invoke_ai_function(self, query=None, **kwargs):
		"""One-shot agents moved to hub AI Functions (TASK41807). Callers keep reading the
		result as before, such as `result.faqs[0].question`."""
		from finbyzai.hub.functions import as_attributes, run_function

		for key in ("conversation_id", "callbacks"):
			kwargs.pop(key, None)
		if query is not None:
			kwargs.setdefault("query", query)
		result = run_function(self.agent_doc.ai_function, kwargs)
		return as_attributes(result["output"])

	def _invoke_flow_agent(self, query=None, **kwargs):
		"""Agents moved to Flow (TASK41809). The inputs become one message; the caller gets
		the run's text output, as the old chain agents returned. Flow logs the usage."""
		from finbyzai.hub import flow_bridge

		for key in ("conversation_id", "callbacks"):
			kwargs.pop(key, None)
		reference_doctype = kwargs.pop("reference_doctype", None)
		reference_name = kwargs.pop("reference_name", None)
		return flow_bridge.run_agent_and_wait(
			self.agent_doc.flow_agent,
			_flow_input(query, kwargs),
			run_as=self.agent_doc.get("flow_run_as"),
			reference_doctype=reference_doctype,
			reference_name=reference_name,
		)


def _deprecated(agent, target):
	message = f"AgentService('{agent}') is deprecated; it now runs {target}. Call it directly."
	warnings.warn(message, DeprecationWarning, stacklevel=3)
	frappe.logger("finbyzai.hub").info(message)


def _flow_input(query, inputs):
	"""The old prompt templates took named inputs; a Flow agent takes one message."""
	parts = [str(query)] if query else []
	for key, value in inputs.items():
		if value not in (None, ""):
			parts.append(f"{key.replace('_', ' ').title()}:\n{value}")
	return "\n\n".join(parts)
