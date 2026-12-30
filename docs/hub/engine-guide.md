# Building a FinByzAI engine

An engine is a Frappe app that installs on top of FinByzAI and adds one kind of AI work:
content, WhatsApp, Telegram, mail and so on. A company installs only the engines it uses.
This guide tells you how to build one. The sample engine in
`docs/sample_engine/` has one of each piece; copy it to start.

Read the hub plan (TASK41804) before you start.

## 1. Hub or engine?

| Put it in the hub (finbyzai) | Put it in an engine |
| --- | --- |
| Something every engine needs: the ledger, budgets, AI Functions, prompts, knowledge, MCP, the workflow engine, Studio's shell | Work for one channel or one business area |
| Model and provider settings (they live in Flow) | Agents, tools and triggers for that area |
| The rules (service users, logging, approvals) | Settings for that area |

If two engines need the same thing, it goes in the hub. Ask the hub owner first.

Never put provider code in the hub. Models and keys are Flow Providers and Flow Models.
Call a model only through Flow (agents) or an AI Function.

## 2. The app

Make a normal Frappe app with `required_apps = ["finbyzai"]` in `hooks.py`. Then declare
it as an engine:

```python
finbyzai_engines = [
	{
		"title": "WhatsApp Engine",
		"description": "Replies to WhatsApp messages with Flow agents.",
		"icon": "message-circle",
		"settings_doctype": "WhatsApp Engine Settings",
		"requires_finbyzai": ">=17.0,<18",
	}
]
```

- One entry: the app itself. Its name is the app name.
- `requires_finbyzai` is a version range. If the site's FinByzAI does not match, the
  engine shows **Needs newer hub** and the hub skips its `finbyzai_*` hooks. Migrate does
  not fail.
- The version comes from your app's `__version__` unless you give `"version"`.

After migrate the engine shows in Desk as a **FinByzAI Engine** row: status, version,
settings, service user, what it adds, and this month's model spend. A manager can switch
it off there. Then the hub skips its workflow steps, channel adapters, Studio pages,
AI Functions and prompts.

Status:

- **OK**: everything it declares loaded.
- **Needs newer hub**: see `requires_finbyzai`. Update FinByzAI.
- **Error**: something it declares is wrong. **Last Error** says what. The pieces that
  loaded still work.

## 3. Naming

- Flow names your agents, tools and triggers `<app>/<name>`, such as
  `whatsapp_engine/reply_agent`. Give them short snake_case names; Flow adds the prefix.
- Workflow step types are `action.<app>.<name>`, such as `action.whatsapp_engine.send_template`.
  The hub refuses any other name.
- AI Functions and prompts have one name across the site. Start them with your area:
  `whatsapp_reply`, not `reply`.
- Studio routes are lower case, such as `whatsapp/inbox`.

## 4. Agents, tools and triggers: Flow's own hooks

Use Flow's hooks directly. The hub does not wrap them.

```python
flow_agents = ["whatsapp_engine.agents.agents"]
flow_tools = ["whatsapp_engine.tools.send_template"]
flow_triggers = ["whatsapp_engine.agents.triggers"]
```

An engine may import `frappe.flow` (`from frappe.flow import Agent, Trigger, tool`).
Only finbyzai's own code goes through `finbyzai.hub.flow_bridge`.

A tool:

```python
from typing import Annotated
from frappe.flow import tool

@tool
def note_word_count(note: Annotated[str, "The name of the Note"], *, ctx) -> dict:
	"""Count the words in a Note the user can read."""
	doc = frappe.get_doc("Note", note)
	doc.check_permission("read")
	...
```

- The docstring is the description the model sees. The `Annotated` text describes each
  argument.
- Check permissions in the tool. The tool runs as the chatting user, or as the trigger's
  `run_as` user.
- A tool that changes data or sends something must ask first:
  `@tool(requires_confirmation=True, confirm_prompt="Send {template} to {phone}?")`.

Because Flow reads these hooks, the version check cannot hold them back. Keep your
agents working on the oldest hub your `requires_finbyzai` allows.

## 5. Service users: never Administrator

