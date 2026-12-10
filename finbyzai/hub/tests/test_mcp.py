import json
import socket
import tempfile
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import frappe
import httpx
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from finbyzai.hub import mcp, mcp_client, mcp_oauth, skill_import

HOST = "mcp.fake-server.test"
URL = f"https://{HOST}/mcp"
AUTH_HOST = "auth.fake-server.test"
SERVER = "hubtest-mcp"
USER = "hub-mcp-user@example.com"
OTHER = "hub-mcp-other@example.com"
PUBLIC_IP = "93.184.216.34"

WEATHER = {
	"name": "get_weather",
	"description": "Weather for a city.",
	"inputSchema": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
	"annotations": {"readOnlyHint": True},
}
ISSUE = {
	"name": "create_issue",
	"description": "Create an issue.",
	"inputSchema": {"type": "object", "properties": {"title": {"type": "string"}}},
}


class FakeMCP:
	"""An MCP server and OAuth provider behind httpx.MockTransport."""

	def __init__(self, tools=None, sse=False, tokens=None):
		self.tools = tools if tools is not None else [WEATHER, ISSUE]
		self.sse = sse
		self.tokens = tokens  # None: no auth; else the set of accepted bearer tokens
		self.calls = []
		self.issued = 0
		self.token_requests = []

	def transport(self):
		return httpx.MockTransport(self.handle)

	def handle(self, request: httpx.Request) -> httpx.Response:
		path = request.url.path
		if path.startswith("/.well-known/oauth-protected-resource"):
			return httpx.Response(200, json={"resource": URL, "authorization_servers": [f"https://{AUTH_HOST}"]})
		if path.startswith("/.well-known/oauth-authorization-server"):
			return httpx.Response(
				200,
				json={
					"authorization_endpoint": f"https://{AUTH_HOST}/authorize",
					"token_endpoint": f"https://{AUTH_HOST}/token",
					"registration_endpoint": f"https://{AUTH_HOST}/register",
					"code_challenge_methods_supported": ["S256"],
				},
			)
		if path == "/register":
			return httpx.Response(201, json={"client_id": "fake-client"})
		if path == "/token":
			form = parse_qs(request.content.decode())
			self.token_requests.append(form)
			self.issued += 1
			token = f"token-{self.issued}"
			self.tokens.add(token)
			return httpx.Response(200, json={"access_token": token, "refresh_token": f"refresh-{self.issued}", "expires_in": 3600})
		return self.rpc(request)

	def rpc(self, request):
		if self.tokens is not None:
			bearer = request.headers.get("authorization", "").removeprefix("Bearer ")
			if bearer not in self.tokens:
				return httpx.Response(401, headers={"www-authenticate": 'Bearer resource_metadata="x"'})
		message = json.loads(request.content)
		method = message.get("method")
		if "id" not in message:
			return httpx.Response(202)
		if method == "initialize":
			result = {"protocolVersion": "2025-06-18", "serverInfo": {"name": "fake", "version": "1"}, "capabilities": {"tools": {}}}
		elif method == "tools/list":
			result = {"tools": self.tools}
		elif method == "tools/call":
			params = message["params"]
			self.calls.append((params["name"], params["arguments"], request.headers.get("authorization")))
			result = {"content": [{"type": "text", "text": f"called {params['name']} with {json.dumps(params['arguments'])}"}]}
		else:
			return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32601, "message": "no"}})
		reply = {"jsonrpc": "2.0", "id": message["id"], "result": result}
		headers = {"mcp-session-id": "s-1"}
		if self.sse:
			body = f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'method': 'notifications/progress'})}\n\nevent: message\ndata: {json.dumps(reply)}\n\n"
			return httpx.Response(200, text=body, headers={**headers, "content-type": "text/event-stream"})
		return httpx.Response(200, json=reply, headers=headers)


def fake_dns(host, *args, **kwargs):
	return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_IP, 443))]


def ensure_user(email, roles=("FinByzAI User",)):
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": email.split("@")[0], "send_welcome_email": 0, "user_type": "System User", "roles": [{"role": r} for r in roles]}
		).insert(ignore_permissions=True)
	return email


