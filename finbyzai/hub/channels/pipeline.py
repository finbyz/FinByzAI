"""The inbound pipeline. One message goes through ordered steps, the first step that does
not return None decides, and that decision is stored on the Channel Message.

duplicate -> identity -> consent -> handed off -> business hours -> [apps' steps] -> route

An app adds steps with the hook `finbyzai_channel_pipeline` (dotted paths of functions
`step(ctx) -> str | None`); they run before `route`. `route` resumes a workflow that waits
for a reply, fires Agent Automations on "channel message", applies the gateway's routing
rules, or runs the Flow agent in the conversation's own session.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

import frappe
from frappe import _
from frappe.utils import now_datetime

from finbyzai.hub import channels, ledger
from finbyzai.hub.channels import consent, handoff, hours, identity, outbox

MESSAGE = "Channel Message"
CONVERSATION = "Channel Conversation"
PIPELINE_HOOK = "finbyzai_channel_pipeline"
ON_DONE = "finbyzai.hub.channels.pipeline.on_agent_done"
DEFAULT_AWAY = "We are closed now. We will reply when we open."


@dataclass
class Context:
	gateway: Any
	conversation: Any
	inbound: channels.InboundMessage
	message: Any = None

	@property
	def text(self) -> str:
		return self.inbound.text or ""


def receive(gateway: str, messages: list[channels.InboundMessage | dict]) -> list[str]:
	"""Process each inbound message of one webhook call; returns the decisions."""
	return [
		process(gateway, m if isinstance(m, channels.InboundMessage) else channels.InboundMessage(**m))
		for m in messages
	]


def receive_job(gateway: str, messages: list[dict]) -> None:
	"""Background job form of `receive`, for the webhook. The webhook runs as Guest, so the
	job takes the gateway's service user."""
	from finbyzai.workflow_builder.flow_steps import run_as_problems

	run_as = frappe.db.get_value("Channel Gateway", gateway, "run_as")
	problems = run_as_problems(run_as)
	if problems:
		frappe.log_error(title="Channel Gateway run_as refused at runtime", message=f"{gateway}: {problems[0]}")
		return
	frappe.set_user(run_as)  # nosemgrep: frappe-setuser -- the job runs as the gateway's named service user, never as Administrator
	receive(gateway, messages)


def process(gateway_name: str, inbound: channels.InboundMessage) -> str:
	gateway = frappe.get_doc("Channel Gateway", gateway_name)
	if not gateway.enabled:
		return "gateway_disabled"
	conversation = _conversation(gateway, inbound)
	ctx = Context(gateway, conversation, inbound)
	with ledger.ai_context(channel_conversation=conversation.name):
		decision = "unrouted"
		for step in _steps():
			decision = step(ctx)
			if decision:
				break
	if ctx.message:
		_settle(ctx.message, decision)
	return decision or "unrouted"


def _steps():
	extra = [frappe.get_attr(path) for path in frappe.get_hooks(PIPELINE_HOOK) or []]
	return [step_duplicate, step_identity, step_consent, step_handed_off, step_hours, *extra, step_route]


def _conversation(gateway, inbound):
	name = frappe.db.get_value(CONVERSATION, {"gateway": gateway.name, "room": inbound.room, "status": ("!=", "Closed")})
	if not name:
		frappe.db.get_value("Channel Gateway", gateway.name, "name", for_update=True)  # one creator at a time
		name = frappe.db.get_value(CONVERSATION, {"gateway": gateway.name, "room": inbound.room, "status": ("!=", "Closed")})
	if not name:
		doc = frappe.get_doc({"doctype": CONVERSATION, "gateway": gateway.name, "room": inbound.room, "status": "AI"})
		doc.insert(ignore_permissions=True)
		name = doc.name
	frappe.db.get_value(CONVERSATION, name, "name", for_update=True)  # per-conversation lock until commit
	return frappe.get_doc(CONVERSATION, name)


# --- steps -----------------------------------------------------------------------------


def step_duplicate(ctx: Context) -> str | None:
	key = hashlib.sha256(f"{ctx.gateway.name}:{ctx.inbound.event_id}".encode()).hexdigest()
	if frappe.db.exists(MESSAGE, {"message_key": key}):
		return "duplicate"
	try:
		ctx.message = frappe.get_doc(
			{
				"doctype": MESSAGE,
				"message_key": key,
				"conversation": ctx.conversation.name,
				"direction": "In",
				"status": "Received",
				"sender_id": ctx.inbound.sender_id,
				"sent_at": ctx.inbound.timestamp or now_datetime(),
				"text": ctx.text,
			}
		).insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		return "duplicate"
	ctx.conversation.db_set("last_message_on", now_datetime(), update_modified=False)
	return None


def step_identity(ctx: Context) -> str | None:
	if identity.confirm_in_channel(ctx.gateway.name, ctx.inbound.sender_id, ctx.text):
		return "identity_confirmed"
	if not ctx.conversation.contact:
		found = identity.resolve(ctx.gateway.name, ctx.inbound.sender_id)
		if found:
			ctx.conversation.db_set({"contact_doctype": found[0], "contact": found[1]})
	return None


def step_consent(ctx: Context) -> str | None:
	pairs = outbox.conversation_contacts(ctx.conversation)
	word = consent.keyword(ctx.text)
	if word == "stop":
		consent.record(pairs, consent.ALL, consent.ALL, "DENIED", f"Message {ctx.message.name}")
		return "stopped"
	if word == "start":
		consent.record(pairs, consent.ALL, consent.ALL, "GRANTED", f"Message {ctx.message.name}")
		return "started"
	if not consent.can_send(pairs, ctx.gateway.adapter, consent.UTILITY):
		return "stopped"  # the contact sent STOP earlier: no replies until START
	return None