A Flow trigger without `run_as` runs as **Administrator**. An automation must never do
that. Give your engine its own user:

```python
from finbyzai.hub.engines import ensure_service_user

def service_user() -> str:
	return ensure_service_user("whatsapp_engine", ["Flow User", "FinByzAI User", "WhatsApp Agent"])

def triggers() -> list:
	return [Trigger(title="new_message", agent="reply_agent", doctype="WhatsApp Message",
	                doc_event="after_insert", prompt="...", run_as=service_user())]
```

`ensure_service_user(engine, roles)`:

- makes `<engine>@engines.finbyzai.invalid`, a System User with exactly these roles
  (it also has the roles every System User gets: All and Desk User);
- refuses System Manager and Administrator;
- gives it no password and no API key, and allows logins only from an address no request
  comes from, so nobody can log in as it;
- is safe to call on every migrate. Call it from `after_install` and in `triggers()`, so
  the user exists before Flow writes the trigger.

Give it the fewest roles that work. It needs **Flow User** to use a Flow agent: without
it Flow skips the trigger ("cannot use agent"). If the agent has roles of its own, the
user needs one of them too. It must also be able to read the trigger's DocType. Use the
same user as `run_as` in your workflow steps and Agent Automations.

## 6. Every model call is logged

Every call to a model writes an **AI Call** row: model, tokens, cost, engine, user. This is
how budgets, the kill switch and the engine's spend work. You get this for free when you:

- run a Flow agent (the hub logs each model call of the run), or
- run an AI Function: `finbyzai.hub.functions.run_function("whatsapp_reply", inputs)`.

Never call a provider SDK or LiteLLM yourself. A call that is not in the ledger is a bug.
Budgets with target **Engine** use your app name.

## 7. AI Functions and prompts

One-shot work (classify, extract, write a title) is an AI Function, not an agent.

```python
finbyzai_prompts = ["whatsapp_engine.functions.prompts"]
finbyzai_functions = ["whatsapp_engine.functions.functions"]
```

```python
def prompts():
	return [{"name": "whatsapp_reply", "category": "WhatsApp",
	         "system": "You reply to customers ...", "user": "Message: {{ text }}"}]

def functions():
	return [{"name": "whatsapp_reply", "kind": "Text", "prompt": "whatsapp_reply",
	         "description": "...", "models": ["anthropic/claude-haiku-5-5"], "timeout": 20}]
```

They sync after migrate and are locked: a site may only change the model and switch them
on or off. A changed prompt text becomes a new prompt version. `kind` is Text, JSON,
Classify, Extract, Score, Image or Embedding. `models` is a list of preferred Flow Models;
the site's first enabled chat model is the fallback.

An input named `audio_url` (`data:audio/mp3;base64,...`) goes to the model as a recording. List only models that
listen, such as Gemini, and check `finbyzai.hub.functions.AUDIO_FORMATS` first: an older hub has no such name.

## 8. Workflow steps

```python
finbyzai_workflow_nodes = ["whatsapp_engine.workflow.nodes"]
```

```python
def nodes():
	return [{
		"type": "action.whatsapp_engine.send_template",
		"label": "Send WhatsApp template",
		"description": "...",
		"category": "WhatsApp",
		"executor": "whatsapp_engine.workflow.send_template",
		"default_config": {"template": "", "run_as": ""},
		"authoring_schema": {"required": ["template", "run_as"]},
		"output_paths": ["message_id", "status"],
	}]

def send_template(run, token, node, record, value_record, outputs) -> dict:
	config = node.get("config") or {}
	...
	return {"status": "COMPLETE", "output": {"message_id": "...", "status": "sent"}}
```

- `type`, `label` and `executor` are required.
- The executor gets the workflow run, the token, the step (its settings are in
  `node["config"]`), the record, the record's values and the outputs of earlier steps.
  Return `{"status": "COMPLETE", "output": {...}}`, or just the output dict.
- An engine step has one way out. Steps with branches (success and failure paths) need a
  change in the workflow builder; ask its owner.
