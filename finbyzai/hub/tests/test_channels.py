"""Channels core (TASK41812), with a fake adapter. No provider code is involved.

Conformance: duplicates ignored, STOP honoured, away reply once per closed window,
hand-off and staff reply relay, an ambiguous send is never repeated."""

import types
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from finbyzai.hub import channels, ledger
from finbyzai.hub.channels import consent, handoff, hours, identity, outbox, pipeline

SERVICE = "channel-svc@example.com"
STAFF = "channel-staff@example.com"
ADAPTER = "fake"


class FakeAdapter(channels.Adapter):
	"""Records what it is asked to send; `results` is the queue of answers, then Sent."""

	sent: list = []
	results: list = []
	verified = True

	def verify(self, request):
		return FakeAdapter.verified

	def normalise(self, request):
		return [channels.InboundMessage(event_id="e1", sender_id="p1", room="room1", text="hello")]

	def send(self, conversation, message):
		FakeAdapter.sent.append(message.text)
		if FakeAdapter.results:
			result = FakeAdapter.results.pop(0)
			if isinstance(result, Exception):
				raise result
			return result
		return channels.SendResult(channels.SENT, provider_id=f"prov-{len(FakeAdapter.sent)}")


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


class ChannelTestCase(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("channels_test")
		self.addCleanup(frappe.db.rollback, save_point="channels_test")
		self.addCleanup(frappe.set_user, "Administrator")
		FakeAdapter.sent, FakeAdapter.results, FakeAdapter.verified = [], [], True
		channels.register_adapter(ADAPTER, FakeAdapter)
		self.addCleanup(channels.register_adapter, ADAPTER, None)
		_user(SERVICE, ["FinByzAI User", "Sales User"])
		_user(STAFF, ["System Manager"])
		enqueue = patch("frappe.enqueue", MagicMock())
		enqueue.start()
		self.addCleanup(enqueue.stop)
		self.gateway = self.make_gateway()
		self.counter = 0

	def make_gateway(self, **values):
		doc = {
			"doctype": "Channel Gateway",
			"gateway_name": values.pop("gateway_name", "Test gateway"),
			"adapter": ADAPTER,
			"enabled": 1,
			"run_as": SERVICE,
			"handoff_target": "ToDo",
			"handoff_user": STAFF,
			"handoff_keywords": "human\nperson",
			**values,
		}
		return frappe.get_doc(doc).insert(ignore_permissions=True)

	def inbound(self, text, *, event_id=None, room="room1", sender="p1", gateway=None):
		self.counter += 1
		message = channels.InboundMessage(
			event_id=event_id or f"evt-{self.counter}", sender_id=sender, room=room, text=text
		)
		return pipeline.process((gateway or self.gateway).name, message)

	def conversation(self, room="room1", gateway=None):
		return frappe.get_doc(
			"Channel Conversation", {"gateway": (gateway or self.gateway).name, "room": room}
		)

	def outbox_rows(self, conversation=None):
		filters = {"conversation": conversation.name} if conversation else {}
		return frappe.get_all("Channel Outbox", filters=filters, fields=["name", "status", "send_key"], order_by="creation")


class TestContract(ChannelTestCase):
	def test_send_result_rejects_unknown_status(self):
		with self.assertRaises(ValueError):
			channels.SendResult("maybe")

	def test_base_adapter_methods_must_be_filled_in(self):
		with self.assertRaises(NotImplementedError):
			channels.Adapter().verify(None)

	def test_unknown_adapter_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			channels.get_adapter("no-such-adapter")

	def test_gateway_needs_a_named_service_user(self):
		with self.assertRaises(frappe.ValidationError):
			self.make_gateway(gateway_name="Bad", run_as="Administrator")
		with self.assertRaises(frappe.ValidationError):
			self.make_gateway(gateway_name="Bad2", run_as=STAFF)  # System Manager

	def test_gateway_run_as_must_be_an_enabled_user(self):
		disabled = "channel-disabled-svc@example.com"
		_user(disabled, ["FinByzAI User"])
		frappe.db.set_value("User", disabled, "enabled", 0)
		with self.assertRaises(frappe.ValidationError):
			self.make_gateway(gateway_name="Bad3", run_as=disabled)

	def test_a_manager_cannot_set_gateway_run_as_to_a_user_with_roles_they_lack(self):
		manager = "channel-gateway-manager@example.com"
		_user(manager, ["FinByzAI Manager"])
		powerful = "channel-powerful-svc@example.com"
		_user(powerful, ["FinByzAI User", "Sales Manager"])  # a role the manager does not hold
		frappe.set_user(manager)
		with self.assertRaises(frappe.ValidationError):
			self.make_gateway(gateway_name="Bad4", run_as=powerful)

	def test_runtime_refuses_a_gateway_run_as_user_disabled_after_save(self):
		from finbyzai.hub.channels import pipeline

		frappe.db.set_value("User", SERVICE, "enabled", 0)
		self.addCleanup(frappe.db.set_value, "User", SERVICE, "enabled", 1)
		with patch.object(frappe, "set_user") as mock_set_user, patch.object(frappe, "log_error") as mock_log:
			pipeline.receive_job(self.gateway.name, [])
			mock_set_user.assert_not_called()
			mock_log.assert_called_once()

	def test_webhook_verifies_then_queues_normalised_messages(self):
		from finbyzai.hub.channels import api

		FakeAdapter.verified = False
		with self.assertRaises(frappe.AuthenticationError):
			api.webhook(self.gateway.name)
		FakeAdapter.verified = True
		with patch.object(frappe.local, "request", object(), create=True):
			self.assertEqual(api.webhook(self.gateway.name), "ok")
		call = frappe.enqueue.call_args
		self.assertEqual(call.args[0], "finbyzai.hub.channels.pipeline.receive_job")
		self.assertEqual(call.kwargs["messages"][0]["event_id"], "e1")


class TestDuplicates(ChannelTestCase):
	def test_a_repeated_webhook_is_ignored(self):
		self.assertEqual(self.inbound("hi", event_id="same"), "unrouted")
		self.assertEqual(self.inbound("hi", event_id="same"), "duplicate")
		conversation = self.conversation()
		self.assertEqual(frappe.db.count("Channel Message", {"conversation": conversation.name, "direction": "In"}), 1)

	def test_the_same_event_id_on_another_gateway_is_not_a_duplicate(self):
		other = self.make_gateway(gateway_name="Other gateway")
		self.assertEqual(self.inbound("hi", event_id="same"), "unrouted")
		self.assertEqual(self.inbound("hi", event_id="same", gateway=other), "unrouted")

	def test_one_conversation_per_room(self):
		self.inbound("one")
		self.inbound("two")
		self.assertEqual(frappe.db.count("Channel Conversation", {"gateway": self.gateway.name}), 1)


class TestConsent(ChannelTestCase):
	def test_stop_is_honoured_until_start(self):
		self.assertEqual(self.inbound("STOP"), "stopped")
		conversation = self.conversation()
		pairs = outbox.conversation_contacts(conversation)
		self.assertFalse(consent.can_send(pairs, ADAPTER, consent.UTILITY))
		self.assertEqual(self.inbound("anything else"), "stopped")
		self.assertEqual(self.outbox_rows(conversation), [])  # no reply to STOP
		self.assertEqual(self.inbound("start"), "started")
		self.assertTrue(consent.can_send(pairs, ADAPTER, consent.UTILITY))

	def test_a_queued_send_is_checked_again_when_it_is_sent(self):
		self.inbound("hello")
		conversation = self.conversation()
		name = outbox.enqueue(conversation.name, "your order", dispatch=False)
		consent.record(outbox.conversation_contacts(conversation), consent.ALL, consent.ALL, "DENIED", "test")
		self.assertEqual(outbox.send(name), "Blocked")
		self.assertEqual(FakeAdapter.sent, [])

	def test_marketing_needs_opt_in_and_utility_does_not(self):
		pair = ("Channel Conversation", self.make_conversation().name)
		self.assertTrue(consent.can_send(pair, ADAPTER, consent.UTILITY))
		self.assertFalse(consent.can_send(pair, ADAPTER, consent.MARKETING))
		consent.record(pair, ADAPTER, consent.MARKETING, "GRANTED", "form")
		self.assertTrue(consent.can_send(pair, ADAPTER, consent.MARKETING))
		consent.record(pair, ADAPTER, consent.MARKETING, "REVOKED", "link")
		self.assertFalse(consent.can_send(pair, ADAPTER, consent.MARKETING))

	def test_an_expired_grant_does_not_count(self):
		pair = ("Channel Conversation", self.make_conversation().name)
		name = consent.record(pair, ADAPTER, consent.MARKETING, "GRANTED", "form")
		frappe.db.set_value("Automation Consent Record", name, "expires_at", add_to_date(now_datetime(), days=-1))
		self.assertFalse(consent.can_send(pair, ADAPTER, consent.MARKETING))

	def make_conversation(self):
		self.inbound("hello", room="consent-room")
		return self.conversation("consent-room")

	def test_keywords(self):
		self.assertEqual(consent.keyword(" Stop. "), "stop")
		self.assertEqual(consent.keyword("START"), "start")
		self.assertIsNone(consent.keyword("please stop calling me"))


class TestBusinessHours(ChannelTestCase):
	def test_open_window_and_the_window_name(self):
		gateway = self.make_gateway(gateway_name="Hours", open_from="09:00:00", open_to="18:00:00", working_days="Mon,Tue,Wed,Thu,Fri")
		monday = datetime(2026, 12, 7, 10, 0)  # a Monday
		self.assertEqual(hours.status(gateway, monday), (True, None))
		self.assertEqual(hours.status(gateway, datetime(2026, 12, 7, 19, 0)), (False, "closed:2026-12-07"))
		# the early morning belongs to the evening before, so the night is one window
		self.assertEqual(hours.status(gateway, datetime(2026, 12, 8, 6, 0)), (False, "closed:2026-12-07"))
		self.assertEqual(hours.status(gateway, datetime(2026, 12, 6, 12, 0)), (False, "off:2026-12-06"))  # Sunday

	def test_a_window_that_passes_midnight(self):
		gateway = self.make_gateway(gateway_name="Night", open_from="22:00:00", open_to="06:00:00")
		self.assertTrue(hours.status(gateway, datetime(2026, 12, 7, 23, 30))[0])
		self.assertTrue(hours.status(gateway, datetime(2026, 12, 8, 5, 30))[0])
		self.assertEqual(hours.status(gateway, datetime(2026, 12, 8, 12, 0)), (False, "closed:2026-12-08"))

	def test_a_holiday_is_closed(self):
		if not frappe.db.exists("DocType", "Holiday List"):
			self.skipTest("ERPNext Holiday List is not installed")
		holiday = frappe.get_doc(
			{
				"doctype": "Holiday List",
				"holiday_list_name": "Channel test list",
				"from_date": "2026-12-01",
				"to_date": "2026-12-31",
				"holidays": [{"holiday_date": "2026-12-09", "description": "Test day"}],
			}
		).insert(ignore_permissions=True)
		gateway = self.make_gateway(gateway_name="Holiday", holiday_list=holiday.name)
		self.assertEqual(hours.status(gateway, datetime(2026, 12, 9, 10, 0)), (False, "holiday:2026-12-09"))
		self.assertTrue(hours.status(gateway, datetime(2026, 12, 10, 10, 0))[0])

	def test_the_away_reply_goes_once_per_closed_window(self):
		window = ["closed:2026-12-07"]
		with patch.object(hours, "status", side_effect=lambda gateway, at=None: (False, window[0])):
			self.assertEqual(self.inbound("anyone there?"), "away")
			self.assertEqual(self.inbound("hello?"), "closed")
			conversation = self.conversation()
			self.assertEqual(len(self.outbox_rows(conversation)), 1)
			window[0] = "closed:2026-12-08"  # the next night
			self.assertEqual(self.inbound("again"), "away")
			self.assertEqual(len(self.outbox_rows(conversation)), 2)

	def test_let_ai_answer_goes_on_after_hours(self):
		gateway = self.make_gateway(gateway_name="Always", after_hours_mode="Let AI Answer")
		with patch.object(hours, "status", return_value=(False, "closed:x")):
			self.assertEqual(self.inbound("hi", gateway=gateway), "unrouted")

	def test_silent_mode_sends_nothing(self):
		gateway = self.make_gateway(gateway_name="Quiet", after_hours_mode="Silent")
		with patch.object(hours, "status", return_value=(False, "closed:x")):
			self.assertEqual(self.inbound("hi", gateway=gateway), "closed")
		self.assertEqual(self.outbox_rows(), [])


class TestHandOff(ChannelTestCase):
	def hand_off(self):
		self.assertEqual(self.inbound("I want a human please"), "hand_off")
		conversation = self.conversation()
		self.assertEqual(conversation.status, "Handed off")
		return conversation

	def test_hand_off_creates_the_todo_and_later_messages_become_comments(self):
		conversation = self.hand_off()
		self.assertEqual(conversation.handoff_doctype, "ToDo")
		self.assertEqual(self.inbound("are you there?"), "handed_off")
		comments = frappe.get_all(
			"Comment", filters={"reference_doctype": "ToDo", "reference_name": conversation.handoff_name}, pluck="content"
		)
		self.assertTrue(any("are you there?" in c for c in comments))
		self.assertEqual(self.outbox_rows(conversation), [])  # the AI said nothing

	def test_a_staff_reply_goes_out_once(self):
		conversation = self.hand_off()
		self.inbound("still waiting")
		frappe.set_user(STAFF)
		todo = frappe.get_doc("ToDo", conversation.handoff_name)
		comment = todo.add_comment("Comment", "We are on it.")
		frappe.set_user("Administrator")
		rows = self.outbox_rows(conversation)
		self.assertEqual(len(rows), 1)
		handoff.relay_staff_comment(comment)  # a second delivery of the same comment
		self.assertEqual(len(self.outbox_rows(conversation)), 1)
		self.assertEqual(outbox.send(rows[0].name), "Sent")
		self.assertEqual(FakeAdapter.sent, ["We are on it."])

	def test_the_customers_own_comment_and_the_service_user_are_not_relayed(self):
		conversation = self.hand_off()
		self.inbound("hello again")  # becomes a comment, written by the pipeline
		self.assertEqual(self.outbox_rows(conversation), [])
		frappe.set_user(SERVICE)
		comment = frappe.get_doc("ToDo", conversation.handoff_name).add_comment("Comment", "from the service user")
		frappe.set_user("Administrator")
		self.assertEqual(self.outbox_rows(conversation), [])

	def test_release_to_ai_returns_the_conversation(self):
		conversation = self.hand_off()
		conversation.release_to_ai()
		self.assertEqual(self.conversation().status, "AI")
		self.assertEqual(self.inbound("thanks, one more thing"), "unrouted")  # no longer a comment

	def test_a_failed_hand_off_never_raises(self):
		self.gateway.db_set("handoff_user", None)
		self.gateway.db_set("handoff_target", "Issue")
		with patch.object(handoff, "_create", side_effect=RuntimeError("boom")):
			self.inbound("hello")
			conversation = self.conversation()
			self.assertIsNone(handoff.hand_off(conversation, "x"))
		self.assertEqual(self.conversation().status, "AI")

	def test_issue_and_lead_targets(self):
		for target, doctype in (("Issue", "Issue"), ("Lead", "Lead")):
			gateway = self.make_gateway(gateway_name=f"Target {target}", handoff_target=target)
			self.assertEqual(self.inbound("I need a person", gateway=gateway, room=f"room-{target}"), "hand_off")
			self.assertEqual(self.conversation(f"room-{target}", gateway).handoff_doctype, doctype)


class TestOutbox(ChannelTestCase):
	def queued(self, text="hello customer"):
		self.inbound("hi")
		self.conversation_doc = self.conversation()
		return outbox.enqueue(self.conversation_doc.name, text, dispatch=False)

	def status(self, name):
		return frappe.db.get_value("Channel Outbox", name, "status")

	def test_sent(self):
		name = self.queued()
		self.assertEqual(outbox.send(name), "Sent")
		self.assertEqual(frappe.db.get_value("Channel Outbox", name, "provider_id"), "prov-1")
		self.assertEqual(outbox.send(name), "Sent")  # a second call sends nothing
		self.assertEqual(FakeAdapter.sent, ["hello customer"])

	def test_an_ambiguous_send_is_never_repeated(self):
		FakeAdapter.results = [channels.SendResult(channels.AMBIGUOUS, error="timeout after the request")]
		name = self.queued()
		self.assertEqual(outbox.send(name), "Ambiguous")
		self.assertEqual(outbox.send(name), "Ambiguous")
		outbox.process_due()
		self.assertEqual(self.status(name), "Ambiguous")
		self.assertEqual(len(FakeAdapter.sent), 1)

	def test_an_adapter_that_raises_counts_as_ambiguous(self):
		FakeAdapter.results = [RuntimeError("connection reset")]
		name = self.queued()
		self.assertEqual(outbox.send(name), "Ambiguous")
		self.assertEqual(outbox.send(name), "Ambiguous")
		self.assertEqual(len(FakeAdapter.sent), 1)

	def test_a_transient_failure_retries_later_with_backoff(self):
		FakeAdapter.results = [channels.SendResult(channels.TRANSIENT, error="503"), channels.SendResult(channels.TRANSIENT, error="503")]
		name = self.queued()
		self.assertEqual(outbox.send(name), "Retry")
		first = frappe.db.get_value("Channel Outbox", name, "next_try")
		self.assertEqual(outbox.send(name), "Retry")  # not due yet: nothing is sent
		self.assertEqual(len(FakeAdapter.sent), 1)
		frappe.db.set_value("Channel Outbox", name, "next_try", add_to_date(now_datetime(), seconds=-1))
		self.assertEqual(outbox.send(name), "Retry")  # second failure, longer wait
		second = frappe.db.get_value("Channel Outbox", name, "next_try")
		self.assertGreater(second - now_datetime(), first - now_datetime())
		frappe.db.set_value("Channel Outbox", name, "next_try", add_to_date(now_datetime(), seconds=-1))
		self.assertEqual(outbox.send(name), "Sent")
		self.assertEqual(frappe.db.get_value("Channel Outbox", name, "attempts"), 3)

	def test_too_many_transient_failures_end_in_failed(self):
		FakeAdapter.results = [channels.SendResult(channels.TRANSIENT)] * outbox.MAX_ATTEMPTS
		name = self.queued()
		for _try in range(outbox.MAX_ATTEMPTS):
			frappe.db.set_value("Channel Outbox", name, "next_try", add_to_date(now_datetime(), seconds=-1))
			outbox.send(name)
		self.assertEqual(self.status(name), "Failed")

	def test_permanent_and_blocked_stop(self):
		FakeAdapter.results = [channels.SendResult(channels.PERMANENT, error="no such number"), channels.SendResult(channels.BLOCKED, error="opted out at provider")]
		first = self.queued("one")
		second = outbox.enqueue(self.conversation_doc.name, "two", dispatch=False)
		self.assertEqual(outbox.send(first), "Failed")
		self.assertEqual(outbox.send(second), "Blocked")

	def test_the_same_send_key_queues_once(self):
		self.inbound("hi")
		conversation = self.conversation()
		one = outbox.enqueue(conversation.name, "a", send_key="k1", dispatch=False)
		two = outbox.enqueue(conversation.name, "a", send_key="k1", dispatch=False)
		self.assertEqual(one, two)
		self.assertEqual(len(self.outbox_rows(conversation)), 1)

	def test_a_row_stuck_in_sending_becomes_ambiguous(self):
		name = self.queued()
		frappe.db.set_value("Channel Outbox", name, "status", "Sending")
		frappe.db.set_value("Channel Outbox", name, "modified", add_to_date(now_datetime(), minutes=-30), update_modified=False)
		self.assertEqual(outbox.recover(), 1)
		self.assertEqual(self.status(name), "Ambiguous")

	def test_a_failed_run_withdraws_its_queued_rows(self):
		self.inbound("hi")
		conversation = self.conversation()
		mine = outbox.enqueue(conversation.name, "a", flow_run="RUN-1", dispatch=False)
		other = outbox.enqueue(conversation.name, "b", flow_run="RUN-2", dispatch=False)
		outbox.on_flow_run_update(types.SimpleNamespace(name="RUN-1", status="Failed"))
		self.assertEqual(self.status(mine), "Cancelled")
		self.assertEqual(self.status(other), "Queued")
		outbox.on_flow_run_update(types.SimpleNamespace(name="RUN-2", status="Completed"))
		self.assertEqual(self.status(other), "Queued")

	def test_the_row_keeps_references_not_the_recipient(self):
		name = self.queued()
		row = frappe.get_doc("Channel Outbox", name)
		self.assertTrue(row.conversation and row.message)
		self.assertFalse(any(f.fieldname in ("phone", "mobile_no", "recipient") for f in row.meta.fields))

	def test_a_switched_off_gateway_blocks(self):
		name = self.queued()
		self.gateway.db_set("enabled", 0)
		self.assertEqual(outbox.send(name), "Blocked")

	def test_process_due_does_not_enqueue_a_retry_row_before_its_next_try(self):
		"""AI-L8: a Retry row with a future next_try must not be re-enqueued every minute."""
		FakeAdapter.results = [channels.SendResult(channels.TRANSIENT, error="503")]
		name = self.queued()
		self.assertEqual(outbox.send(name), "Retry")
		frappe.db.set_value("Channel Outbox", name, "modified", add_to_date(now_datetime(), minutes=-5), update_modified=False)
		# next_try is in the future (set by the transient-failure backoff above).
		with patch("frappe.enqueue") as enqueue:
			outbox.process_due()
			self.assertFalse(any(call.kwargs.get("name") == name for call in enqueue.call_args_list))

	def test_process_due_enqueues_with_a_deduplicating_job_id(self):
		"""AI-L8: re-enqueuing a due row every minute must not pile up duplicate jobs."""
		name = self.queued()
		frappe.db.set_value("Channel Outbox", name, "modified", add_to_date(now_datetime(), minutes=-5), update_modified=False)
		with patch("frappe.enqueue") as enqueue:
			outbox.process_due()
			matching = [call for call in enqueue.call_args_list if call.kwargs.get("name") == name]
			self.assertEqual(len(matching), 1)
			self.assertEqual(matching[0].kwargs.get("job_id"), f"finbyzai_outbox::{name}")
			self.assertTrue(matching[0].kwargs.get("deduplicate"))


class TestRouting(ChannelTestCase):
	def run_obj(self, name="RUN-A", status="Completed", output="The answer.", conversation=None):
		return types.SimpleNamespace(name=name, status=status, output=output, reference_name=conversation, session="SESS-1")

	def test_the_agent_runs_in_the_conversations_session_as_the_service_user(self):
		self.gateway.db_set("default_agent", "Some Agent")
		start = MagicMock(return_value=types.SimpleNamespace(name="RUN-A", session="SESS-1"))
		with patch("finbyzai.hub.flow_bridge.start_agent_run", start), patch("finbyzai.hub.knowledge.grounded_input", lambda agent, text: f"G:{text}"):
			self.assertEqual(self.inbound("what are your prices?"), "agent")
		call = start.call_args
		self.assertEqual(call.args, ("Some Agent", "G:what are your prices?"))
		self.assertEqual(call.kwargs["run_as"], SERVICE)
		self.assertIsNone(call.kwargs["session"])
		self.assertEqual(self.conversation().flow_session, "SESS-1")

	def test_two_messages_do_not_run_at_once(self):
		self.gateway.db_set("default_agent", "Some Agent")
		runs = iter(["RUN-A", "RUN-B"])
		start = MagicMock(side_effect=lambda *a, **k: types.SimpleNamespace(name=next(runs), session="SESS-1"))
		with patch("finbyzai.hub.flow_bridge.start_agent_run", start), patch("finbyzai.hub.knowledge.grounded_input", lambda agent, text: text), patch.object(pipeline, "_running", lambda run: run == "RUN-A"):
			self.assertEqual(self.inbound("first"), "agent")
			self.assertEqual(self.inbound("second"), "queued")
			self.assertEqual(start.call_count, 1)
			conversation = self.conversation()
			pipeline.on_agent_done(self.run_obj("RUN-A", conversation=conversation.name))
		self.assertEqual(start.call_count, 2)  # the queued message started when the first run ended
		self.assertEqual(start.call_args.args[1], "second")
		self.assertEqual(start.call_args.kwargs["session"], "SESS-1")
		rows = self.outbox_rows(conversation)
		self.assertEqual([r.send_key for r in rows], ["run:RUN-A"])

	def test_the_answer_is_queued_to_the_customer(self):
		self.inbound("hello")
		conversation = self.conversation()
		pipeline.on_agent_done(self.run_obj(conversation=conversation.name))
		(row,) = self.outbox_rows(conversation)
		self.assertEqual(outbox.send(row.name), "Sent")
		self.assertEqual(FakeAdapter.sent, ["The answer."])

	def test_a_failed_run_hands_the_conversation_to_a_person(self):
		self.inbound("hello")
		conversation = self.conversation()
		pipeline.on_agent_done(self.run_obj(status="Failed", output="", conversation=conversation.name))
		self.assertEqual(self.conversation().status, "Handed off")

	def test_routing_rules_pick_by_keyword_in_priority_order(self):
		self.gateway.append("routing_rules", {"priority": 2, "keyword": "invoice", "target_type": "Flow Agent", "target": "Billing Agent"})
		self.gateway.append("routing_rules", {"priority": 1, "keyword": "invoice", "target_type": "Hand Off"})
		self.gateway.save()
		self.assertEqual(self.inbound("where is my invoice"), "hand_off")

	def test_a_waiting_workflow_takes_the_reply_first(self):
		self.gateway.db_set("default_agent", "Some Agent")
		signal = MagicMock(return_value={"released": 1, "enrolled": []})
		with patch("finbyzai.workflow_builder.events.signal_business_event", signal):
			self.assertEqual(self.inbound("yes, tomorrow works"), "resumed")
		self.assertEqual(signal.call_count, 1)
		self.assertEqual(signal.call_args.args[0], "channel.reply")

	def test_an_agent_automation_on_channel_message_takes_it(self):
		def signal(topic, payload, **kwargs):
			return {"released": 0, "enrolled": ["RUN"] if topic == "channel.message" else []}

		with patch("finbyzai.workflow_builder.events.signal_business_event", signal):
			self.assertEqual(self.inbound("hello"), "automation")

	def test_a_message_goes_to_the_verified_contact(self):
		lead = frappe.get_doc({"doctype": "Lead", "first_name": "Channel Lead"}).insert(ignore_permissions=True)
		frappe.get_doc({"doctype": "Channel Identity Link", "gateway": self.gateway.name, "provider_id": "p1", "link_doctype": "Lead", "link_name": lead.name, "status": "Verified"}).insert(ignore_permissions=True)
		signal = MagicMock(return_value={"released": 0, "enrolled": []})
		with patch("finbyzai.workflow_builder.events.signal_business_event", signal):
			self.inbound("hello")
		self.assertEqual(signal.call_args.kwargs["record_doctype"], "Lead")
		self.assertEqual(signal.call_args.kwargs["record_name"], lead.name)

	def test_a_pipeline_step_from_an_app_runs_before_routing(self):
		with patch("frappe.get_hooks", lambda name=None, *a, **k: ["finbyzai.hub.tests.test_channels.app_step"] if name == pipeline.PIPELINE_HOOK else []):
			self.assertEqual(self.inbound("spam spam"), "blocked_by_app")
			self.assertEqual(self.inbound("fine"), "unrouted")


def app_step(ctx):
	return "blocked_by_app" if "spam" in ctx.text else None


class TestIdentity(ChannelTestCase):
	def test_a_pending_link_never_resolves(self):
		lead = frappe.get_doc({"doctype": "Lead", "first_name": "Pending Lead"}).insert(ignore_permissions=True)
		frappe.get_doc({"doctype": "Channel Identity Link", "gateway": self.gateway.name, "provider_id": "p9", "link_doctype": "Lead", "link_name": lead.name}).insert(ignore_permissions=True)
		self.assertIsNone(identity.resolve(self.gateway.name, "p9"))

	def test_a_staff_link_needs_both_proofs(self):
		token = identity.start_staff_link(self.gateway.name, "staff-p", STAFF)
		link = frappe.get_all("Channel Identity Link", filters={"provider_id": "staff-p"}, pluck="name")[0]
		self.assertNotEqual(frappe.db.get_value("Channel Identity Link", link, "token_hash"), token)  # only the hash is kept
		self.assertFalse(identity.confirm_in_channel(self.gateway.name, "staff-p", "CONFIRM"))  # no first proof yet
		self.assertIsNone(identity.resolve(self.gateway.name, "staff-p"))
		frappe.set_user(SERVICE)
		with self.assertRaises(frappe.PermissionError):
			identity.open_staff_link(token)  # another user
		frappe.set_user(STAFF)
		identity.open_staff_link(token)
		frappe.set_user("Administrator")
		self.assertIsNone(identity.resolve(self.gateway.name, "staff-p"))  # still pending
		self.assertFalse(identity.confirm_in_channel(self.gateway.name, "staff-p", "yes please"))
		self.assertTrue(identity.confirm_in_channel(self.gateway.name, "staff-p", " confirm "))
		self.assertEqual(identity.resolve(self.gateway.name, "staff-p"), ("User", STAFF))

	def test_a_staff_link_cannot_be_verified_by_hand_without_the_proofs(self):
		link = frappe.get_doc({"doctype": "Channel Identity Link", "gateway": self.gateway.name, "provider_id": "p8", "link_doctype": "User", "link_name": STAFF, "staff": 1, "status": "Verified"})
		with self.assertRaises(frappe.ValidationError):
			link.insert(ignore_permissions=True)

	def test_confirm_in_the_channel_is_part_of_the_pipeline(self):
		token = identity.start_staff_link(self.gateway.name, "p1", STAFF)
		frappe.set_user(STAFF)
		identity.open_staff_link(token)
		frappe.set_user("Administrator")
		self.assertEqual(self.inbound("CONFIRM"), "identity_confirmed")
		self.assertEqual(identity.resolve(self.gateway.name, "p1"), ("User", STAFF))

	def test_an_expired_link_does_not_open(self):
		token = identity.start_staff_link(self.gateway.name, "p7", STAFF)
		frappe.db.set_value("Channel Identity Link", {"provider_id": "p7"}, "expires_on", add_to_date(now_datetime(), hours=-1))
		frappe.set_user(STAFF)
		with self.assertRaises(frappe.ValidationError):
			identity.open_staff_link(token)


class TestAudit(ChannelTestCase):
	def test_the_conversation_is_stamped_in_the_audit_label(self):
		with ledger.ai_context(channel_conversation="CONV-1"):
			self.assertEqual(ledger.source_label(ledger.current_context()), "Channel Conversation: CONV-1")
			with ledger.ai_context(flow_run="RUN-9"):
				self.assertEqual(ledger.source_label(ledger.current_context()), "Flow Run: RUN-9 | Channel Conversation: CONV-1")

	def test_a_record_created_in_the_pipeline_is_stamped(self):
		field = {"fieldname": "ai_source", "label": "AI Source", "fieldtype": "Data", "read_only": 1}
		from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

		create_custom_fields({"ToDo": [field]}, update=True)
		self.addCleanup(frappe.clear_cache, doctype="ToDo")
		self.assertEqual(self.inbound("get me a person"), "hand_off")
		todo = frappe.db.get_value("Channel Conversation", {"gateway": self.gateway.name}, "handoff_name")
		self.assertEqual(frappe.db.get_value("ToDo", todo, "ai_source"), f"Channel Conversation: {self.conversation().name}")


class TestChannelMessageTrigger(ChannelTestCase):
	"""A real Agent Automation fires on "channel message" for a verified contact (nothing faked
	in the workflow engine; the model is not called, the run is only enrolled)."""

	def setUp(self):
		super().setUp()
		frappe.db.set_single_value("Automation Settings", "enabled", 1)
		frappe.clear_document_cache("Automation Settings", "Automation Settings")
		self.addCleanup(frappe.clear_document_cache, "Automation Settings", "Automation Settings")

	def test_the_automation_is_enrolled_once_per_message(self):
		import json

		from finbyzai.workflow_builder import hub_adapters

		automation = frappe.get_doc(
			{
				"doctype": "Agent Automation",
				"title": "Channel message test",
				"primary_doctype": "Lead",
				"run_as": SERVICE,
				"ai_function": "job_skills_extractor",
				"prompt_template": "{{ doc.company_name }}",
				"function_input": "description",
				"field_mapping": json.dumps({"industry": "industry"}),
				"when_json": json.dumps([{"type": "trigger.event", "config": {"event_topic": "channel.message"}}]),
				"enabled": 1,
			}
		).insert()
		lead = frappe.get_doc({"doctype": "Lead", "first_name": "Channel Trigger Lead"}).insert(ignore_permissions=True)
		frappe.get_doc({"doctype": "Channel Identity Link", "gateway": self.gateway.name, "provider_id": "p1", "link_doctype": "Lead", "link_name": lead.name, "status": "Verified"}).insert(ignore_permissions=True)
		with patch.object(hub_adapters, "run_function", return_value={"output": {}, "confidence": 1, "ai_call": None}):
			self.assertEqual(self.inbound("hello"), "automation")
		self.assertEqual(frappe.db.count("Automation Run", {"workflow": automation.workflow, "record_name": lead.name}), 1)
