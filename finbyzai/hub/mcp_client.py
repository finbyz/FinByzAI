"""A small synchronous MCP client (Streamable HTTP transport, JSON-RPC 2.0).

Flow has no MCP client, and Frappe workers are synchronous, so this speaks the protocol
over httpx directly: initialize, then tools/list or tools/call in the same session. A
reply may be plain JSON or a server-sent event stream.

Every outbound URL goes through `check_url`, which refuses anything that resolves to an
internal address. Redirects are not followed.
"""

from __future__ import annotations

import ipaddress
import json
import socket
from typing import Any
from urllib.parse import urlparse

import frappe
from frappe import _

PROTOCOL_VERSION = "2025-06-18"
TIMEOUT = 30
MAX_PAGES = 20
CLIENT_INFO = {"name": "FinByzAI", "version": "1.0"}


class MCPError(Exception):
	"""The server answered with a JSON-RPC error, or not in MCP at all."""


class MCPAuthRequired(MCPError):
	"""HTTP 401: the user has to sign in (OAuth) or the key is wrong."""

	def __init__(self, message: str, www_authenticate: str = ""):
		super().__init__(message)
		self.www_authenticate = www_authenticate


def _is_public_ip(ip_str: str) -> bool:
	address = ipaddress.ip_address(ip_str)
	return not (
		address.is_private
		or address.is_loopback
		or address.is_link_local
		or address.is_reserved
		or address.is_multicast
		or address.is_unspecified
	)


def resolve_public_ip(hostname: str, port: int, *, allow_internal: bool = False) -> str:
	try:
		infos = socket.getaddrinfo(hostname, port, proto=socket.IPPROTO_TCP)
	except socket.gaierror:
		frappe.throw(_("Cannot resolve {0}.").format(hostname))
	if not infos:
		frappe.throw(_("Cannot resolve {0}.").format(hostname))
	if allow_internal:
		return infos[0][4][0]
	for info in infos:
		if not _is_public_ip(info[4][0]):
			frappe.throw(_("{0} points to an internal address. Outside servers only.").format(hostname))
	return infos[0][4][0]


def validate_public_url(url: str, *, allow_http: bool = False, allow_internal: bool = False) -> str:
	parsed = urlparse(url or "")
	allowed = ("https", "http") if allow_http else ("https",)
	if parsed.scheme not in allowed or not parsed.hostname:
		frappe.throw(_("Use an https address: {0}").format(url))
	if not allow_internal:
		port = parsed.port or (443 if parsed.scheme == "https" else 80)
		resolve_public_ip(parsed.hostname, port, allow_internal=False)
	return url


def check_url(url: str) -> str:
	"""Refuse URLs that are not http(s) or that resolve to a private, loopback,
	link-local or reserved address. http is allowed only with site config
	`finbyzai_mcp_allow_http` (for a local test server)."""
	return validate_public_url(
		url,
		allow_http=bool(frappe.conf.get("finbyzai_mcp_allow_http")),
		allow_internal=bool(frappe.conf.get("finbyzai_mcp_allow_internal")),
	)


def _pinned_transport(*, allow_internal: bool = False):
	import httpcore
	import httpx

	class _PinnedPublicBackend(httpcore.SyncBackend):
		def connect_tcp(self, host: str, port: int, timeout=None, local_address=None, socket_options=None):
			target = resolve_public_ip(host, port, allow_internal=allow_internal)
			return super().connect_tcp(
				target,
				port,
				timeout=timeout,
				local_address=local_address,
				socket_options=socket_options,
			)

	transport = httpx.HTTPTransport()
	transport._pool._network_backend = _PinnedPublicBackend()
	return transport


def http_client(transport=None, *, timeout: int = TIMEOUT):
	import httpx

	if transport is None:
		transport = _pinned_transport(allow_internal=bool(frappe.conf.get("finbyzai_mcp_allow_internal")))
	return httpx.Client(timeout=timeout, follow_redirects=False, transport=transport)


class MCPClient:
	"""One MCP session. `headers` carry the auth; `transport` is for tests (httpx.MockTransport)."""

	def __init__(self, url: str, headers: dict[str, str] | None = None, *, transport=None):
		self.url = check_url(url)
		self.headers = {
			"Accept": "application/json, text/event-stream",
			"Content-Type": "application/json",
			**(headers or {}),
		}
		self.transport = transport
		self.session_id: str | None = None
		self.server_info: dict[str, Any] = {}
		self._id = 0

	def __enter__(self):
		self._http = http_client(self.transport)
		self.initialize()
		return self

	def __exit__(self, *exc):
		self._http.close()

	# --- protocol -----------------------------------------------------------------

	def initialize(self) -> dict[str, Any]:
		result = self.request(
			"initialize",
			{"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": CLIENT_INFO},
		)
		self.server_info = result.get("serverInfo") or {}
		self.notify("notifications/initialized")
		return result

	def list_tools(self) -> list[dict[str, Any]]:
		tools, cursor = [], None
		for _page in range(MAX_PAGES):
			result = self.request("tools/list", {"cursor": cursor} if cursor else {})
			tools += result.get("tools") or []
			cursor = result.get("nextCursor")
			if not cursor:
				break
		return tools

	def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
		return self.request("tools/call", {"name": name, "arguments": arguments or {}})

	# --- transport ----------------------------------------------------------------

	def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
		self._id += 1
		message = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}
		reply = self._post(message, expect_id=self._id)
		if "error" in reply:
			error = reply["error"] or {}
			raise MCPError(f"{method}: {error.get('message') or error}")
		return reply.get("result") or {}

	def notify(self, method: str) -> None:
		self._post({"jsonrpc": "2.0", "method": method}, expect_id=None)

	def _post(self, message: dict, expect_id: int | None) -> dict[str, Any]:
		headers = dict(self.headers)
		if self.session_id:
			headers["Mcp-Session-Id"] = self.session_id
			headers["MCP-Protocol-Version"] = PROTOCOL_VERSION
		response = self._http.post(self.url, content=json.dumps(message), headers=headers)
		if response.status_code == 401:
			raise MCPAuthRequired(_("The MCP server needs you to sign in."), response.headers.get("www-authenticate", ""))
		if response.status_code >= 400:
			raise MCPError(f"HTTP {response.status_code}: {response.text[:300]}")
		if response.headers.get("mcp-session-id"):
			self.session_id = response.headers["mcp-session-id"]
		if expect_id is None:
			return {}
		content_type = response.headers.get("content-type", "")
		if content_type.startswith("text/event-stream"):
			return _from_events(response.text, expect_id)
		try:
			reply = response.json()
		except ValueError as exc:
			raise MCPError(_("The server did not answer in JSON.")) from exc
		if isinstance(reply, list):  # a batch: pick ours
			reply = next((item for item in reply if item.get("id") == expect_id), {})
		return reply


def _from_events(text: str, expect_id: int) -> dict[str, Any]:
	"""The JSON-RPC reply with our id from a server-sent event stream."""
	for block in text.replace("\r\n", "\n").split("\n\n"):
		data = "\n".join(line[5:].lstrip() for line in block.split("\n") if line.startswith("data:"))
		if not data:
			continue
		try:
			message = json.loads(data)
		except ValueError:
			continue
		if isinstance(message, dict) and message.get("id") == expect_id:
			return message
	raise MCPError(_("The server's event stream had no reply."))