- A step that sends or changes something outside must not run twice when a run is
  retried. Use the effect ledger the way `finbyzai.hub.mcp.execute_mcp_tool` does.
- A step that runs as a user must refuse Administrator: use
  `finbyzai.workflow_builder.flow_steps.run_as_problems`.
- In a test run (simulation) the step is not executed; its output shows as simulated.

## 9. Channel adapters (draft)

The channel core (gateway, conversations, identity, consent, outbox) is hub subtask 8
(TASK41812), which is not finished. The hub already reads this hook and lists the
adapters; the contract below may change with subtask 8.

```python
finbyzai_channel_adapters = [
	{"name": "whatsapp", "title": "WhatsApp", "adapter": "whatsapp_engine.channel.WhatsAppAdapter"},
]
```

The adapter class is expected to:

- `verify(request) -> bool`: check that an incoming webhook really comes from the provider;
- `parse_inbound(request) -> list[dict]`: turn a webhook into messages
  (`{"external_id", "sender", "text", "attachments", "received_at"}`);
- `send(message: dict) -> dict`: send one outbox message and return the provider's id
  and status. The hub's outbox calls it; never send from an agent tool directly.

Names are unique across the site; the first app to claim a name keeps it.

## 10. Studio pages (draft)

Studio is hub subtasks 12 and 13 (TASK41816, TASK41817), not finished. The hub already
reads this hook and returns the pages each user may open from
`finbyzai.hub.engines.list_engines`.

```python
finbyzai_studio_pages = [
	{
		"route": "whatsapp/inbox",
		"label": "WhatsApp Inbox",
		"module": "/assets/whatsapp_engine/js/studio_inbox.js",
		"agent_tab": "WhatsApp",
		"roles": ["FinByzAI User"],
	}
]
```

- `module` must be under `/assets/<your app>/`. It is an ES module that exports
  `mount(el, context)` and `unmount(el)`. `context.call(method, args, write)` calls a
  whitelisted method by its dotted path: a GET, or a POST with the CSRF token when `write`
  is true. `context.route` and `context.user` give the page its route and the signed-in user.
- Studio opens the page at `/ai/<route>`. A route that Studio already uses (such as `agents`)
  shows Studio's page, not yours.
- `agent_tab`, when set, adds a tab with this label to Studio's agent editor.
- `roles`: who sees the page. Empty means every FinByzAI user.
- Whitelisted methods the page calls need `methods=[...]`, type hints and their own
  permission checks.

## 11. Tests

- Put tests in `<app>/tests/` and subclass `frappe.tests.IntegrationTestCase`.
- Test that your engine row is **OK**, your Flow tool exists, your trigger's `run_as` is
  your service user, and each workflow executor returns the right output. See
  `docs/sample_engine/finbyzai_sample_engine/tests/test_sample_engine.py`.
- Do not call a real model in tests. Test the code around it.
- Scan with Frappe's semgrep rules before you commit.

## 12. Versions

- Use semantic versions (major.minor.patch) in your app's `__init__.py`.
- The major version follows Frappe's: 16.x for Frappe v16.
  [[NEEDS: link to the finbyz-ops versioning rules]]
- Set `requires_finbyzai` to the oldest hub that has what you use. Raise it when you start
  to use something new.

## 13. Never

- Never run an automation, trigger or workflow step as Administrator.
- Never call a model outside Flow or an AI Function, so never skip the AI Call ledger.
- Never put provider code or keys in an engine or the hub.
- Never add fields to Flow's own doctypes (Flow Agent, Flow Tool, Flow Trigger ...).
- Never copy code from Huf (it is AGPL). Ideas only.
- Never give a service user System Manager.

## 14. Checklist for a new engine

1. Copy `docs/sample_engine`, rename the app and the module.
2. Fill `finbyzai_engines` and `requires_finbyzai`.
3. Make the service user with the fewest roles.
4. Add agents, tools and triggers with Flow's hooks; triggers use the service user.
5. Add AI Functions, workflow steps, adapters and Studio pages as needed.
6. Install on a dev site, migrate, and check the FinByzAI Engine row is **OK**.
7. Run your tests and semgrep.
