from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.ai.agent import agent_service
from finbyzai.hub import email_tool, flow_bridge

LEGACY = "finbyzai.ai.agent.legacy_agent_service"

EMAIL = "hub-email-test@example.com"


def _mock_make(**kwargs):
	"""Stand-in for frappe.core.doctype.communication.email.make: no real email account/SMTP needed."""
	comm = frappe.get_doc(
		{
			"doctype": "Communication",
			"communication_type": "Communication",
			"communication_medium": "Email",
			"reference_doctype": kwargs.get("doctype"),
			"reference_name": kwargs.get("name"),
			"subject": kwargs.get("subject"),
			"content": kwargs.get("content"),
			"sent_or_received": "Sent",
		}
	).insert(ignore_permissions=True)
	return {"name": comm.name}


class TestSendEmail(IntegrationTestCase):
	def make_contact(self):
		return frappe.get_doc(
			{"doctype": "Contact", "first_name": "Hub Email Test", "email_ids": [{"email_id": EMAIL, "is_primary": 1}]}
		).insert()

	def test_send_once_per_key(self):
		contact = self.make_contact()
		with patch("frappe.core.doctype.communication.email.make", side_effect=_mock_make):
			first = email_tool.deliver("Contact", contact.name, subject="Hello", body="<p>Hi</p>", send_key="k1")
			self.assertEqual(first["status"], "sent")
			self.assertEqual(first["recipients"], [EMAIL])
			self.assertTrue(frappe.db.exists("Communication", first["communication"]))
			again = email_tool.deliver("Contact", contact.name, subject="Hello", body="<p>Hi</p>", send_key="k1")
		self.assertEqual(again["status"], "already sent")
		self.assertEqual(frappe.db.count("Communication", {"reference_name": contact.name, "subject": "Hello"}), 1)

	def test_unsubscribed_is_skipped(self):
		contact = self.make_contact()
		frappe.get_doc({"doctype": "Email Unsubscribe", "email": EMAIL, "global_unsubscribe": 1}).insert(
			ignore_permissions=True
		)
		result = email_tool.deliver("Contact", contact.name, subject="Hello", body="Hi")
		self.assertEqual(result["status"], "not sent")
		self.assertEqual(result["skipped"], [EMAIL])

	def test_needs_template_or_body(self):
		contact = self.make_contact()
		with self.assertRaises(frappe.ValidationError):
			email_tool.deliver("Contact", contact.name, subject="Only a subject")

	def test_tool_asks_for_confirmation(self):
		self.assertTrue(email_tool.send_email.requires_confirmation)
		self.assertNotIn("ctx", email_tool.send_email.parameters.get("properties", {}))

	def test_lead_do_not_contact_is_skipped(self):
		lead = frappe.get_doc(
			{"doctype": "Lead", "lead_name": "Hub Email Lead", "email_id": EMAIL, "unsubscribed": 1}
		).insert(ignore_permissions=True)
		try:
			result = email_tool.deliver("Lead", lead.name, subject="Hello", body="Hi")
			self.assertEqual(result["status"], "not sent")
			self.assertEqual(result["skipped"], [EMAIL])
		finally:
			lead.delete(ignore_permissions=True)

	def test_lead_disabled_is_skipped(self):
		lead = frappe.get_doc(
			{"doctype": "Lead", "lead_name": "Hub Email Lead 2", "email_id": EMAIL, "disabled": 1}
		).insert(ignore_permissions=True)
		try:
			result = email_tool.deliver("Lead", lead.name, subject="Hello", body="Hi")
			self.assertEqual(result["status"], "not sent")
		finally:
			lead.delete(ignore_permissions=True)

	def test_contact_unsubscribed_is_skipped(self):
		contact = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": "Hub Email Unsub",
				"email_ids": [{"email_id": EMAIL, "is_primary": 1}],
				"unsubscribed": 1,
			}
		).insert()
		try:
			result = email_tool.deliver("Contact", contact.name, subject="Hello", body="Hi")
			self.assertEqual(result["status"], "not sent")
		finally:
			contact.delete(ignore_permissions=True)

	def test_finbyzreach_suppression_is_skipped(self):
		if "finbyzreach" not in frappe.get_installed_apps():
			self.skipTest("finbyzreach not installed")
		contact = self.make_contact()
		frappe.get_doc(
			{
				"doctype": "Email Delivery Suppression",
				"email": EMAIL,
				"reason": "Hard bounce",
				"recorded_on": frappe.utils.now_datetime(),
			}
		).insert(ignore_permissions=True)
		try:
			result = email_tool.deliver("Contact", contact.name, subject="Hello", body="Hi")
			self.assertEqual(result["status"], "not sent")
			self.assertEqual(result["skipped"], [EMAIL])
		finally:
			frappe.db.delete("Email Delivery Suppression", {"email": EMAIL})

	def test_failed_send_rolls_back_log_and_allows_retry(self):
		contact = self.make_contact()
		with patch("frappe.core.doctype.communication.email.make", side_effect=RuntimeError("smtp down")):
			with self.assertRaises(RuntimeError):
				email_tool.deliver("Contact", contact.name, subject="Hello", body="<p>Hi</p>", send_key="retry-k")
		# the log row must not be left behind "used" after a failed send
		self.assertFalse(frappe.db.exists("AI Email Send", {"send_key": "retry-k"}))
		with patch("frappe.core.doctype.communication.email.make", side_effect=_mock_make):
			result = email_tool.deliver("Contact", contact.name, subject="Hello", body="<p>Hi</p>", send_key="retry-k")
		self.assertEqual(result["status"], "sent")


