# FinByz AI

FinByz AI is the AI hub for Frappe and ERPNext. It sits on top of Frappe's own Flow (agents, models, knowledge and
chat) and adds what a business needs to run AI every day: a Studio to build and watch agents, a workflow builder,
AI that fires on document events, a cost ledger with budgets, knowledge testing, chat channels, outside MCP tools
and a public API with a chat widget. Smaller FinByz apps, called engines, install on top of it.

Made by [FinByz Tech Pvt Ltd](https://finbyz.tech), an ERPNext partner in Ahmedabad, India.
Product page and documentation: https://finbyz.tech/solutions/finbyzai

## Who it is for

- Companies on Frappe or ERPNext 16 that want AI inside their ERP, with permissions, costs and approvals under control.
- Developers who want to build AI features as small Frappe apps without writing their own model, logging and
  budget code.

## What it adds

**Studio (`/ai`).** One React screen for everything below. Areas: Agents, Automations, Workflows, Knowledge, Tools,
Skills, Prompts, Models, MCP servers, Channels, API keys, Runs, Usage, Approvals, Engines and Settings. A "First
steps" panel ticks itself off from real data (access, provider, first agent, knowledge, budget, settings).

**FinByz AI workspace (`/desk/finbyz-ai`).** A tile on the apps screen opens it. Shortcuts to Studio, Agent Chat,
new agents and usage, plus cards for each area.

**Agents on Flow.** Agents, models, providers and knowledge bases are Frappe Flow records, so chat and permissions
are Flow's. FinByz AI adds AI Functions (one structured model call with a versioned, published prompt and a checked
output) and Agent Automations: an agent that runs when a document is created or changed, can wait for a human
approval, writes one timeline comment with the result, cost and a link to the run, and can chain to the next
automation.

**Workflow builder.** A durable automation engine with a canvas designer. Triggers (manual, filter criteria,
business events, schedules, inbound webhooks), logic (if/else, random split, dedupe, sub-workflow, go to), delays
(fixed, drip, until a date or event, business hours), record actions (create, update, copy, assign round robin,
ToDo, comment, note), email with templates and tracking, SMS, signed webhooks, and AI steps ("Understand with AI",
AI support agent, human approval). Runs survive restarts: timers, an outbox, a dead-letter queue, an idempotency
ledger, consent and suppression rules, versions, drafts and templates. Workflows can also be drafted from chat.

**Usage ledger and budgets.** Every model call in the hub becomes an AI Call row with tokens, cost and a link to
the document it served, rolled up per day. Budgets can warn or stop, and a kill switch stops all calls.

**Knowledge.** Bulk import of files (zip or a File Manager folder) and sitemaps into Flow knowledge bases, a strict
"answer only from sources" mode, and Knowledge Tests: question sets that are answered and judged automatically,
with a pass rate per run.

**Channels.** One inbound pipeline for chat channels: duplicate check, contact identity, consent, hand-off to a
person, business hours, then routing to an agent or a workflow. Staff replies from the record's timeline go back to
the customer. The web chat widget is built in; engines add more channels (for example WhatsApp).

**MCP servers and skills.** Connect outside MCP servers (Streamable HTTP, with OAuth where the server needs it) and
give their tools to agents and workflows. Tool lists are cached and refreshed hourly. Outbound URLs that resolve to
internal addresses are refused. Skills can be imported from a git repository or a zip of SKILL.md folders.

**Public API and chat widget.** AI API Keys narrow their owner's rights to chosen agents and functions. Only a hash
of the secret is stored. A public key lets the website chat widget talk to one agent from allowed origins only.

**Engines.** An engine is a Frappe app that declares itself with the `finbyzai_engines` hook and adds agents,
tools, workflow steps, channel adapters or Studio pages. A manager can switch an engine off in Studio. See
`docs/hub/engine-guide.md`.

## Requirements

- Frappe 16 with Frappe Flow. We run the hub on Frappe 16.60 and newer.
- Python 3.14.
- ERPNext is optional. Only the business-hours delay reads ERPNext's Holiday List, and only when one is chosen.
- An API key for at least one model provider, set in Flow (Flow Provider). Keys never live in this app's code.

## Install

```bash
bench get-app https://github.com/finbyz/FinByzAI --branch version-16
bench --site your-site install-app finbyzai
bench build --app finbyzai
```

`bench build` also runs this app's `yarn build`, which builds Studio from `workflow/` into
`finbyzai/public/workflow` and `finbyzai/www/ai.html`. Those files are not in git, so run it after every pull.

## First steps

1. Give people the roles **FinByzAI User** (use) or **FinByzAI Manager** (set up), plus **Flow User** for chat.
2. Open FinByz AI from the apps screen, then **Open Studio**.
3. In Studio, add a model provider and a model, then create your first agent.
4. Add a knowledge base and run a Knowledge Test to see how well it answers.
5. Set a monthly budget under Usage, then try the agent in Agent Chat.
6. For document-driven AI, create an Agent Automation, or build a workflow under Workflows.

## Older AI layer

The first version of this app had its own LangChain agents (AI Agent, LLM, LLM Provider, AI Tool, Knowledge Base
doctypes). They are still installed so existing sites keep working, but they are no longer in the FinByz AI menus.
New work should use Flow agents and AI Functions.

## Engines from FinByz

FinByz Reach (outreach), AI CRM, Chatforge (website chatbot) and WhatsApp ERPNext install on top of FinByz AI.
Each has its own repository under [github.com/finbyz](https://github.com/finbyz).

## Support

- Documentation: https://finbyz.tech/solutions/finbyzai
- Contact: https://finbyz.tech/contact
- Privacy: https://finbyz.tech/privacy-policy

## License

GNU General Public License v3.0. See `LICENSE`.
