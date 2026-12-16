# Upgrading FinByzAI to the hub release (draft)

Status: DRAFT, 4 Dec 2026. This is written from what is on `hub-refactor` today, not from a
finished release. The sections marked [[NEEDS: ...]] cannot be written until the removal and
move-out work in TASK41818 is done. Do not publish this as the 17.0.0 notes before then.

## Before you upgrade

1. Frappe must be 16.60 or newer (Flow ships in core from 16.60). `pyproject.toml` enforces this.
2. Take a backup of the site, with files.
3. Add the provider key in Desk, never in chat or a file: a Flow Provider (for example `anthropic`)
   with its Flow Models. Without it, nothing calls a model.
4. Start the Flow server for the bench (`bench flow-server setup`), and put it under supervisor
   in production (`flow_server_manager` set to `supervisor`).

## What migrate does

These patches run once, in this order:

| Patch | Effect |
| --- | --- |
| `v16_0.move_llm_settings_to_flow` | Copies LLM Provider and LLM rows to Flow Provider and Flow Model. Keys are copied on the server and never printed. LLM and LLM Provider become read-only. |
| `v16_0.link_agents_to_ai_functions` | Links converted agents to their AI Function, so old callers keep working. |
| `v16_0.convert_one_shot_agents` | Converts single-prompt agents to AI Functions and writes an Error Log "AI Agent conversion report". Agents with tools, a knowledge base, memory, images or a Flow Model without a key are skipped. Retired agents are disabled, not deleted. |
| `v17_0.export_retired_ai_data` | Writes one private, gzipped export of the old AI data (keys left out) before anything is removed. |

After every migrate the hub also relinks converted agents, because some apps ship agents as
fixtures that drop the link.

## Switches that are off by default

| Setting | What it does |
| --- | --- |
| `finbyzai_ai_generate_via_functions` (site config) | Runs plain-text "Understand with AI" steps through the AI Functions `summarize`, `draft` and `answer`, so the call is logged as an AI Call. Steps that need structured JSON keep the old path. Turn it on only after comparing output on a real model. |
| `finbyzai_hub_probe` (site config) | Syncs the probe agent, tools and trigger. For developers only. |

## What changes for people

- Models, agents, tools, chat, memory and knowledge are Flow's. FinByzAI Studio at `/ai` is the
  screen for them. The workflow canvas moved to `/ai/workflows`, and `/workflow` redirects there.
- Every model call writes an AI Call (cost, tokens, who). Budgets and a kill switch live in
  FinByzAI Hub Settings.
- New workflow steps: Run Flow agent, AI Function, AI choice, Wait for reply, MCP tool.
- Human approvals are signed. An approval whose draft or decision was changed in the database
  is refused. An approval created before this release has no signature and can only be rejected.
- Agents run as a named service user, never Administrator.

## Removed or moved

[[NEEDS: the list of removed doctypes, packages and agents. Removal is blocked until the 17 agents
still on the old engine are converted and the owner apps stop calling it. See `cleanup-status.md`.]]

[[NEEDS: the domain steps (Aircall, Asana, Instagram, abandoned cart, email tracking) that move out
to engine apps, and where each one lands.]]

Image AI Functions use Flow Models, as text functions do. An app declares an image function with
an `image_models` list; on migrate the hub sets the function's model to the first enabled Flow
Model in that list (`finbyzai/hub/registry.py`). Examples: `email_image` and `social_media_image`
in ai_crm. No image function reads an LLM record.

## Rollback

Restore the site backup. The retired-data export from `v17_0.export_retired_ai_data` is a copy of
the old AI data, not a restore point for the whole site.

## Not checked

- No run against a real model has been done yet, so costs from a real provider are unconfirmed.
- The full upgrade has not been tried on a copy of ERP data.
