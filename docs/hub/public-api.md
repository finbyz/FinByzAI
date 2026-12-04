# Public API and chat widget (TASK41814)

Any Flow agent can be used from outside Desk: a website, a client portal, a partner
system. Flow itself only has a guest chat API.

## Keys

Make an **AI API Key** (Desk, FinByzAI Hub). It has an owner, a label, the agents and AI
Functions it may reach, the scopes (chat, run function, read runs), a rate limit per
minute and an expiry.

- The key is `<key id>.<secret>`. **Only the SHA-256 of the secret is stored.** Desk shows
  the key once, when it is made or when the secret is rotated.
- **A key only narrows its owner's rights.** A call with a secret key runs as the owner, so
  Frappe's own permissions apply on top of the key's lists. A key cannot list an agent its
  owner cannot read, and an owner who loses access loses it through the key.
- A **public key** (for the widget) is its key id alone. It reaches exactly one agent, can
  only chat, and works only from its allowed origins (https only, except localhost).
- A **secret key** sent from a browser is refused (it has an `Origin` header): a secret in a
  web page is a leaked secret.
- Wrong, unknown, revoked, expired and disabled-owner keys all give the same 401.

## Calls

Send the key in the header `X-FinByzAI-Key` (Frappe uses `Authorization` itself).

| Call | Method | Needs scope |
| --- | --- | --- |
| `/api/method/finbyzai.hub.api.v1.start_conversation` `agent` | POST | chat |
| `.send_message` `conversation`, `message` | POST, answers as Server-Sent Events | chat |
| `.get_conversation` `conversation` | GET | chat |
| `.get_run` `run` | GET | read runs |
| `.run_function` `name`, `inputs` | POST | run function |
| `.widget_config` `agent`, `.handoff` `conversation` | GET, POST | chat, public key |

`send_message` events: `run`, `delta`, `message`, `pending`, `error`, `handoff`, `done`.
Flow gives the finished answer, not tokens, so `message` normally carries the whole reply.
After 55 seconds without an answer the stream sends `pending` and the caller reads
`get_conversation`. A second message while one is running is refused until it ends.

Every model call is logged in the ledger with engine `api` and the key (AI Call, field
API Key). Limits: per key per minute; for a widget visitor also per visitor and per IP
address per hour.

## The chat widget

1. Make a **public** AI API Key for the agent, with the page's origin in Allowed Origins.
2. Open the agent's **AI Agent Profile**, tab **Embed**: switch the widget on, choose the
   key, the **service user** visitor chats run as, and the **tools visitors may use**.
3. Paste the snippet from the Embed tab into the page:

```html
<script src="https://YOUR-SITE/assets/finbyzai/js/finbyzai_widget.js"
        data-agent="AGENT" data-key="PUBLIC KEY ID" async></script>
```

Theme it with CSS variables on the page: `--finbyzai-accent`, `--finbyzai-bg`,
`--finbyzai-text`, `--finbyzai-radius`, `--finbyzai-font`. The widget has a launcher, a
chat panel, a consent line, and "Talk to a person" when a hand-off gateway is set (the
gateway can use the built-in adapter `web_widget`). A static test page is in
`docs/hub/widget-test.html`.

What keeps a stranger's chat narrow:

- The profile refuses a widget unless the agent's tools are all on the explicit list, none
  is a general tool (Flow's `read_records`, `find_doctypes`, `describe`, `run_report`,
  `web_fetch` and the like, or anything that creates, updates or deletes documents), and
  the run-as user is a named user without System Manager.
- The visitor is anonymous: a signed visitor token (id, key, expiry) in the header
  `X-FinByzAI-Visitor`, and also in an HttpOnly, Secure, SameSite=None cookie. Browsers that
  block third-party cookies still work through the header. No token is ever put in a URL.
- A visitor can only open conversations they started. Strict grounding comes from the
  agent's profile (the strict rule is added to the agent's instructions).
- The browser may call the API only from the origins of enabled public keys (CORS), and
  the key's own list is checked again on every call.
- The widget lives in the page in a shadow DOM and is not framed, so `frame-ancestors` does
  not apply. It listens to `postMessage` only from the page's own origin (`finbyzai:open`,
  `finbyzai:close`).

## Limits to know

- Flow's built-in tools run as the service user, so give that user the fewest roles it can have.
- The tools a visitor may use cannot be narrowed per run by Flow. The profile check enforces it when the widget is switched on, not on every call.
