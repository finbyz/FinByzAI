"""The public API, `/api/method/finbyzai.hub.api.v1.<name>`.

Every call carries an AI API Key in the header `X-FinByzAI-Key` (Frappe takes the
Authorization header for itself). The key says which agents and AI Functions the caller
may reach; a call runs as the key's owner, or for a widget visitor as the agent's named
service user, so a key can only narrow rights. Every model call is logged to the ledger
with engine "api" and the key.

`send_message` answers as Server-Sent Events: `run`, then `delta` and `message`, then `done`.
Flow gives the finished answer, not tokens, so one `message` event normally carries it all.
"""

from __future__ import annotations

import json
import time
from contextlib import contextmanager

import frappe
from frappe import _
from frappe.utils import now_datetime
from werkzeug.wrappers import Response

from finbyzai.hub import api_keys, functions, ledger

CONVERSATION = "AI API Conversation"
MAX_MESSAGE = 4000
# M8: a synchronous Gunicorn worker is held open for the whole stream. 55s was long enough
# that a handful of concurrent guest connections could exhaust the worker pool; keep this
# short and rely on MAX_CONCURRENT_STREAMS plus the widget's get_conversation poll for
# anything that legitimately needs longer.
STREAM_SECONDS = 18
# How many _stream calls may be in flight at once, site-wide. Past this, a new stream is
# refused up front (no worker held) with a "busy" event the widget can retry/poll against.
MAX_CONCURRENT_STREAMS = 40
POLL_SECONDS = 0.5
PING_SECONDS = 10
FINISHED = ("Completed", "Failed", "Denied")


@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep: guest-whitelisted-method
def widget_config(agent: str) -> dict:
	"""What the widget shows: title, greeting, consent line, and whether it may call a person."""
	caller = api_keys.authenticate("chat")
	_check_agent(caller, agent)
	profile = frappe.db.get_value(
		"AI Agent Profile",
		{"agent": agent},
		["widget_title", "widget_greeting", "widget_consent", "widget_handoff", "widget_gateway"],
		as_dict=True,
	)
	return {
		"title": profile.widget_title or frappe.db.get_value("Flow Agent", agent, "title") or agent,
		"greeting": profile.widget_greeting or "",
		"consent": profile.widget_consent or "",
		"handoff": bool(profile.widget_handoff and profile.widget_gateway),
	}


@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep: guest-whitelisted-method
def start_conversation(agent: str) -> dict:
	"""Open a conversation with `agent`. A widget visitor also gets a signed visitor token."""
	caller = api_keys.authenticate("chat")
	_check_agent(caller, agent)
	token = None
	visitor = None
	if caller.public:
		visitor = api_keys.visitor_from_token(_visitor_token(), caller.key.key_id)
		if not visitor:
			visitor, token = api_keys.issue_visitor_token(caller.key.key_id)
			_set_visitor_cookie(token)
	doc = frappe.get_doc(
		{"doctype": CONVERSATION, "api_key": caller.key.name, "agent": agent, "visitor": visitor}
	).insert(ignore_permissions=True)
	return {"conversation": doc.name, "visitor_token": token}


@frappe.whitelist(allow_guest=True, methods=["POST"], xss_safe=True)  # nosemgrep: guest-whitelisted-method
def send_message(conversation: str, message: str):
	"""Send one message and stream the answer (Server-Sent Events)."""
	caller = api_keys.authenticate("chat")
	conv = _conversation(caller, conversation)
	_check_agent(caller, conv.agent)
	text = (message or "").strip()
	if not text or len(text) > MAX_MESSAGE:
		frappe.throw(_("A message needs 1 to {0} characters.").format(MAX_MESSAGE), frappe.ValidationError)
	_visitor_limits(caller, conv)
	if _handed_off(conv):
		from finbyzai.hub.channels import handoff

		handoff.comment_customer_message(frappe.get_doc("Channel Conversation", conv.channel_conversation), text)
		return _sse(_event("handoff", {"status": "Handed off"}) + _event("done", {}))
	if conv.current_run and frappe.db.get_value("Flow Run", conv.current_run, "status") in ("Running", "Paused"):
		frappe.throw(_("Wait for the answer to the last message."), frappe.ValidationError)
	run = _start_run(caller, conv, text)
	return _sse(_stream(run.name))


@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep: guest-whitelisted-method
def get_conversation(conversation: str) -> dict:
	"""The conversation so far: visitor and agent messages, and a person's replies after a hand-off."""
	caller = api_keys.authenticate("chat")
	conv = _conversation(caller, conversation)
	return {
		"conversation": conv.name,
		"agent": conv.agent,
		"status": "Handed off" if _handed_off(conv) else "AI",
		"running": bool(conv.current_run and frappe.db.get_value("Flow Run", conv.current_run, "status") == "Running"),
		"messages": _messages(conv),
	}