class IsolatedTestCase(IntegrationTestCase):
	"""IntegrationTestCase rolls back once per class; these tests reuse names, so each
	one rolls back to its own savepoint."""

	def setUp(self):
		frappe.db.savepoint("hub_mcp_test")
		self.addCleanup(frappe.db.rollback, save_point="hub_mcp_test")
		self.addCleanup(frappe.set_user, "Administrator")


class MCPTestCase(IsolatedTestCase):
	def setUp(self):
		super().setUp()
		self.stack = ExitStack()
		self.addCleanup(self.stack.close)
		self.stack.enter_context(patch("socket.getaddrinfo", side_effect=fake_dns))
		frappe.db.delete("AI Budget")

	def use(self, server: FakeMCP):
		frappe.local.finbyzai_mcp_transport = server.transport()
		self.addCleanup(lambda: setattr(frappe.local, "finbyzai_mcp_transport", None))
		return server

	def make_server(self, **extra):
		return frappe.get_doc({"doctype": "MCP Server", "title": SERVER, "url": URL, **extra}).insert()


class TestMCPClient(MCPTestCase):
	def test_internal_addresses_are_refused(self):
		self.stack.close()  # real DNS for literal addresses
		for url in ("https://127.0.0.1/mcp", "https://10.0.0.5/mcp", "https://169.254.169.254/latest", "http://example.com/mcp", "file:///etc/passwd"):
			with self.assertRaises(frappe.ValidationError, msg=url):
				mcp_client.check_url(url)

	def test_sync_admin_choices_and_removal(self):
		fake = self.use(FakeMCP())
		self.make_server()
		self.assertEqual(mcp.sync_server(SERVER), {"added": 2, "updated": 0, "removed": 0})
		doc = frappe.get_doc("MCP Server", SERVER)
		rows = {row.tool_name: row for row in doc.tools}
		# read-only tools run without asking; others ask
		self.assertEqual((rows["get_weather"].requires_approval, rows["create_issue"].requires_approval), (0, 1))
		issue_slug = f"finbyzai/{rows['create_issue'].flow_tool}"
		self.assertEqual(frappe.db.get_value("Flow Tool", issue_slug, "requires_confirmation"), 1)
		self.assertEqual(frappe.db.get_value("Flow Tool", f"finbyzai/{rows['get_weather'].flow_tool}", "requires_confirmation"), 0)

		# the admin switches a tool off; a re-sync keeps that
		rows["get_weather"].enabled = 0
		doc.save()
		mcp.sync_server(SERVER)
		doc.reload()
		self.assertEqual({r.tool_name: r.enabled for r in doc.tools}["get_weather"], 0)
		self.assertEqual(frappe.db.get_value("Flow Tool", f"finbyzai/{rows['get_weather'].flow_tool}", "enabled"), 0)

		# the server drops a tool: its row and Flow Tool go
		fake.tools = [WEATHER]
		self.assertEqual(mcp.sync_server(SERVER)["removed"], 1)
		self.assertFalse(frappe.db.exists("Flow Tool", issue_slug))

	def test_flow_tool_call_is_wrapped_and_logged(self):
		fake = self.use(FakeMCP(sse=True))
		self.make_server()
		mcp.sync_server(SERVER)
		name = mcp.flow_tool_name(SERVER, "get_weather")
		from finbyzai.hub import runtime_tools

		tool = getattr(runtime_tools, name)
		self.assertFalse(tool.requires_confirmation)
		self.assertIn("city", tool.parameters["properties"])
		result = tool.func(ctx=SimpleNamespace(session_id="sess-1"), city="Ahmedabad")
		self.assertEqual(result["note"], mcp.UNTRUSTED_NOTE)
		self.assertIn('"city": "Ahmedabad"', result["content"])
		self.assertEqual(fake.calls[0][0], "get_weather")
		log = frappe.get_all("MCP Call", filters={"server": SERVER}, fields=["tool_name", "status", "flow_session"])
		self.assertEqual((log[0].tool_name, log[0].status, log[0].flow_session), ("get_weather", "Success", "sess-1"))
		self.assertTrue(getattr(runtime_tools, mcp.flow_tool_name(SERVER, "create_issue")).requires_confirmation)

	def test_long_names_fit_the_tool_name_limit(self):
		name = mcp.flow_tool_name("A very long server title " * 3, "and_an_even_longer_tool_name_that_goes_on")
		self.assertLessEqual(len(name), 64)
		self.assertRegex(name, r"^[a-z0-9_]+$")

	def test_roles_limit_who_may_call(self):
		self.use(FakeMCP())
		self.make_server(allowed_roles=[{"role": "Accounts Manager"}])
		mcp.sync_server(SERVER)
		ensure_user(USER)
		with self.assertRaises(frappe.PermissionError):
			mcp.call(SERVER, "get_weather", {"city": "X"}, user=USER)
		frappe.set_user("Guest")
		try:
			with self.assertRaises(frappe.PermissionError):
				mcp.require_server_access(SERVER)
		finally:
			frappe.set_user("Administrator")