class TestAgentShim(IntegrationTestCase):
	def test_flow_input_joins_named_inputs(self):
		text = agent_service._flow_input("Write a post", {"topic": "ERP", "tone": "", "company_name": "X"})
		self.assertEqual(text, "Write a post\n\nTopic:\nERP\n\nCompany Name:\nX")

	def test_linked_agents_run_without_the_old_engine(self):
		doc = frappe.new_doc("AI Agent")
		doc.update({"title": "hubtest linked", "ai_function": "some_function"})
		# None in sys.modules makes any import of the old engine or LangChain fail
		blocked = {name: None for name in (LEGACY, "langchain_core", "langchain_classic", "langchain_litellm")}
		with patch.dict("sys.modules", blocked), patch("finbyzai.hub.functions.run_function") as run:
			run.return_value = {"output": {"title": "ERP"}, "ai_call": None}
			self.assertEqual(agent_service.AgentService(doc).invoke(topic="ERP").title, "ERP")
			run.assert_called_once_with("some_function", {"topic": "ERP"})
			doc.ai_function, doc.flow_agent = None, "some/agent"
			with patch.object(flow_bridge, "run_agent_and_wait", return_value="done") as wait:
				self.assertEqual(agent_service.AgentService(doc).invoke("Hi", topic="ERP"), "done")
		self.assertEqual(wait.call_args.args, ("some/agent", "Hi\n\nTopic:\nERP"))

	def test_unlinked_agent_runs_on_the_old_engine(self):
		doc = frappe.new_doc("AI Agent")
		doc.title = "hubtest old engine"
		with patch(f"{LEGACY}.LegacyAgentService") as legacy:
			service = agent_service.AgentService(doc)
			service.invoke("Hi", topic="ERP")
			service.get_llm()
		legacy.assert_called_once_with(doc)  # built once, on first use
		legacy.return_value.invoke.assert_called_once_with("Hi", topic="ERP")
		legacy.return_value.get_llm.assert_called_once_with()

	def test_agent_as_tool_keeps_the_hub_routing(self):
		doc = frappe.new_doc("AI Agent")
		doc.update({"title": "hubtest tool", "ai_function": "some_function"})
		service = agent_service.AgentService(doc)
		self.assertIs(service.as_tool().agent_service, service)

	def test_importing_the_service_does_not_load_langchain(self):
		import subprocess
		import sys

		code = (
			"import sys; import finbyzai.ai.agent.agent_service, finbyzai.ai.doctype.ai_agent.ai_agent, "
			"finbyzai.workflow_builder.ai_support, finbyzai.workflow_builder.ai_authoring; "
			"print(sorted({m.split('.')[0] for m in sys.modules if m.startswith(('langchain', 'langgraph'))}))"
		)
		out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
		self.assertEqual(out.stdout.strip(), "[]")

	def test_wait_returns_output_and_fails_on_failed_run(self):
		def fake_value(status, output="", error=""):
			real = frappe.db.get_value

			def get_value(doctype, *args, **kwargs):
				if doctype == "Flow Run":
					return frappe._dict(status=status, output=output, error=error)
				return real(doctype, *args, **kwargs)

			return get_value

		with (
			patch.object(flow_bridge, "start_agent_run", return_value=SimpleNamespace(name="run-1")),
			patch("frappe.db.get_value", side_effect=fake_value("Completed", "the answer")),
		):
			self.assertEqual(flow_bridge.run_agent_and_wait("some_agent", "hi"), "the answer")
		with (
			patch.object(flow_bridge, "start_agent_run", return_value=SimpleNamespace(name="run-2")),
			patch("frappe.db.get_value", side_effect=fake_value("Failed", error="boom")),
		):
			with self.assertRaises(frappe.ValidationError):
				flow_bridge.run_agent_and_wait("some_agent", "hi")
		with (
			patch.object(flow_bridge, "start_agent_run", return_value=SimpleNamespace(name="run-3")),
			patch("frappe.db.get_value", side_effect=fake_value("Paused")),
		):
			with self.assertRaises(flow_bridge.RunNotFinished):
				flow_bridge.run_agent_and_wait("some_agent", "hi")

	def test_flow_mapping_needs_a_service_user(self):
		agent = frappe.db.get_value("AI Agent", {"ai_function": ("is", "not set")}, "name")
		flow_agent = frappe.db.get_value("Flow Agent", {}, "name")
		if not (agent and flow_agent):
			self.skipTest("needs an AI Agent and a Flow Agent")
		doc = frappe.get_doc("AI Agent", agent)
		doc.flow_agent = flow_agent
		doc.flow_run_as = "Administrator"
		with self.assertRaises(frappe.ValidationError):
			doc.validate()


