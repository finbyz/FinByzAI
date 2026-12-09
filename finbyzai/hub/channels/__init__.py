"""Channels core: the contract an engine app's channel adapter fills in (TASK41812).

The hub holds no provider code. An engine app (WhatsApp, Telegram, mail, web chat)
declares an adapter in the hook `finbyzai_channel_adapters`:

	finbyzai_channel_adapters = [{"name": "telegram", "title": "Telegram", "adapter": "my_app.channels.Telegram"}]

and the hub does the rest: one webhook per gateway, duplicate checks, consent, business
hours, hand-off, routing to a Flow agent or a workflow, and an outbox with honest retries.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import frappe
from frappe import _

SENT = "sent"
TRANSIENT = "transient"
AMBIGUOUS = "ambiguous"
PERMANENT = "permanent"
BLOCKED = "blocked"
SEND_STATUSES = (SENT, TRANSIENT, AMBIGUOUS, PERMANENT, BLOCKED)
WEB_WIDGET = "web_widget"  # the chat widget's own adapter, built into the hub

# adapters added at run time, for tests and for apps that build them in code; checked first
_registered: dict[str, type[Adapter]] = {}


@dataclass
class InboundMessage:
	"""One message from the provider, in the hub's shape."""

	event_id: str  # the provider's own id; a repeat of it is a duplicate
	sender_id: str
	room: str  # the chat, thread or phone number a reply goes back to
	text: str = ""
	attachments: list[dict[str, Any]] = field(default_factory=list)
	timestamp: datetime | None = None


@dataclass
class SendResult:
	"""What happened to one send.

	sent: the provider has it. transient: failed before the provider took it, retry later.
	ambiguous: it may have been delivered, never send it again. permanent: it will never
	work (bad number). blocked: the provider or a rule refuses (opt-out, window closed).
	"""

	status: str
	provider_id: str | None = None
	error: str | None = None
	retry_after: int | None = None  # seconds, for transient

	def __post_init__(self):
		if self.status not in SEND_STATUSES:
			raise ValueError(f"SendResult status must be one of {SEND_STATUSES}, not {self.status!r}")


class Adapter:
	"""Base class for a provider adapter. Keep these three methods free of hub logic."""

	def verify(self, request) -> bool:
		"""True when `request` (the Frappe request) really comes from the provider."""
		raise NotImplementedError

	def normalise(self, request) -> list[InboundMessage]:
		"""The messages in `request`. Status callbacks and other events give an empty list."""
		raise NotImplementedError

	def send(self, conversation, message) -> SendResult:
		"""Send the Channel Message `message` into the Channel Conversation `conversation`."""
		raise NotImplementedError


def register_adapter(name: str, adapter: type[Adapter] | None) -> None:
	"""Register (or with None, remove) an adapter class under `name` for this process."""
	if adapter is None:
		_registered.pop(name, None)
	else:
		_registered[name] = adapter


def get_adapter(name: str) -> Adapter:
	"""A new adapter object for the adapter `name`: registered in code, else from an active engine."""
	if name in _registered:
		return _registered[name]()
	if name == WEB_WIDGET:
		from finbyzai.hub.channels.web_widget import WebWidgetAdapter

		return WebWidgetAdapter()
	from finbyzai.hub import engines

	entry = engines.channel_adapters().get(name)
	if not entry:
		frappe.throw(_("No active engine declares the channel adapter {0}.").format(name))
	return frappe.get_attr(entry["adapter"])()