class TestMCPOAuth(MCPTestCase):
	def sign_in(self, user):
		frappe.set_user(user)
		try:
			url = mcp_oauth.start_login(SERVER)
			params = parse_qs(urlparse(url).query)
			self.assertEqual(params["code_challenge_method"], ["S256"])
			self.assertEqual(params["client_id"], ["fake-client"])
			mcp_oauth.finish_login("code-1", params["state"][0], transport=self.fake.transport())
		finally:
			frappe.set_user("Administrator")

	def test_each_user_has_their_own_token(self):
		self.fake = self.use(FakeMCP(tokens=set()))
		self.make_server(auth_type="OAuth")
		ensure_user(USER)
		ensure_user(OTHER)
		mcp_oauth.discover(SERVER, transport=self.fake.transport())
		doc = frappe.get_doc("MCP Server", SERVER)
		self.assertEqual((doc.oauth_client_id, doc.token_endpoint), ("fake-client", f"https://{AUTH_HOST}/token"))

		self.sign_in(USER)
		# the token exchange carried the PKCE verifier
		self.assertTrue(self.fake.token_requests[0]["code_verifier"][0])
		mcp.sync_server(SERVER, USER)
		self.assertEqual(mcp.call(SERVER, "get_weather", {"city": "Pune"}, user=USER)["is_error"], False)
		self.assertEqual(self.fake.calls[-1][2], "Bearer token-1")

		# another user has not signed in: the Flow tool tells them to
		frappe.set_user(OTHER)
		try:
			result = mcp.call_from_flow({"city": "Pune"}, SimpleNamespace(session_id="s"), server=SERVER, tool="get_weather")
		finally:
			frappe.set_user("Administrator")
		self.assertTrue(result["needs_sign_in"])

		# a sign-in state cannot be used by someone else
		frappe.set_user(USER)
		state = parse_qs(urlparse(mcp_oauth.start_login(SERVER)).query)["state"][0]
		frappe.set_user(OTHER)
		try:
			with self.assertRaises(frappe.PermissionError):
				mcp_oauth.finish_login("code-2", state, transport=self.fake.transport())
		finally:
			frappe.set_user("Administrator")

	def test_refresh_before_expiry(self):
		self.fake = self.use(FakeMCP(tokens=set()))
		self.make_server(auth_type="OAuth")
		ensure_user(USER)
		mcp_oauth.discover(SERVER, transport=self.fake.transport())
		self.sign_in(USER)
		row = frappe.db.get_value("MCP Server Token", {"parent": SERVER, "user": USER}, "name")
		frappe.db.set_value("MCP Server Token", row, "expires_at", add_to_date(now_datetime(), minutes=2))
		frappe.cache.delete_value(mcp_oauth._fresh_key(SERVER, USER))
		token = mcp_oauth.access_token(SERVER, USER, transport=self.fake.transport())
		self.assertEqual(token, "token-2")
		self.assertEqual(self.fake.token_requests[-1]["grant_type"], ["refresh_token"])
		self.assertEqual(self.fake.token_requests[-1]["refresh_token"], ["refresh-1"])
		# a second caller right after reuses it: no new refresh
		frappe.db.set_value("MCP Server Token", row, "expires_at", add_to_date(now_datetime(), minutes=2))
		self.assertEqual(mcp_oauth.access_token(SERVER, USER, transport=self.fake.transport()), "token-2")
		self.assertEqual(len(self.fake.token_requests), 2)


class TestMCPOAuthCallbackPage(IntegrationTestCase):
	def test_the_error_from_the_url_is_escaped(self):
		from frappe.website.serve import get_response_content

		payload = "<img src=x onerror=alert(1)>"
		with patch.object(frappe.local, "form_dict", frappe._dict(error="denied", error_description=payload)):
			html = get_response_content("mcp_oauth_callback")
		self.assertIn("&lt;img src=x onerror=alert(1)&gt;", html)
		self.assertNotIn(payload, html)