@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep: guest-whitelisted-method
def get_run(run: str) -> dict:
	"""Status and answer of one run of a conversation of this key."""
	caller = api_keys.authenticate("read_runs")
	row = frappe.db.get_value(
		"Flow Run", run, ["status", "output", "reference_doctype", "reference_name"], as_dict=True
	)
	if not row or row.reference_doctype != CONVERSATION:
		frappe.throw(_("Not found."), frappe.DoesNotExistError)
	if frappe.db.get_value(CONVERSATION, row.reference_name, "api_key") != caller.key.name:
		frappe.throw(_("Not found."), frappe.DoesNotExistError)
	return {"status": row.status, "output": row.output if row.status == "Completed" else None}


@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep: guest-whitelisted-method
def run_function(name: str, inputs: str | dict | None = None) -> dict:
	"""Run an AI Function the key lists, as the key's owner."""
	caller = api_keys.authenticate("run_function")
	if not api_keys.may_run_function(caller, name):
		frappe.throw(_("This key cannot run that AI Function."), frappe.PermissionError)
	try:
		values = json.loads(inputs) if isinstance(inputs, str) and inputs else (inputs or {})
	except ValueError:
		frappe.throw(_("Inputs must be valid JSON."), frappe.ValidationError)
	if not isinstance(values, dict):
		frappe.throw(_("Inputs must be an object."), frappe.ValidationError)
	with _as(caller.user), ledger.ai_context(api_key=caller.key.name):
		return functions.run_function(name, values)


@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep: guest-whitelisted-method
def handoff(conversation: str) -> dict:
	"""The visitor asks for a person. Needs a hand-off gateway on the agent's profile."""
	caller = api_keys.authenticate("chat")
	conv = _conversation(caller, conversation)
	profile = frappe.db.get_value(
		"AI Agent Profile", {"agent": conv.agent}, ["widget_handoff", "widget_gateway"], as_dict=True
	)
	if not (profile and profile.widget_handoff and profile.widget_gateway):
		frappe.throw(_("This agent cannot hand a chat to a person."), frappe.ValidationError)
	from finbyzai.hub.channels import handoff as channel_handoff

	if not _handed_off(conv):
		channel = _channel_conversation(conv, profile.widget_gateway)
		if not channel_handoff.hand_off(channel, _("The visitor asked for a person.")):
			frappe.throw(_("A person could not be reached. Try again later."), frappe.ValidationError)
	return {"status": "Handed off"}


# --- helpers ---------------------------------------------------------------------------


def _check_agent(caller, agent: str) -> None:
	# the same answer for an agent that does not exist and one the key may not reach
	if not api_keys.may_use_agent(caller, agent):
		frappe.throw(_("This key cannot use that agent."), frappe.PermissionError)


def _conversation(caller, name: str):
	row = frappe.db.get_value(CONVERSATION, name, ["api_key", "visitor"], as_dict=True)
	owned = row and row.api_key == caller.key.name
	if owned and caller.public:
		owned = bool(row.visitor) and row.visitor == api_keys.visitor_from_token(_visitor_token(), caller.key.key_id)
	if not owned:
		frappe.throw(_("Not found."), frappe.DoesNotExistError)
	return frappe.get_doc(CONVERSATION, name)


def _visitor_token() -> str | None:
	return frappe.get_request_header(api_keys.VISITOR_HEADER) or getattr(frappe.request, "cookies", {}).get(api_keys.VISITOR_COOKIE)


def _set_visitor_cookie(token: str) -> None:
	frappe.local.cookie_manager.set_cookie(
		api_keys.VISITOR_COOKIE,
		token,
		max_age=api_keys.VISITOR_DAYS * 86400,
		secure=True,
		httponly=True,
		samesite="None",
	)


def _visitor_limits(caller, conv) -> None:
	if not caller.public:
		return
	ip = frappe.local.request_ip or "unknown"
	if not api_keys.hit(f"visitor:{conv.visitor}", caller.key.visitor_limit_per_hour or 30, 3600) or not api_keys.hit(
		f"ip:{caller.key.name}:{ip}", caller.key.ip_limit_per_hour or 120, 3600
	):
		frappe.throw(_("Too many messages. Try again later."), frappe.TooManyRequestsError)


def _handed_off(conv) -> bool:
	return bool(
		conv.channel_conversation
		and frappe.db.get_value("Channel Conversation", conv.channel_conversation, "status") == "Handed off"
	)


def _channel_conversation(conv, gateway: str):
	if conv.channel_conversation:
		return frappe.get_doc("Channel Conversation", conv.channel_conversation)
	channel = frappe.get_doc(
		{"doctype": "Channel Conversation", "gateway": gateway, "room": conv.name, "status": "AI"}
	).insert(ignore_permissions=True)
	conv.db_set("channel_conversation", channel.name)
	return channel


