"""The built-in adapter of the chat widget. It has no provider: a staff reply is already a
Channel Message, and the widget reads it from the API, so a send only marks it delivered."""

from __future__ import annotations

from finbyzai.hub import channels


class WebWidgetAdapter(channels.Adapter):
	def verify(self, request) -> bool:
		return False  # nothing is posted to this gateway; visitors use the public API

	def normalise(self, request) -> list[channels.InboundMessage]:
		return []

	def send(self, conversation, message) -> channels.SendResult:
		return channels.SendResult(channels.SENT, provider_id=message.name)
