"""AI API Keys, the public API and the widget rules (TASK41814). The model and the flow
server are faked; keys, hashing, origins, limits, narrowing and hand-off are real."""

import json
import time
import types
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from finbyzai.hub import api_keys, ledger
from finbyzai.hub.api import v1
from finbyzai.hub.tests.test_flow_bridge import MODEL, make_model

OWNER = "api-key-owner@example.com"
SERVICE = "api-widget-svc@example.com"
ORIGIN = "https://www.example.com"
FUNCTION = "job_skills_extractor"


def _user(email, roles):
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": email.split("@")[0],
				"send_welcome_email": 0,
				"roles": [{"role": r} for r in roles],
			}
		).insert(ignore_permissions=True)


def body(response) -> str:
	return "".join(part.decode() if isinstance(part, bytes) else part for part in response.response)


class ApiTestCase(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("api_keys_test")
		self.addCleanup(frappe.db.rollback, save_point="api_keys_test")
		self.addCleanup(frappe.set_user, "Administrator")
		self.addCleanup(api_keys.clear_cors_cache)
		_user(OWNER, ["FinByzAI User", "Flow User"])
		_user(SERVICE, ["Flow User"])
		make_model()
		self.agent = self.make_agent("api-test-agent")
		self.other_agent = self.make_agent("api-test-other-agent")
		self.headers = {}
		self.cookies = {}
		self.set_request()

	def make_agent(self, title):
		return frappe.get_doc(
			{"doctype": "Flow Agent", "title": title, "model": MODEL, "instructions": "Test.", "roles": [{"role": "Flow User"}]}
		).insert(ignore_permissions=True)

	def set_request(self):
		request = types.SimpleNamespace(path="/api/method/finbyzai.hub.api.v1.x", cookies=self.cookies, headers=self.headers)
		patches = [
			patch.object(frappe.local, "request", request, create=True),
			patch("frappe.get_request_header", lambda name, default=None: self.headers.get(name, default)),
			patch.object(frappe.local, "request_ip", "10.0.0.1", create=True),
			patch.object(frappe.local, "cookie_manager", MagicMock(), create=True),
		]
		for p in patches:
			p.start()
			self.addCleanup(p.stop)

	def key(self, **values):
		doc = {
			"doctype": "AI API Key",
			"label": values.pop("label", "Test key"),
			"key_type": "Secret",
			"owner_user": OWNER,
			"scope_chat": 1,
			"allowed_agents": [{"agent": self.agent.name}],
			**values,
		}
		doc = frappe.get_doc(doc).insert(ignore_permissions=True)
		return doc, doc.flags.full_key

	def public_key(self, **values):
		values.setdefault("label", "Public key")
		values.setdefault("allowed_origins", ORIGIN)
		return self.key(key_type="Public", **values)

	def call_as(self, header, origin=None):
		self.headers.clear()
		self.headers[api_keys.KEY_HEADER] = header
		if origin:
			self.headers["Origin"] = origin

	def widget(self, key, **profile):
		values = {
			"doctype": "AI Agent Profile",
			"agent": self.agent.name,
			"widget_enabled": 1,
			"widget_key": key.name,
			"widget_run_as": SERVICE,
			"widget_tools": "chatforge/create_chatbot_lead",
			**profile,
		}
		return frappe.get_doc(values).insert(ignore_permissions=True)


class TestKeys(ApiTestCase):
	def test_only_the_hash_of_the_secret_is_stored(self):
		key, full = self.key()
		key_id, secret = full.split(".")
		self.assertEqual(key.key_id, key_id)
		self.assertEqual(key.secret_hash, api_keys.hash_secret(secret))
		self.assertEqual(len(key.secret_hash), 64)
		stored = frappe.get_doc("AI API Key", key.name)
		self.assertNotIn(secret, json.dumps(stored.as_dict(), default=str))
		self.assertFalse(stored.flags.get("full_key"))  # shown once, at creation

	def test_the_key_id_and_hash_cannot_be_changed(self):
		key, _full = self.key()
		key.key_id = "fzs_other"
		with self.assertRaises(frappe.ValidationError):
			key.save()

	def test_a_rotated_secret_replaces_the_old_one(self):
		key, old = self.key()
		new = key.rotate_secret()
		self.assertNotEqual(old, new)
		self.call_as(old)
		with self.assertRaises(frappe.AuthenticationError):
			api_keys.authenticate("chat")
		self.call_as(new)
		self.assertEqual(api_keys.authenticate("chat").key.name, key.name)

	def test_a_manager_cannot_make_or_take_a_key_that_runs_as_someone_else(self):
		manager = "api-key-manager@example.com"
		_user(manager, ["FinByzAI Manager", "Flow User"])
		others, _full = self.key()
		frappe.set_user(manager)
		for owner in ("Administrator", OWNER, "Guest"):
			with self.assertRaises((frappe.PermissionError, frappe.ValidationError)):
				self.key(label=f"for {owner}", owner_user=owner)
		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc("AI API Key", others.name).rotate_secret()
		doc = frappe.get_doc("AI API Key", others.name)
		doc.label = "Renamed"
		with self.assertRaises(frappe.PermissionError):
			doc.save()

		own, _full = self.key(label="own", owner_user=manager)
		self.assertTrue(own.rotate_secret())
		revoked = frappe.get_doc("AI API Key", others.name)
		revoked.enabled = 0
		revoked.save()

	def test_a_manager_cannot_change_other_fields_while_disabling_someone_elses_key(self):
		manager = "api-key-manager-2@example.com"
		_user(manager, ["FinByzAI Manager", "Flow User"])
		others, _full = self.key(label="others-2")
		frappe.set_user(manager)
		doc = frappe.get_doc("AI API Key", others.name)
		doc.enabled = 0
		doc.allowed_origins = "https://evil.example.com"
		with self.assertRaises(frappe.PermissionError):
			doc.save()

	def test_a_manager_cannot_change_allowed_agents_while_disabling_someone_elses_key(self):
		manager = "api-key-manager-3@example.com"
		_user(manager, ["FinByzAI Manager", "Flow User"])
		others, _full = self.key(label="others-3")
		frappe.set_user(manager)
		doc = frappe.get_doc("AI API Key", others.name)
		doc.enabled = 0
		doc.append("allowed_agents", {"agent": self.other_agent.name})
		with self.assertRaises(frappe.PermissionError):
			doc.save()

	def test_a_public_key_has_no_secret_and_one_agent(self):
		key, full = self.public_key()
		self.assertNotIn(".", full)
		self.assertFalse(key.secret_hash)
		with self.assertRaises(frappe.ValidationError):
			self.public_key(allowed_agents=[{"agent": self.agent.name}, {"agent": self.other_agent.name}])
		with self.assertRaises(frappe.ValidationError):
			self.key(key_type="Public", allowed_origins="")
		with self.assertRaises(frappe.ValidationError):
			self.key(key_type="Public", allowed_origins="http://www.example.com")  # not https

	def test_a_public_key_can_only_chat(self):
		key, _full = self.public_key(scope_run_function=1, scope_read_runs=1)
		self.assertEqual((key.scope_chat, key.scope_run_function, key.scope_read_runs), (1, 0, 0))

	def test_origins_must_be_origins(self):
		with self.assertRaises(frappe.ValidationError):
			self.public_key(allowed_origins="https://www.example.com/chat")


class TestNarrowing(ApiTestCase):
	def test_a_key_cannot_list_an_agent_its_owner_cannot_read(self):
		agent = frappe.get_doc(
			{"doctype": "Flow Agent", "title": "api-test-private", "model": MODEL, "instructions": "x", "roles": [{"role": "System Manager"}]}
		).insert(ignore_permissions=True)
		if frappe.has_permission("Flow Agent", "read", agent.name, user=OWNER):
			self.skipTest("this site lets every Flow User read every agent")
		with self.assertRaises(frappe.ValidationError):
			self.key(allowed_agents=[{"agent": agent.name}])

	def test_an_owner_who_loses_access_loses_it_through_the_key(self):
		key, full = self.key()
		self.call_as(full)
		caller = api_keys.authenticate("chat")
		self.assertTrue(api_keys.may_use_agent(caller, self.agent.name))
		with patch("frappe.has_permission", return_value=False):
			self.assertFalse(api_keys.may_use_agent(caller, self.agent.name))

	def test_a_key_limited_to_one_agent_cannot_reach_another(self):
		_key, full = self.key()
		self.call_as(full)
		caller = api_keys.authenticate("chat")
		self.assertTrue(api_keys.may_use_agent(caller, self.agent.name))
		self.assertFalse(api_keys.may_use_agent(caller, self.other_agent.name))
		with self.assertRaises(frappe.PermissionError):
			v1.start_conversation(self.other_agent.name)

	def test_functions_need_the_list_and_the_owners_read_right(self):
		if not frappe.db.exists("AI Function", FUNCTION):
			self.skipTest("no AI Function on this site")
		_key, full = self.key(scope_run_function=1, allowed_functions=[{"function": FUNCTION}])
		self.call_as(full)
		caller = api_keys.authenticate("run_function")
		self.assertTrue(api_keys.may_run_function(caller, FUNCTION))
		self.assertFalse(api_keys.may_run_function(caller, "no-such-function"))


class TestAuthentication(ApiTestCase):
	def test_a_key_cannot_be_owned_by_guest(self):
		with self.assertRaises(frappe.ValidationError):
			self.key(label="guest-owned", owner_user="Guest")

	def test_authenticate_refuses_a_guest_owned_key_as_defence_in_depth(self):
		key, full = self.key()
		frappe.db.set_value("AI API Key", key.name, "owner_user", "Guest", update_modified=False)
		self.call_as(full)
		with self.assertRaises(frappe.AuthenticationError):
			api_keys.authenticate("chat")

	def test_repeated_failed_auth_attempts_are_throttled(self):
		key, full = self.key()
		key_id = full.split(".")[0]
		for _attempt in range(api_keys.AUTH_FAILURE_LIMIT):
			self.call_as(f"{key_id}.wrong")
			with self.assertRaises(frappe.AuthenticationError):
				api_keys.authenticate("chat")
		self.call_as(full)  # even the right secret is refused once the bucket is exhausted
		with self.assertRaises(frappe.TooManyRequestsError):
			api_keys.authenticate("chat")

	def test_a_valid_key_works_and_records_last_use(self):
		key, full = self.key()
		self.call_as(full)
		caller = api_keys.authenticate("chat")
		self.assertEqual(caller.user, OWNER)
		self.assertIsNotNone(frappe.db.get_value("AI API Key", key.name, "last_used"))

	def test_every_bad_key_gets_the_same_error(self):
		key, full = self.key()
		key_id = full.split(".")[0]
		messages = set()
		for header in ("", "garbage", f"{key_id}.wrong", "fzs_unknown.secret", f"{key_id}."):
			self.call_as(header)
			with self.assertRaises(frappe.AuthenticationError) as caught:
				api_keys.authenticate("chat")
			messages.add(str(caught.exception))
		self.assertEqual(len(messages), 1)

	def test_a_revoked_or_expired_key_fails(self):
		key, full = self.key()
		self.call_as(full)
		key.db_set("enabled", 0)
		with self.assertRaises(frappe.AuthenticationError):
			api_keys.authenticate("chat")
		key.db_set({"enabled": 1, "expires_on": add_to_date(now_datetime(), minutes=-1)})
		with self.assertRaises(frappe.AuthenticationError):
			api_keys.authenticate("chat")

	def test_a_disabled_owner_fails(self):
		_key, full = self.key()
		self.call_as(full)
		frappe.db.set_value("User", OWNER, "enabled", 0)
		with self.assertRaises(frappe.AuthenticationError):
			api_keys.authenticate("chat")

	def test_a_scope_that_is_off_is_refused(self):
		_key, full = self.key()
		self.call_as(full)
		with self.assertRaises(frappe.PermissionError):
			api_keys.authenticate("run_function")

	def test_a_secret_key_from_a_browser_is_refused(self):
		_key, full = self.key()
		self.call_as(full, origin=ORIGIN)
		with self.assertRaises(frappe.PermissionError):
			api_keys.authenticate("chat")

	def test_a_public_key_needs_an_allowed_origin(self):
		_key, full = self.public_key()
		self.call_as(full, origin=ORIGIN)
		self.assertTrue(api_keys.authenticate("chat").public)
		self.call_as(full, origin=ORIGIN.upper() + "/")  # case and a slash do not matter
		self.assertTrue(api_keys.authenticate("chat").public)
		for origin in ("https://evil.example.org", "https://www.example.com.evil.org", "http://www.example.com", None):
			self.call_as(full, origin=origin)
			with self.assertRaises(frappe.PermissionError):
				api_keys.authenticate("chat")

	def test_a_public_key_does_not_accept_a_secret_part(self):
		_key, full = self.public_key()
		self.call_as(f"{full}.something", origin=ORIGIN)
		with self.assertRaises(frappe.AuthenticationError):
			api_keys.authenticate("chat")

	def test_the_rate_limit_works(self):
		_key, full = self.key(rate_limit_per_minute=3)
		self.call_as(full)
		for _call in range(3):
			api_keys.authenticate("chat")
		with self.assertRaises(frappe.TooManyRequestsError):
			api_keys.authenticate("chat")


class TestVisitorTokens(ApiTestCase):
	def test_a_signed_token_round_trips(self):
		visitor, token = api_keys.issue_visitor_token("fzp_a")
		self.assertEqual(api_keys.visitor_from_token(token, "fzp_a"), visitor)

	def test_a_tampered_other_key_or_expired_token_fails(self):
		visitor, token = api_keys.issue_visitor_token("fzp_a")
		self.assertIsNone(api_keys.visitor_from_token(token, "fzp_b"))
		self.assertIsNone(api_keys.visitor_from_token(token[:-1] + ("0" if token[-1] != "0" else "1"), "fzp_a"))
		self.assertIsNone(api_keys.visitor_from_token(token.replace(visitor, "someoneelse"), "fzp_a"))
		self.assertIsNone(api_keys.visitor_from_token("", "fzp_a"))
		self.assertIsNone(api_keys.visitor_from_token(None, "fzp_a"))
		with patch.object(time, "time", return_value=time.time() + 40 * 86400):
			self.assertIsNone(api_keys.visitor_from_token(token, "fzp_a"))


class TestChatApi(ApiTestCase):
	def start_run(self, name="RUN-1"):
		return patch(
			"finbyzai.hub.flow_bridge.start_agent_run",
			MagicMock(return_value=types.SimpleNamespace(name=name, session="SESS-1")),
		)

	@contextmanager
	def flow_runs(self, rows):
		"""Flow Run reads answer from `rows` ({run: row}); everything else is the real database."""
		real = frappe.db.get_value

		def get_value(doctype, name=None, fieldname=None, *args, **kwargs):
			if doctype == "Flow Run" and name in rows:
				row = rows[name]
				if isinstance(fieldname, str):
					return row.get(fieldname)
				return frappe._dict({f: row.get(f) for f in fieldname}) if kwargs.get("as_dict") else tuple(row.get(f) for f in fieldname)
			return real(doctype, name, fieldname, *args, **kwargs)

		with patch.object(frappe.db, "get_value", get_value), patch.object(frappe.db, "commit"), patch.object(v1.time, "sleep"):
			yield

	def test_a_secret_key_starts_a_conversation_and_streams_the_answer(self):
		key, full = self.key()
		self.call_as(full)
		conversation = v1.start_conversation(self.agent.name)["conversation"]
		with self.start_run() as start, self.flow_runs({"RUN-1": {"status": "Completed", "output": "Hello there."}}):
			response = v1.send_message(conversation, "hi")
			text = body(response)
		self.assertEqual(response.mimetype, "text/event-stream")
		self.assertIn("event: message\ndata: {\"text\": \"Hello there.\"}", text)
		self.assertTrue(text.rstrip().endswith("event: done\ndata: {}"))
		self.assertEqual(start.call_args.kwargs["run_as"], OWNER)  # a secret key runs as its owner
		self.assertEqual(start.call_args.kwargs["reference_doctype"], "AI API Conversation")

	def test_a_run_that_does_not_finish_gives_pending(self):
		_key, full = self.key()
		self.call_as(full)
		conversation = v1.start_conversation(self.agent.name)["conversation"]
		with self.start_run(), self.flow_runs({"RUN-1": {"status": "Running", "output": ""}}), patch.object(v1, "STREAM_SECONDS", 0):
			text = body(v1.send_message(conversation, "hi"))
		self.assertIn("event: pending", text)

	def test_a_failed_run_does_not_leak_the_error(self):
		_key, full = self.key()
		self.call_as(full)
		conversation = v1.start_conversation(self.agent.name)["conversation"]
		with self.start_run(), self.flow_runs({"RUN-1": {"status": "Failed", "output": "", "error": "secret traceback"}}):
			text = body(v1.send_message(conversation, "hi"))
		self.assertIn("event: error", text)
		self.assertNotIn("traceback", text)

	def test_a_second_message_waits_for_the_first_answer(self):
		_key, full = self.key()
		self.call_as(full)
		conversation = v1.start_conversation(self.agent.name)["conversation"]
		with self.start_run(), self.flow_runs({"RUN-1": {"status": "Running", "output": ""}}):
			v1.send_message(conversation, "first")
			with self.assertRaises(frappe.ValidationError):
				v1.send_message(conversation, "second")

	def test_message_length_is_limited(self):
		_key, full = self.key()
		self.call_as(full)
		conversation = v1.start_conversation(self.agent.name)["conversation"]
		for text in ("", "  ", "x" * (v1.MAX_MESSAGE + 1)):
			with self.assertRaises(frappe.ValidationError):
				v1.send_message(conversation, text)

	def test_a_key_cannot_read_another_keys_conversation(self):
		_first, first_full = self.key(label="first")
		_second, second_full = self.key(label="second")
		self.call_as(first_full)
		conversation = v1.start_conversation(self.agent.name)["conversation"]
		self.call_as(second_full)
		with self.assertRaises(frappe.DoesNotExistError):
			v1.get_conversation(conversation)
		with self.assertRaises(frappe.DoesNotExistError):
			v1.send_message(conversation, "hi")

	def test_get_conversation_lists_the_messages(self):
		_key, full = self.key()
		self.call_as(full)
		conversation = v1.start_conversation(self.agent.name)["conversation"]
		runs = [frappe._dict(input="hi", output="Hello.", status="Completed", creation=now_datetime())]
		with patch.object(v1.frappe, "get_all", side_effect=lambda doctype, *a, **k: runs if doctype == "Flow Run" else []):
			result = v1.get_conversation(conversation)
		self.assertEqual([m["role"] for m in result["messages"]], ["visitor", "agent"])
		self.assertEqual(result["status"], "AI")

	def test_get_run_is_scoped_to_the_keys_own_conversations(self):
		_key, full = self.key(scope_read_runs=1)
		self.call_as(full)
		conversation = v1.start_conversation(self.agent.name)["conversation"]
		row = {"status": "Completed", "output": "Done.", "reference_doctype": "AI API Conversation", "reference_name": conversation}
		with self.flow_runs({"RUN-1": row, "RUN-2": {**row, "reference_name": "nobody"}}):
			self.assertEqual(v1.get_run("RUN-1"), {"status": "Completed", "output": "Done."})
			with self.assertRaises(frappe.DoesNotExistError):
				v1.get_run("RUN-2")

	def test_run_function_logs_with_the_key(self):
		if not frappe.db.exists("AI Function", FUNCTION):
			self.skipTest("no AI Function on this site")
		key, full = self.key(scope_run_function=1, allowed_functions=[{"function": FUNCTION}])
		self.call_as(full)
		seen = {}

		def fake(name, values, **kwargs):
			seen["context"] = ledger.current_context()
			seen["user"] = frappe.session.user
			return {"output": {"ok": 1}}

		with patch("finbyzai.hub.functions.run_function", fake):
			self.assertEqual(v1.run_function(FUNCTION, json.dumps({"a": 1})), {"output": {"ok": 1}})
		self.assertEqual(seen["context"]["api_key"], key.name)
		self.assertEqual(seen["user"], OWNER)
		with self.assertRaises(frappe.PermissionError):
			v1.run_function("not-listed", {})

	def test_run_function_rejects_malformed_json_inputs_cleanly(self):
		"""AI-L4: malformed JSON `inputs` must raise ValidationError, not an unhandled ValueError."""
		if not frappe.db.exists("AI Function", FUNCTION):
			self.skipTest("no AI Function on this site")
		key, full = self.key(scope_run_function=1, allowed_functions=[{"function": FUNCTION}])
		self.call_as(full)
		with self.assertRaises(frappe.ValidationError):
			v1.run_function(FUNCTION, "{not valid json")

	def test_the_ledger_tags_calls_with_engine_api_and_the_key(self):
		key, _full = self.key()
		with ledger.ai_context(api_key=key.name):
			call = ledger.log_call(source="Flow", model="m", engine="finbyzai", input_tokens=1, output_tokens=1)
		self.assertEqual((call.engine, call.api_key), ("api", key.name))
		plain = ledger.log_call(source="Flow", model="m", engine="finbyzai", input_tokens=1, output_tokens=1)
		self.assertEqual((plain.engine, plain.api_key), ("finbyzai", None))


class TestWidget(ApiTestCase):
	def setUp(self):
		super().setUp()
		self.key_doc, self.full = self.public_key()
		self.call_as(self.full, origin=ORIGIN)

	def test_the_agent_needs_the_widget_switched_on_with_this_key(self):
		with self.assertRaises(frappe.PermissionError):
			v1.start_conversation(self.agent.name)  # no profile yet
		self.widget(self.key_doc)
		self.assertIn("conversation", v1.start_conversation(self.agent.name))
		frappe.db.set_value("AI Agent Profile", {"agent": self.agent.name}, "widget_enabled", 0)
		with self.assertRaises(frappe.PermissionError):
			v1.start_conversation(self.agent.name)

	def test_widget_config(self):
		self.widget(self.key_doc, widget_title="Ask us", widget_greeting="Hello!", widget_consent="We keep this chat.")
		config = v1.widget_config(self.agent.name)
		self.assertEqual((config["title"], config["greeting"], config["consent"], config["handoff"]), ("Ask us", "Hello!", "We keep this chat.", False))

	def test_a_visitor_chats_as_the_service_user_and_only_sees_their_own_conversation(self):
		self.widget(self.key_doc)
		first = v1.start_conversation(self.agent.name)
		self.assertTrue(first["visitor_token"])
		frappe.local.cookie_manager.set_cookie.assert_called_once()
		self.headers[api_keys.VISITOR_HEADER] = first["visitor_token"]
		with patch("finbyzai.hub.flow_bridge.start_agent_run", MagicMock(return_value=types.SimpleNamespace(name="RUN-1", session="S"))) as start:
			v1.send_message(first["conversation"], "hello")
		self.assertEqual(start.call_args.kwargs["run_as"], SERVICE)
		# another visitor, and a visitor with no token, cannot open it
		other = v1.start_conversation(self.agent.name) if self.headers.pop(api_keys.VISITOR_HEADER) else None
		self.headers[api_keys.VISITOR_HEADER] = other["visitor_token"]
		with self.assertRaises(frappe.DoesNotExistError):
			v1.get_conversation(first["conversation"])
		self.headers.pop(api_keys.VISITOR_HEADER)
		with self.assertRaises(frappe.DoesNotExistError):
			v1.get_conversation(first["conversation"])

	def test_visitor_and_ip_limits(self):
		self.widget(self.key_doc)
		self.key_doc.db_set({"visitor_limit_per_hour": 2, "ip_limit_per_hour": 100})
		started = v1.start_conversation(self.agent.name)
		self.headers[api_keys.VISITOR_HEADER] = started["visitor_token"]
		with patch("finbyzai.hub.flow_bridge.start_agent_run", MagicMock(return_value=types.SimpleNamespace(name="RUN-1", session="S"))), patch.object(v1.frappe.db, "get_value", wraps=frappe.db.get_value):
			conversation = started["conversation"]
			for _message in range(2):
				frappe.db.set_value("AI API Conversation", conversation, "current_run", None)
				v1.send_message(conversation, "hi")
			frappe.db.set_value("AI API Conversation", conversation, "current_run", None)
			with self.assertRaises(frappe.TooManyRequestsError):
				v1.send_message(conversation, "again")
		self.key_doc.db_set({"visitor_limit_per_hour": 100, "ip_limit_per_hour": 1})

	def test_talk_to_a_person_hands_the_chat_to_staff(self):
		from finbyzai.hub import channels

		gateway = frappe.get_doc(
			{"doctype": "Channel Gateway", "gateway_name": "Widget gateway", "adapter": channels.WEB_WIDGET, "enabled": 1, "run_as": SERVICE, "handoff_target": "ToDo", "handoff_user": "Administrator"}
		).insert(ignore_permissions=True)
		self.widget(self.key_doc, widget_handoff=1, widget_gateway=gateway.name)
		self.assertTrue(v1.widget_config(self.agent.name)["handoff"])
		started = v1.start_conversation(self.agent.name)
		self.headers[api_keys.VISITOR_HEADER] = started["visitor_token"]
		self.assertEqual(v1.handoff(started["conversation"]), {"status": "Handed off"})
		self.assertEqual(v1.handoff(started["conversation"]), {"status": "Handed off"})  # asking twice makes no second ToDo
		conversation = frappe.get_doc("AI API Conversation", started["conversation"])
		channel = frappe.get_doc("Channel Conversation", conversation.channel_conversation)
		self.assertEqual(channel.status, "Handed off")
		self.assertEqual(frappe.db.count("ToDo", {"reference_type": "Channel Conversation", "reference_name": channel.name}), 1)
		# later messages go to the person, not to the agent
		with patch("finbyzai.hub.flow_bridge.start_agent_run") as start:
			text = body(v1.send_message(started["conversation"], "are you there?"))
		start.assert_not_called()
		self.assertIn("event: handoff", text)
		comments = frappe.get_all("Comment", filters={"reference_doctype": "ToDo", "reference_name": channel.handoff_name}, pluck="content")
		self.assertTrue(any("are you there?" in c for c in comments))

	def test_talk_to_a_person_is_refused_when_it_is_off(self):
		self.widget(self.key_doc)
		started = v1.start_conversation(self.agent.name)
		self.headers[api_keys.VISITOR_HEADER] = started["visitor_token"]
		with self.assertRaises(frappe.ValidationError):
			v1.handoff(started["conversation"])

	def test_cors_lists_the_origins_of_enabled_public_keys_only(self):
		other, _full = self.public_key(label="Second", allowed_origins="https://shop.example.org")
		self.assertEqual(set(api_keys.widget_origins()), {ORIGIN, "https://shop.example.org"})
		other.db_set("enabled", 0)
		api_keys.clear_cors_cache()
		self.assertEqual(api_keys.widget_origins(), [ORIGIN])
		api_keys.set_cors()
		self.assertEqual(frappe.local.allow_cors, [ORIGIN])
		frappe.local.request.path = "/api/method/frappe.ping"
		del frappe.local.allow_cors
		api_keys.set_cors()
		self.assertFalse(hasattr(frappe.local, "allow_cors"))


class TestWidgetRules(ApiTestCase):
	def setUp(self):
		super().setUp()
		self.key_doc, _full = self.public_key()

	def test_a_narrow_agent_passes(self):
		self.assertEqual(self.widget(self.key_doc).widget_enabled, 1)

	def test_a_general_tool_is_refused(self):
		for tool in ("read_records", "frappe/update_document", "app/run_sql", "x/delete_record"):
			with self.assertRaises(frappe.ValidationError, msg=tool):
				self.widget(self.key_doc, widget_tools=tool)

	def test_the_agent_may_not_have_tools_off_the_list(self):
		tool = frappe.db.get_value("Flow Tool", {})
		if not tool:
			self.skipTest("no Flow Tool on this site")
		agent = frappe.get_doc("Flow Agent", self.agent.name)
		agent.append("tools", {"tool": tool})
		agent.save(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError):
			self.widget(self.key_doc)  # the list names another tool

	def test_the_visitor_user_must_be_a_named_low_power_user(self):
		for user in ("Administrator", None):
			with self.assertRaises(frappe.ValidationError, msg=str(user)):
				self.widget(self.key_doc, widget_run_as=user)
		_user("api-admin-svc@example.com", ["System Manager"])
		with self.assertRaises(frappe.ValidationError):
			self.widget(self.key_doc, widget_run_as="api-admin-svc@example.com")

	def test_the_key_must_be_a_public_key_for_this_agent(self):
		secret, _full = self.key(label="Secret")
		with self.assertRaises(frappe.ValidationError):
			self.widget(secret)
		wrong, _full = self.public_key(label="Other agent", allowed_agents=[{"agent": self.other_agent.name}])
		with self.assertRaises(frappe.ValidationError):
			self.widget(wrong)

	def test_tools_must_be_listed(self):
		with self.assertRaises(frappe.ValidationError):
			self.widget(self.key_doc, widget_tools="")

	def test_run_as_must_be_an_enabled_user(self):
		disabled = "api-disabled-svc@example.com"
		_user(disabled, ["Flow User"])
		frappe.db.set_value("User", disabled, "enabled", 0)
		with self.assertRaises(frappe.ValidationError):
			self.widget(self.key_doc, widget_run_as=disabled)

	def test_a_manager_cannot_set_run_as_to_a_user_with_roles_they_lack(self):
		manager = "api-widget-manager@example.com"
		_user(manager, ["FinByzAI Manager", "Flow User"])
		powerful = "api-powerful-svc@example.com"
		_user(powerful, ["Flow User", "Sales Manager"])  # a role the manager does not hold
		frappe.set_user(manager)
		with self.assertRaises(frappe.ValidationError):
			self.widget(self.key_doc, widget_run_as=powerful)

	def test_runtime_refuses_a_widget_run_as_user_disabled_after_save(self):
		profile = self.widget(self.key_doc)
		frappe.db.set_value("User", SERVICE, "enabled", 0)
		self.addCleanup(frappe.db.set_value, "User", SERVICE, "enabled", 1)
		caller = api_keys.Caller(key=self.key_doc, user=None, origin=None)
		with self.assertRaises(frappe.PermissionError):
			api_keys.chat_user(caller, profile.agent)