class TestAgentConversion(IntegrationTestCase):
	def test_placeholders_become_jinja(self):
		from finbyzai.hub.agent_conversion import to_jinja

		self.assertEqual(to_jinja("Title: {title}\nJSON like {{\"a\": 1}}"), "Title: {{ title }}\nJSON like {{ '{' }}\"a\": 1{{ '}' }}")
		from finbyzai.hub.functions import render

		self.assertEqual(render(to_jinja('{{"a": {x}}}'), {"x": 2}), '{"a": 2}')

	def test_convert_and_link_one_shot_agent(self):
		from finbyzai.hub import agent_conversion
		from finbyzai.hub.tests.test_flow_bridge import make_model
		from finbyzai.hub.tests.test_functions import model_replies

		make_model()
		agent = frappe.get_doc(
			{
				"doctype": "AI Agent",
				"title": "hubtest convert",
				"messages": [
					{"type": "system", "content": "You write SEO metadata."},
					{"type": "human", "content": "Title: {title}"},
				],
				"output_schema": '{"type": "object", "properties": {"meta_title": {"type": "string"}}, "required": ["meta_title"]}',
			}
		)
		agent.flags.ignore_validate = True
		agent.flags.ignore_mandatory = True
		agent.flags.ignore_links = True
		agent.insert()
		# no Flow Model for its LLM: refused, never a silent switch to another model
		with self.assertRaises(frappe.ValidationError):
			agent_conversion.convert_agent(agent.name, engine="finbyzweb")
		from finbyzai.hub.tests.test_flow_bridge import MODEL

		agent.db_set("llm", MODEL)
		name = agent_conversion.convert_agent(agent.name, engine="finbyzweb", link=True)
		function = frappe.get_doc("AI Function", name)
		self.assertEqual((function.kind, function.engine), ("JSON", "finbyzweb"))
		version = frappe.db.get_value("AI Prompt", name, "published_version")
		self.assertEqual(frappe.db.get_value("AI Prompt Version", version, "user_template"), "Title: {{ title }}{% if query %}\n\n{{ query }}{% endif %}")
		from finbyzai.ai.agent.agent_service import AgentService

		with model_replies('{"meta_title": "ERP for exporters"}') as completion:
			result = AgentService(agent.name).invoke(title="ERP")
		self.assertEqual(result.meta_title, "ERP for exporters")
		self.assertIn("Title: ERP", completion.call_args.kwargs["messages"][-1]["content"])
		# a fixture import drops the link; the migrate step puts it back
		agent.db_set("ai_function", None)
		self.assertIn(agent.name, agent_conversion.relink_converted())
		self.assertEqual(frappe.db.get_value("AI Agent", agent.name, "ai_function"), name)

	def test_automatic_conversion_takes_only_what_is_safe(self):
		from finbyzai.hub import agent_conversion
		from finbyzai.hub.tests.test_flow_bridge import MODEL, make_model

		make_model()

		def make(title, **extra):
			doc = frappe.get_doc(
				{"doctype": "AI Agent", "title": title, "llm": MODEL, "messages": [{"type": "system", "content": "Be brief."}], **extra}
			)
			doc.flags.ignore_validate = doc.flags.ignore_mandatory = doc.flags.ignore_links = True
			return doc.insert().name

		plain = make("hubtest auto plain")
		cached = make("hubtest auto thinking", thinking_level="High")
		taken = make("hubtest auto taken")
		frappe.get_doc({"doctype": "AI Prompt", "prompt_name": frappe.scrub(taken), "engine": "finbyzai"}).insert()
		model = {"enabled": True, "api_key": "test", "base_url": None}
		with patch("finbyzai.hub.flow_bridge.get_model", return_value=model):
			preview = agent_conversion.convert_existing(dry_run=True)
			self.assertTrue(preview[plain].startswith("converted"))
			self.assertFalse(frappe.db.get_value("AI Agent", plain, "ai_function"))
			report = agent_conversion.convert_existing()
		self.assertEqual(frappe.db.get_value("AI Agent", plain, "ai_function"), frappe.scrub(plain))
		self.assertIn("thinking level", report[cached])
		self.assertIn("already exists", report[taken])
		with patch("finbyzai.hub.flow_bridge.get_model", return_value={**model, "api_key": None}):
			keyless = make("hubtest auto keyless")
			self.assertIn("no API key", agent_conversion.convert_existing()[keyless])

	def test_image_agents_convert_and_send_the_image(self):
		from finbyzai.ai.agent.agent_service import AgentService
		from finbyzai.hub import agent_conversion
		from finbyzai.hub.tests.test_flow_bridge import MODEL, make_model
		from finbyzai.hub.tests.test_functions import model_replies

		make_model()

		def make(title, messages):
			doc = frappe.get_doc({"doctype": "AI Agent", "title": title, "llm": MODEL, "messages": messages})
			doc.flags.ignore_validate = doc.flags.ignore_mandatory = doc.flags.ignore_links = True
			return doc.insert().name

		system = {"type": "system", "content": "Read the card."}
		card = make("hubtest card", [system, {"type": "human", "content_type": "image", "content": "image_url:{image_url}\n"}])
		plain = make("hubtest card plain", [system])
		schema = '{"type": "object", "properties": {"first_name": {"type": "string"}}}'
		frappe.db.set_value("AI Agent", card, "output_schema", schema)
		model = {"enabled": True, "api_key": "test", "base_url": None}
		with patch("finbyzai.hub.flow_bridge.get_model", return_value=model):
			report = agent_conversion.convert_image_agents()
		self.assertEqual(report[card], f"converted: {frappe.scrub(card)}")
		self.assertNotIn(plain, report)
		self.assertFalse(frappe.db.get_value("AI Agent", plain, "ai_function"))

		url = "data:image/jpeg;base64,AAAA"
		with model_replies('{"first_name": "Asha"}') as completion:
			result = AgentService(card).invoke(image_url=url, context="From Telegram")
		self.assertEqual(result.first_name, "Asha")
		self.assertIsNone(result.last_name)  # callers read missing fields as None
		parts = completion.call_args.kwargs["messages"][-1]["content"]
		self.assertEqual(parts[1], {"type": "image_url", "image_url": {"url": url}})

	def test_agent_with_tools_is_refused(self):
		from finbyzai.hub import agent_conversion

		agent = frappe.db.get_value(
			"AI Agent Tool", {"parenttype": "AI Agent", "tool": ("not in", agent_conversion.URL_TOOLS), "parent": ("not in", list(agent_conversion.UNUSED_TOOLS))},
			"parent",
		)
		if not agent:
			self.skipTest("no AI Agent with tools other than the URL readers")
		with self.assertRaises(frappe.ValidationError):
			agent_conversion.convert_agent(agent, engine="x")

	def test_a_disabled_agent_does_not_run(self):
		from finbyzai.ai.agent.agent_service import AgentService

		doc = frappe.new_doc("AI Agent")
		doc.update({"title": "hubtest disabled", "disabled": 1, "ai_function": "anything"})
		with patch("finbyzai.hub.functions.run_function") as run:
			with self.assertRaisesRegex(frappe.ValidationError, "is disabled"):
				AgentService(doc).invoke(query="hi")
		run.assert_not_called()

	def test_knowledge_base_agent_needs_its_flow_knowledge_base(self):
		from finbyzai.hub import agent_conversion

		doc = SimpleNamespace(
			name="hubtest kb", tools=[], knowledge_base="finbyz_tech_knowledge_base", agent_type="LangChain Chain",
			get=lambda key: None, messages=[],
		)
		with patch.object(frappe.db, "exists", return_value=False):
			with self.assertRaisesRegex(frappe.ValidationError, "has no filled Flow knowledge base yet"):
				agent_conversion._check_one_shot(doc)
		with patch.object(frappe.db, "exists", return_value=True):
			agent_conversion._check_one_shot(doc)
		doc.knowledge_base = "not_mapped"
		with self.assertRaisesRegex(frappe.ValidationError, "has no filled Flow knowledge base yet"):
			agent_conversion._check_one_shot(doc)

	def test_format_instructions_need_a_schema(self):
		from finbyzai.hub import agent_conversion

		def agent(schema):
			return SimpleNamespace(
				name="hubtest fmt", tools=[], knowledge_base=None, agent_type="", output_schema=schema, llm="m",
				get=lambda key: None, messages=[SimpleNamespace(type="system", content_type="text", content="x {format_instructions}")],
			)

		with patch.object(frappe.db, "exists", return_value=False), patch.object(agent_conversion, "_model", return_value="m"), patch("finbyzai.hub.flow_bridge.get_model", return_value={"enabled": 1, "api_key": "k", "base_url": None}):
			with self.assertRaisesRegex(frappe.ValidationError, "no output schema"):
				agent_conversion._check_safe(agent(None))
			agent_conversion._check_safe(agent('{"type": "object"}'))

	def test_agent_that_only_reads_a_page_is_converted_but_not_a_researcher(self):
		from finbyzai.hub import agent_conversion
		from finbyzai.hub.registry import allowed_prepare_inputs

		def agent(tools, steps):
			return SimpleNamespace(
				name="hubtest page", tools=[SimpleNamespace(tool=t) for t in tools], knowledge_base=None, agent_type="",
				max_iterations=steps, get=lambda key: None, messages=[],
			)

		agent_conversion._check_one_shot(agent(["Extract main content from url"], 3))
		for refused in (agent(["Extract main content from url"], 25), agent(["Create CRM Lead"], 3), agent(["Extract main content from url", "Create CRM Lead"], 3)):
			with self.assertRaisesRegex(frappe.ValidationError, "it has tools"):
				agent_conversion._check_one_shot(refused)
		self.assertIn("finbyzai.hub.builtin_functions.add_page_content", allowed_prepare_inputs())

	def test_page_content_is_read_only_when_content_is_empty(self):
		from finbyzai.hub import builtin_functions

		with patch.object(builtin_functions, "page_text", return_value="page body") as read:
			self.assertEqual(builtin_functions.add_page_content({"page_url": "https://finbyz.tech/x"})["content"], "page body")
			self.assertEqual(builtin_functions.add_page_content({"page_url": "https://finbyz.tech/x", "content": "given"})["content"], "given")
			self.assertNotIn("content", builtin_functions.add_page_content({}))
		read.assert_called_once()

	def test_a_function_may_name_only_listed_prepare_handlers(self):
		doc = frappe.new_doc("AI Function")
		doc.update({"function_name": "hubtest handler", "kind": "Text", "prepare_inputs": "os.system"})
		with self.assertRaisesRegex(frappe.ValidationError, "Only app-synced"):
			doc._validate_prepare_inputs()
		doc.prepare_inputs = "finbyzai.hub.builtin_functions.add_page_content"
		doc._validate_prepare_inputs()

	def test_builtin_agents_are_linked_and_the_faq_generator_gets_its_own_name(self):
		from finbyzai.hub import agent_conversion

		self.assertEqual(agent_conversion.BUILTIN_FUNCTIONS["FAQs Agent"], "faq_generator")
		self.assertNotEqual(agent_conversion.FUNCTION_NAMES["FAQ Generator"], "faq_generator")
		self.assertNotIn("FAQ Generator", agent_conversion.BUILTIN_FUNCTIONS)

	def test_agents_on_flow_are_linked_when_their_flow_agent_exists(self):
		from finbyzai.hub import agent_conversion

		self.assertNotIn("Finbyz Bot - AI Agent", agent_conversion.FLOW_AGENTS)
		agent = "hubtest flow link"
		with (
			patch.dict(agent_conversion.FLOW_AGENTS, {agent: "x/y"}),
			patch.object(frappe, "get_all", return_value=[agent]),
			patch.object(frappe.db, "set_value") as set_value,
			patch.object(frappe.db, "get_value", return_value=None),
		):
			with patch.object(frappe, "conf", frappe._dict({"finbyzai_flow_run_as": "bot@example.com"})):
				with patch.object(frappe.db, "exists", return_value=False):
					self.assertEqual(agent_conversion.relink_converted(), [])
				with patch.object(frappe.db, "exists", return_value=True):
					self.assertEqual(agent_conversion.relink_converted(), [agent])
			# no run-as user, no link: the run would use whoever calls
			with patch.object(frappe, "conf", frappe._dict()), patch.object(frappe.db, "exists", return_value=True):
				self.assertEqual(agent_conversion.relink_converted(), [])
		set_value.assert_called_once_with(
			"AI Agent", agent, {"flow_agent": "x/y", "flow_run_as": "bot@example.com"}, update_modified=False
		)

	def test_email_builder_copilot_converts_despite_its_image_tool(self):
		from finbyzai.hub import agent_conversion

		def agent(name):
			return SimpleNamespace(
				name=name, tools=[SimpleNamespace(tool="Generate Email Image")], knowledge_base=None, agent_type="",
				max_iterations=3, get=lambda key: None, messages=[],
			)

		agent_conversion._check_one_shot(agent("Email Builder Copilot"))
		with self.assertRaisesRegex(frappe.ValidationError, "it has tools"):
			agent_conversion._check_one_shot(agent("Some Other Agent"))

	def test_agent_that_sends_an_image_is_refused(self):
		from finbyzai.hub import agent_conversion

		doc = SimpleNamespace(
			name="hubtest image", tools=[], knowledge_base=None, agent_type="LangChain Chain", get=lambda key: None,
			messages=[SimpleNamespace(type="human", content_type="image", content="file-id:abc")],
		)
		with self.assertRaisesRegex(frappe.ValidationError, "image, audio or file"):
			agent_conversion._check_one_shot(doc)
		doc.messages = [SimpleNamespace(type="human", content_type="image", content="image_url:{image_url}\n")]
		agent_conversion._check_one_shot(doc)  # the caller's image_url input is passed on by the function

	def test_a_function_sends_every_image_of_image_urls(self):
		from finbyzai.hub import functions

		run = functions.FunctionCall.__new__(functions.FunctionCall)
		pages = [f"data:image/jpeg;base64,PAGE{n}" for n in range(functions.MAX_IMAGE_URLS)]
		run.inputs = {"image_urls": pages}
		parts = run._user_message("Read it")["content"]
		self.assertEqual(parts[0], {"type": "text", "text": "Read it"})
		self.assertEqual([part["image_url"]["url"] for part in parts[1:]], pages)

		big = "data:image/jpeg;base64," + "A" * 6_500_000
		for bad in ([*pages, pages[0]], ["http://example.com/a.jpg"], [pages[0], None], "data:image/png;base64,A", [big] * 3):
			run.inputs = {"image_urls": bad}
			with self.assertRaises(frappe.ValidationError):
				run._user_message("Read it")

	def test_a_function_sends_image_url_as_an_image(self):
		from finbyzai.hub.functions import FunctionCall

		run = FunctionCall.__new__(FunctionCall)
		run.inputs = {}
		self.assertEqual(run._user_message("hi"), {"role": "user", "content": "hi"})
		run.inputs = {"image_url": "https://example.com/card.jpg"}
		parts = run._user_message("")["content"]
		self.assertEqual(parts[1], {"type": "image_url", "image_url": {"url": "https://example.com/card.jpg"}})
		self.assertEqual(parts[0]["text"], "Read the image.")
		# anything else is plain context, as before, and a huge data URL stops the call
		run.inputs = {"image_url": "http://example.com/card.jpg"}
		self.assertEqual(run._user_message("hi"), {"role": "user", "content": "hi"})
		run.inputs = {"image_url": "data:image/png;base64," + "A" * 7_000_000}
		with self.assertRaises(frappe.ValidationError):
			run._user_message("hi")

	def test_a_function_sends_audio_url_as_a_recording(self):
		from finbyzai.hub import functions

		run = functions.FunctionCall.__new__(functions.FunctionCall)
		run.inputs = {"audio_url": "data:audio/mp3;base64,QUJD"}
		parts = run._user_message("Write it down")["content"]
		self.assertEqual(parts[0], {"type": "text", "text": "Write it down"})
		self.assertEqual(parts[1], {"type": "input_audio", "input_audio": {"data": "QUJD", "format": "mp3"}})
		big = "data:audio/mp3;base64," + "A" * (functions.MAX_AUDIO_URL_LENGTH + 1)
		for bad in ("https://example.com/a.mp3", "data:audio/amr;base64,QUJD", "data:audio/mp3;base64,", big):
			run.inputs = {"audio_url": bad}
			with self.assertRaises(frappe.ValidationError):
				run._user_message("Write it down")

	def test_page_reads_follow_redirects_only_on_allowed_hosts(self):
		from finbyzai.hub import builtin_functions

		def reply(location=None):
			return SimpleNamespace(
				is_redirect=bool(location), headers={"Location": location or ""}, text="<p>ok</p>", raise_for_status=lambda: None
			)

		with patch("requests.get", side_effect=[reply("/b"), reply()]) as get:
			self.assertEqual(builtin_functions.page_text("https://finbyz.tech/a"), "ok")
		self.assertFalse(get.call_args.kwargs["allow_redirects"])
		with patch("requests.get", side_effect=[reply("http://169.254.169.254/")]):
			with self.assertRaisesRegex(frappe.ValidationError, "Pages can be read only from"):
				builtin_functions.page_text("https://finbyz.tech/a")

	def test_the_page_url_can_come_from_the_query(self):
		from finbyzai.hub import builtin_functions

		with patch.object(builtin_functions, "page_text", return_value="body"):
			out = builtin_functions.add_page_text({"query": "Summarise https://finbyz.tech/about-us please"})
		self.assertEqual(out["page_text"], "body")

	def test_only_hub_handlers_can_be_set_by_users(self):
		from finbyzai.hub.registry import HUB_PREPARE_INPUTS

		doc = frappe.new_doc("AI Function")
		doc.update({"function_name": "hubtest handler2", "kind": "Text", "prepare_inputs": "some_app.handlers.prepare"})
		with patch("finbyzai.hub.registry.allowed_prepare_inputs", return_value=HUB_PREPARE_INPUTS | {"some_app.handlers.prepare"}):
			with self.assertRaisesRegex(frappe.ValidationError, "Only app-synced"):
				doc._validate_prepare_inputs()


class TestModelCredentials(IntegrationTestCase):
	def test_empty_flow_key_falls_back_to_the_llm_provider_key(self):
		from finbyzai.ai.doctype.llm import llm as llm_module

		provider = SimpleNamespace(api_base=None, get_password=lambda *a, **k: " old-key ")
		with (
			patch.object(frappe.db, "get_value", return_value=1),
			patch.object(flow_bridge, "litellm_kwargs", return_value={"model": "m", "api_key": None}),
			patch.object(frappe, "get_doc", return_value=provider),
			patch.object(frappe, "log_error") as log_error,
		):
			self.assertEqual(llm_module.model_credentials("m", "OpenRouter"), ("old-key", None))
		# AI-L6: the fallback to the legacy LLM Provider key must be logged, not silent.
		log_error.assert_called_once()

	def test_flow_key_wins_when_it_is_set(self):
		from finbyzai.ai.doctype.llm import llm as llm_module

		with (
			patch.object(frappe.db, "get_value", return_value=1),
			patch.object(flow_bridge, "litellm_kwargs", return_value={"model": "m", "api_key": "flow-key"}),
		):
			self.assertEqual(llm_module.model_credentials("m", "OpenRouter"), ("flow-key", None))
