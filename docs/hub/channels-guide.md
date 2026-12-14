# Channels core: guide for engine apps (TASK41812)

The hub holds the contract, the records and the pipeline. It holds no provider code. A
WhatsApp, Telegram, mail, Teams or web-chat app fills in one class.

## 1. Write an adapter

```python
from finbyzai.hub import channels

class Telegram(channels.Adapter):
	def verify(self, request) -> bool: ...          # is this request really from the provider?
	def normalise(self, request) -> list[channels.InboundMessage]: ...
	def send(self, conversation, message) -> channels.SendResult: ...
```

Declare it in `hooks.py`:

```python
finbyzai_channel_adapters = [{"name": "telegram", "title": "Telegram", "adapter": "my_app.channels.Telegram"}]
```

`send` must return one of five honest answers:

| Status | Meaning | What the hub does |
| --- | --- | --- |
| `sent` | the provider has it | marks Sent |
| `transient` | the provider did not take it | retry later, 30 s growing to 1 h, 6 tries |
| `ambiguous` | it may have been delivered | **never sends it again**; a person looks |
| `permanent` | it will never work | Failed |
| `blocked` | the provider or a rule refuses | Blocked |

An exception from `send` counts as `ambiguous`.

## 2. Make a gateway

Create a Channel Gateway (adapter, service user, default agent or workflow, business hours,
hand-off target). The provider posts to
`/api/method/finbyzai.hub.channels.api.webhook?gateway=<gateway name>`. The hub calls
`verify`, then `normalise`, and answers at once. The messages are processed in a background
job as the gateway's service user. Settings that belong to the provider (tokens, phone
number ids) live in your own app, not on the gateway.

## 3. What happens to a message

duplicate check, identity, consent (STOP and START), handed off, business hours, your own
steps, then routing.

- **Duplicate:** the message key is a hash of gateway and provider event id. A repeat is ignored.
- **Consent:** `STOP` blocks every send to that contact until `START`. Marketing needs an
  opt-in, utility does not. Use `finbyzai.hub.channels.consent.can_send(contact, channel, purpose)`
  before any proactive send of your own.
- **Business hours:** days, an open window (may pass midnight) and a Holiday List. After hours:
  Away Reply (once per conversation per closed window), Let AI Answer, or Silent.
- **Your own steps:** `finbyzai_channel_pipeline = ["my_app.steps.check"]`. Each is
  `step(ctx) -> str | None`. Return None to continue. Any text stops the pipeline and is
  stored as the decision.
- **Routing:** a workflow waiting on "Wait for reply" gets the message first. Otherwise
  Agent Automations with the trigger event `channel.message` are enrolled. Otherwise the
  gateway's routing rules, then its default workflow or Flow agent. The agent keeps one Flow
  session per conversation, with strict grounding when its profile says Strict. Two messages
  never run at once: the second waits for the first run to end.

## 4. Workflow email and SMS

The workflow steps Send email, Send SMS and the email and SMS of Notify user also leave
through the outbox, with `outbox.deliver(send_key, transmit, ...)`. Such a row has no
conversation: it references the record and the Automation Run, and its Channel is EMAIL or
SMS. The workflow still owns the retry, so the every-minute job leaves these rows alone.

- Right before the send, `can_send` is checked for the record, the recipient and the
  workflow. A STOP, an opt-out or a matching Automation Suppression Rule stops it: the row
  is Blocked and the transport is never called. A blocked email shows as suppressed in the
  step output; a blocked SMS fails the step.
- The send key comes from the workflow step, so a retried step finds its row. A row that is
  Sending, Sent or Ambiguous is never sent again: the step waits for a person instead.
- A test send from the workflow's test mode goes to the tester, so the record's consent rows
  and the Suppression Rules do not apply to it.

`can_send(contact, channel, purpose, *, recipient, workflow, record, require_grant)`:
`workflow` and `record` add that workflow's Suppression Rules, `recipient` limits consent
rows to that address (rows without an address count for every address), and
`require_grant` asks for an opt-in for any purpose. The engine checks the same rules when a
record enters a workflow (`consent.suppression_rule`).

## 5. Hand-off

A hand-off keyword, a routing rule, or a failed AI run creates a ToDo, Issue or Lead,
marks the conversation Handed off, and stops the AI. The customer's later messages become
comments on that record. A comment by a real staff user (not the service user) goes back
out through the outbox, once. "Release to AI" on the conversation gives it back.

## 6. Staff identity

A staff link needs two proofs: the user opens the signed link while logged in
(`identity.open_staff_link`), then sends `CONFIRM` from that provider id. A Pending link
never resolves.

## 7. Audit

Records created while a message is processed get "Channel Conversation: <name>" in their
AI Source field (for the DocTypes listed in the hub settings).

## Tests

`finbyzai/hub/tests/test_channels.py` is the conformance suite with a fake adapter:
register one with `channels.register_adapter("name", MyAdapter)` and copy the cases that
matter for your provider. `finbyzai/hub/tests/test_outbox_consent.py` covers workflow sends
and Suppression Rules.

## Not done yet

- The gateway's tool allow and deny lists are stored but Flow has no per-run tool filter
  yet, so they are not enforced.
- Away windows on holidays and days off are named per day, so a long weekend can send one
  away reply per day.