class TestMCPWorkflowStep(MCPTestCase):
	def test_step_calls_the_tool_as_run_as_user(self):
		fake = self.use(FakeMCP())
		self.make_server(auth_type="Bearer Token", api_key="server-key")
		fake.tokens = {"server-key"}
		mcp.sync_server(SERVER)
		ensure_user(USER)
		run = SimpleNamespace(name="run-1", record_key="ToDo:x", record_doctype="ToDo", record_name="x")
		record = frappe._dict(name="x", description="Fix the gate")
		node = {"id": "n1", "type": "action.mcp_tool", "config": {"server": SERVER, "tool": "get_weather", "arguments": {"city": "{{ doc.description }}"}, "run_as": USER}}
		result = mcp.execute_mcp_tool(run, SimpleNamespace(occurrence=0), node, record, record, {})
		self.assertEqual(result["handle"], "success")
		self.assertEqual(fake.calls[0][1], {"city": "Fix the gate"})
		self.assertEqual(frappe.db.get_value("MCP Call", {"workflow_run": "run-1"}, "user"), USER)

		# a write tool goes through the effect ledger, so a retry does not call twice
		ledger = SimpleNamespace(result_json=None, save=lambda **kw: None)
		node["config"]["tool"] = "create_issue"
		from finbyzai.workflow_builder import engine

		with patch.object(engine, "_claim_effect", return_value=(ledger, False)) as claim:
			mcp.execute_mcp_tool(run, SimpleNamespace(occurrence=0), node, record, record, {})
		claim.assert_called_once()
		self.assertEqual(ledger.status, "COMPLETED")
		with patch.object(engine, "_claim_effect", return_value=(ledger, True)):
			again = mcp.execute_mcp_tool(run, SimpleNamespace(occurrence=0), node, record, record, {})
		self.assertEqual(again["handle"], "success")
		self.assertEqual([c[0] for c in fake.calls], ["get_weather", "create_issue"])

	def test_step_refuses_administrator(self):
		node = {"id": "n1", "type": "action.mcp_tool", "config": {"server": SERVER, "tool": "t", "run_as": "Administrator"}}
		from finbyzai.workflow_builder.errors import AutomationError

		with self.assertRaises(AutomationError):
			mcp.execute_mcp_tool(SimpleNamespace(name="r", record_key="k"), SimpleNamespace(occurrence=0), node, {}, {}, {})


class TestSkillImport(IsolatedTestCase):
	def test_folder_import_with_warnings(self):
		root = Path(tempfile.mkdtemp())
		(root / "pdf-tips").mkdir()
		(root / "pdf-tips" / "SKILL.md").write_text(
			"---\nname: hubtest-pdf-tips\ndescription: Tips for reading PDFs.\n---\n# PDF tips\nRun `scripts/extract.py` and see [the guide](references/guide.md).\n"
		)
		(root / "broken").mkdir()
		(root / "broken" / "SKILL.md").write_text("# no frontmatter\n")
		report = skill_import.import_folder(root)
		self.assertEqual(report["imported"], ["hubtest-pdf-tips"])
		self.assertEqual(len(report["skipped"]), 1)
		self.assertEqual(len(report["warnings"]), 2)
		skill = frappe.get_doc("Flow Skill", "hubtest-pdf-tips")
		self.assertIn("# PDF tips", skill.instructions)
		self.assertEqual(skill.description, "Tips for reading PDFs.")
		# AI-L7: without overwrite=True, a second import leaves the existing skill alone...
		second = skill_import.import_folder(root)
		self.assertEqual(second["updated"], [])
		self.assertEqual(second["imported"], [])
		self.assertTrue(any("hubtest-pdf-tips" in entry for entry in second["skipped"]))
		# ...and only updates it when overwrite=True is passed explicitly.
		self.assertEqual(skill_import.import_folder(root, overwrite=True)["updated"], ["hubtest-pdf-tips"])

	def test_git_hosts_are_limited(self):
		for url in ("http://github.com/a/b", "https://evil.example.com/a/b", "https://user:pw@github.com/a/b"):
			with self.assertRaises(frappe.ValidationError, msg=url):
				skill_import.import_from_git(url)
