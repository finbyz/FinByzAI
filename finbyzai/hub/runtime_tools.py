"""Flow tools whose definition is data, such as tools from an outside MCP server.

Flow imports an Imported tool by its import path. This module answers any attribute
name: `finbyzai.hub.runtime_tools.<name>` asks each source under the
`finbyzai_runtime_tools` hook for a spec of `<name>` and builds the Tool from it.

A source is `source(name: str) -> dict | None`. The dict has `description`,
`parameters` (JSON schema), `handler` (dotted path, called as `handler(args, ctx)`)
and optional `requires_confirmation` (default True) and `bound` (extra keyword
arguments for the handler).
Register the Flow Tool row once with `flow_bridge.register_runtime_tool`.
"""

from __future__ import annotations

from typing import Any

import frappe

SOURCES_HOOK = "finbyzai_runtime_tools"


def __getattr__(name: str) -> Any:
	if name.startswith("__"):
		raise AttributeError(name)
	spec = find_spec(name)
	if not spec:
		raise AttributeError(f"No runtime tool named {name}")
	from finbyzai.hub import flow_bridge

	return flow_bridge.make_tool(
		name=name,
		description=spec["description"],
		parameters=spec["parameters"],
		handler=spec["handler"],
		requires_confirmation=spec.get("requires_confirmation", True),
		bound=spec.get("bound"),
	)


def find_spec(name: str) -> dict[str, Any] | None:
	for path in frappe.get_hooks(SOURCES_HOOK):
		spec = frappe.get_attr(path)(name)
		if spec:
			return spec
	return None
