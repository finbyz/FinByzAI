# Notes on Frappe Flow for the hub

Facts we rely on, learned while building and deploying 16.2.x (Frappe 16.62). Flow is alpha: re-check these after every
Frappe update.

## One door to Flow
- `finbyzai/hub/flow_bridge.py` is the only module that imports `frappe.flow` (the docs sample engine is the exception).
  It re-exports `Agent`, `Tool`, `ToolContext`, `Trigger`, `Pending` and `tool`, so other code imports them from the bridge.
- Minimum version: Frappe 16.60 (`MIN_FRAPPE_VERSION`).

## Code-declared parts
- Hooks: `flow_agents`, `flow_tools`, `flow_triggers`. Our own extra hooks: `finbyzai_runtime_tools`, `finbyzai_prompts`,
  `finbyzai_functions`, `finbyzai_channel_adapters`, `finbyzai_workflow_nodes`.
- `flow_tools` has no on/off switch: listed tools always sync. Keep probe tools out of production when the clean-up runs.
- Agents declared in code are system generated: users may switch them on and off and change the model, not the
  instructions. That is why strict grounding cannot be written into them by the hub (AI Agent Profile shows a message).

## Pattern chosen for tools built at runtime
Flow tools are Python functions known at import time. MCP tools and probe tools are made at runtime through
`flow_bridge.make_tool` / `register_runtime_tool`, which register a generic proxy in `finbyzai.hub.runtime_tools`.
Tools that change data default to `requires_confirmation=True`.

## Usage and cost
- `flow_bridge.read_usage(session, since_seq)` reads `usage` entries from the daemon log, sub-agent calls included (Flow
  counts them in Flow Run.usage too). The usage event has no model name: take it from the session.
- `hub/usage.py` writes one AI Call per usage entry from the Flow Run `on_update` hook, keeps the last seq per session so
  nothing is counted twice, and an hourly sweeper (`collect_missed_usage`, 50 sessions per run) picks up missed rows.
- [[NEEDS: timing of read_usage on a 30-turn session, measured on a dev site with a real model]].

## Models and keys
- Keys live in Flow Provider / Flow Model. `get_model` resolves model key first, then the provider key.
- Direct LiteLLM calls must pass `drop_params=True`: Claude 5.5 accepts only temperature 1, and other providers refuse
  other parameters. Without it every converted agent failed in the 8 Dec test.

## Daemon
Local mode, started on demand by `ensure_running`; no supervisor program. Flow chat is at `/flow`, our Studio at `/ai`.

## Knowledge
Chats in Flow do not pass through `knowledge.grounded_input`, so Strict grounding is added to the agent's own
instructions when an AI Agent Profile is switched to Strict (`AIAgentProfile._add_strict_rule`). Channel messages and
API calls get the rule and sources through `grounded_input`.