def _start_run(caller, conv, text: str):
	from finbyzai.hub import flow_bridge

	user = api_keys.chat_user(caller, conv.agent)
	with ledger.ai_context(api_key=caller.key.name):
		run = flow_bridge.start_agent_run(
			conv.agent,
			text,
			run_as=user,
			reference_doctype=CONVERSATION,
			reference_name=conv.name,
			session=conv.flow_session or None,
		)
	conv.db_set({"flow_session": run.session, "current_run": run.name, "last_message_on": now_datetime()})
	return run


def _messages(conv) -> list[dict]:
	rows = []
	for run in frappe.get_all(
		"Flow Run",
		filters={"reference_doctype": CONVERSATION, "reference_name": conv.name},
		fields=["input", "output", "status", "creation"],
		order_by="creation asc",
	):
		rows.append({"role": "visitor", "text": run.input, "at": str(run.creation)})
		if run.status == "Completed" and run.output:
			rows.append({"role": "agent", "text": run.output, "at": str(run.creation)})
	if conv.channel_conversation:
		for message in frappe.get_all(
			"Channel Message",
			filters={"conversation": conv.channel_conversation, "direction": "Out"},
			fields=["text", "sent_at"],
			order_by="sent_at asc",
		):
			rows.append({"role": "staff", "text": message.text, "at": str(message.sent_at)})
	return sorted(rows, key=lambda row: row["at"])


@contextmanager
def _as(user: str):
	"""Run as `user` whoever called (a guest on the wire), then restore the caller."""
	session = frappe.local.session
	previous, sid, data = session.user, session.sid, session.data
	frappe.set_user(user)  # nosemgrep: frappe-setuser -- the key's owner, checked by authenticate
	try:
		yield
	finally:
		frappe.set_user(previous)  # nosemgrep: frappe-setuser
		session.sid, session.data = sid, data


# --- Server-Sent Events ----------------------------------------------------------------


def _event(name: str, data: dict) -> str:
	return f"event: {name}\ndata: {json.dumps(data)}\n\n"


def _sse(events) -> Response:
	response = Response(iter([events]) if isinstance(events, str) else iter(events), mimetype="text/event-stream")
	response.headers["Cache-Control"] = "no-cache"
	response.headers["X-Accel-Buffering"] = "no"
	return response


STREAM_CONCURRENCY_KEY = "finbyzai-stream-concurrency"


@contextmanager
def _stream_slot():
	"""Caps how many _stream generators may be mid-flight at once, so a burst of guest
	connections cannot each hold a worker for STREAM_SECONDS and exhaust the pool (M8).
	Reuses the same cache counter pattern as api_keys.hit()/_record_auth_failure, but as a
	live in-flight count (increment on entry, decrement on exit) rather than a fixed window."""
	bucket = frappe.cache.make_key(STREAM_CONCURRENCY_KEY, shared=True)
	count = frappe.cache.incrby(bucket, 1)
	if count == 1:
		frappe.cache.expire(bucket, STREAM_SECONDS * 4)  # safety net if a worker is killed mid-stream
	if count > MAX_CONCURRENT_STREAMS:
		frappe.cache.decrby(bucket, 1)
		yield False
		return
	try:
		yield True
	finally:
		frappe.cache.decrby(bucket, 1)


def _stream(run: str):
	"""Events for one run. The request has already committed, so each poll commits to see the
	flow server's writes. After STREAM_SECONDS the client gets `pending` and reads
	`get_conversation`. Refuses to start (a `busy` event, no worker held) past
	MAX_CONCURRENT_STREAMS."""
	with _stream_slot() as acquired:
		if not acquired:
			yield _event("busy", {"run": run})
			yield _event("done", {})
			return
		yield _event("run", {"run": run})
		deadline = time.monotonic() + STREAM_SECONDS
		last_ping = time.monotonic()
		sent = 0
		while time.monotonic() < deadline:
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- refresh the snapshot to read the flow server's writes
			row = frappe.db.get_value("Flow Run", run, ["status", "output"], as_dict=True)
			output = row.output or ""
			if len(output) > sent:
				yield _event("delta", {"text": output[sent:]})
				sent = len(output)
			if row.status in FINISHED:
				if row.status == "Completed":
					yield _event("message", {"text": output})
				else:
					yield _event("error", {"message": _("The agent could not answer. Try again.")})
				yield _event("done", {})
				return
			if row.status == "Paused":
				yield _event("error", {"message": _("The agent needs approval it cannot get here.")})
				yield _event("done", {})
				return
			if time.monotonic() - last_ping > PING_SECONDS:
				last_ping = time.monotonic()
				yield ": ping\n\n"
			time.sleep(POLL_SECONDS)
		yield _event("pending", {"run": run})
		yield _event("done", {})