def step_handed_off(ctx: Context) -> str | None:
	if ctx.conversation.status != "Handed off":
		return None
	handoff.comment_customer_message(ctx.conversation, ctx.text)
	return "handed_off"


def step_hours(ctx: Context) -> str | None:
	is_open, window = hours.status(ctx.gateway)
	mode = ctx.gateway.after_hours_mode or "Away Reply"
	if is_open or mode == "Let AI Answer":
		return None
	if mode == "Away Reply" and ctx.conversation.away_window != window:
		ctx.conversation.db_set("away_window", window)
		outbox.enqueue(
			ctx.conversation.name, ctx.gateway.away_message or _(DEFAULT_AWAY), send_key=f"away:{ctx.conversation.name}:{window}"
		)
		return "away"
	return "closed"


def step_route(ctx: Context) -> str | None:
	gateway, conversation = ctx.gateway, ctx.conversation
	keywords = [k.strip().lower() for k in (gateway.handoff_keywords or "").splitlines() if k.strip()]
	if any(k in ctx.text.lower() for k in keywords):
		return "hand_off" if handoff.hand_off(conversation, _("The customer asked for a person.")) else _run_default(ctx)
	record = _record(conversation)
	payload = {"conversation": conversation.name, "channel": gateway.adapter, "text": ctx.text, "message": ctx.message.name}
	from finbyzai.workflow_builder import events

	if events.signal_business_event("channel.reply", payload, record_doctype=record[0], record_name=record[1])["released"]:
		return "resumed"
	if events.signal_business_event(
		"channel.message", payload, record_doctype=record[0], record_name=record[1], idempotency_key=ctx.message.name
	)["enrolled"]:
		return "automation"
	for rule in sorted(gateway.routing_rules, key=lambda r: r.priority or 0):
		if rule.keyword and rule.keyword.lower() in ctx.text.lower():
			return _apply_rule(ctx, rule.target_type, rule.target)
	return _run_default(ctx)


def _record(conversation) -> tuple[str, str]:
	if conversation.contact_doctype and conversation.contact:
		return conversation.contact_doctype, conversation.contact
	return CONVERSATION, conversation.name


def _run_default(ctx: Context) -> str:
	if ctx.gateway.default_workflow:
		return _apply_rule(ctx, "Workflow", ctx.gateway.default_workflow)
	if ctx.gateway.default_agent:
		return _apply_rule(ctx, "Flow Agent", ctx.gateway.default_agent)
	return "unrouted"


def _apply_rule(ctx: Context, target_type: str, target: str | None) -> str:
	if target_type == "Hand Off":
		return "hand_off" if handoff.hand_off(ctx.conversation, ctx.text[:300]) else "hand_off_failed"
	if target_type == "Workflow" and target:
		from finbyzai.workflow_builder import engine

		doctype, name = _record(ctx.conversation)
		engine.enroll(target, doctype, name, source="CHANNEL", occurrence_key=ctx.message.name)
		return "workflow"
	if target_type == "Flow Agent" and target:
		return run_agent(ctx.gateway, ctx.conversation, ctx.message, target)
	return "unrouted"


# --- the Flow agent --------------------------------------------------------------------


def run_agent(gateway, conversation, message, agent: str) -> str:
	"""Start `agent` on the message in the conversation's session, or queue it behind a run
	that has not ended: two messages never run at once."""
	if _running(conversation.current_run):
		message.db_set({"decision": f"queued:{agent}"})
		return "queued"
	from finbyzai.hub import flow_bridge, knowledge

	run = flow_bridge.start_agent_run(
		agent,
		knowledge.grounded_input(agent, message.text or ""),
		run_as=gateway.run_as,
		reference_doctype=CONVERSATION,
		reference_name=conversation.name,
		on_complete=ON_DONE,
		session=conversation.flow_session or None,
	)
	conversation.db_set({"flow_session": run.session, "current_run": run.name})
	message.db_set("flow_run", run.name)
	return "agent"


def _running(run: str | None) -> bool:
	return bool(run) and frappe.db.get_value("Flow Run", run, "status") in ("Running", "Paused")


def on_agent_done(run) -> None:
	"""Flow calls this when the agent's run ends: send the answer, then start the next queued message."""
	conversation = frappe.get_doc(CONVERSATION, run.reference_name)
	frappe.db.get_value(CONVERSATION, conversation.name, "name", for_update=True)
	if conversation.current_run == run.name:
		conversation.db_set("current_run", None)
	if run.status == "Completed" and (run.output or "").strip():
		outbox.enqueue(conversation.name, run.output.strip(), send_key=f"run:{run.name}")
	elif run.status in ("Failed", "Denied") and conversation.status == "AI":
		handoff.hand_off(conversation, _("The AI run {0} did not finish.").format(run.name))
		return
	_next_queued(conversation)


def _next_queued(conversation) -> None:
	row = frappe.get_all(
		MESSAGE,
		filters={"conversation": conversation.name, "status": "Received", "decision": ("like", "queued:%")},
		fields=["name", "decision"],
		order_by="creation asc",
		limit=1,
	)
	if not row or conversation.status != "AI":
		return
	message = frappe.get_doc(MESSAGE, row[0].name)
	gateway = frappe.get_doc("Channel Gateway", conversation.gateway)
	with ledger.ai_context(channel_conversation=conversation.name):
		_settle(message, run_agent(gateway, conversation, message, row[0].decision.split(":", 1)[1]))


def _settle(message, decision: str | None) -> None:
	decision = decision or "unrouted"
	if decision == "queued":
		return  # stays Received until its turn
	ignored = decision in {"duplicate", "stopped", "closed", "away", "handed_off"}
	message.db_set({"status": "Ignored" if ignored else "Handled", "decision": decision}, update_modified=False)
