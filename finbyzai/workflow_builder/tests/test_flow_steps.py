import json
from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.workflow_builder import flow_steps, hub_adapters
from finbyzai.workflow_builder.engine import simulate_graph
from finbyzai.workflow_builder.errors import AutomationError
from finbyzai.workflow_builder.schema import validate_graph

PATHS = [
	{"handle": "hot", "label": "Hot lead"},
	{"handle": "cold", "label": "Cold lead"},
]


def node(node_id, node_type, config, y=100):
	return {"id": node_id, "type": node_type, "type_version": 1, "position": {"x": 0, "y": y}, "config": config}


def graph_with(step, handles):
	nodes = [node("start", "trigger.manual", {}, 0), step]
	edges = [{"id": "e0", "source": "start", "source_handle": "default", "target": step["id"]}]
	for index, handle in enumerate(handles):
		nodes.append(node(f"t{index}", "action.add_comment", {"content": handle}, 200))
		edges.append({"id": f"e{index + 1}", "source": step["id"], "source_handle": handle, "target": f"t{index}"})
	return {"schema_version": 1, "primary_doctype": "Lead", "start_node_id": "start", "nodes": nodes, "edges": edges}


def issue_codes(graph, publish=True):
	return {row["code"] for row in validate_graph(graph, primary_doctype="Lead", publish=publish)["issues"]}


FLOW_STEP = node("ai", "action.flow_agent", {"agent": "finbyzai/qualifier", "prompt": "Hi {{ doc.name }}", "run_as": "svc@example.com"})
CHOICE_STEP = node("ai", "action.ai_choice", {"input": "{{ doc.name }}", "paths": PATHS, "confidence_threshold": 0.7})


class FakeLedger(frappe._dict):
	def save(self, **_kwargs):
		return self


def fake_run():
	return SimpleNamespace(name="RUN-1", record_key="Lead:LEAD-1", record_doctype="Lead", record_name="LEAD-1")


def flow_node(**config):
	return node("ai", "action.flow_agent", {"agent": "finbyzai/qualifier", "prompt": "Hi {{ doc.name }}", "run_as": "svc@example.com", **config})


@contextmanager
def allowed_run_as():
	with patch.object(flow_steps, "run_as_problems", return_value=[]):
		yield


class TestFlowStepGraphs(IntegrationTestCase):
	def test_flow_agent_publish_needs_failed_path(self):
		complete = graph_with(FLOW_STEP, ["success", "failed", "denied", "timed_out"])
		self.assertNotIn("AI_PATHS_INCOMPLETE", issue_codes(complete))
		missing = graph_with(FLOW_STEP, ["success", "denied", "timed_out"])
		self.assertIn("AI_PATHS_INCOMPLETE", issue_codes(missing))

	def test_flow_agent_rejects_unknown_output(self):
		self.assertIn("INVALID_BRANCH_EDGES", issue_codes(graph_with(FLOW_STEP, ["success", "failed", "maybe"])))

	def test_ai_choice_handles_follow_configured_paths(self):
		good = graph_with(CHOICE_STEP, ["hot", "cold", "uncertain"])
		self.assertNotIn("INVALID_BRANCH_EDGES", issue_codes(good))
		self.assertIn("INVALID_BRANCH_EDGES", issue_codes(graph_with(CHOICE_STEP, ["hot", "warm", "uncertain"])))

	def test_ai_choice_publish_needs_uncertain_path(self):
		self.assertIn("AI_PATHS_INCOMPLETE", issue_codes(graph_with(CHOICE_STEP, ["hot", "cold"])))

	def test_ai_function_allows_three_outputs(self):
		step = node("ai", "action.ai_function", {"function": "score", "inputs": {}})
		self.assertNotIn("INVALID_BRANCH_EDGES", issue_codes(graph_with(step, ["success", "low_confidence", "failure"])))

	def test_simulation_never_calls_the_model(self):
		for step in (FLOW_STEP, CHOICE_STEP, node("ai", "action.ai_function", {"function": "score"})):
			result = simulate_graph(graph_with(step, []), frappe._dict(doctype="Lead", name="LEAD-1"))
			self.assertTrue(result["requires_ai_test"])
			self.assertEqual(result["path"][-1]["status"], "REQUIRES_AI_TEST")


class TestRunAs(IntegrationTestCase):
	def problems(self, user, roles=None, enabled=1, acting=None, acting_roles=None):
		def get_roles(name):
			return (acting_roles if name == acting else roles) or []

		with (
			patch("frappe.db.get_value", return_value=enabled),
			patch("frappe.get_roles", side_effect=get_roles),
		):
			return flow_steps.run_as_problems(user, acting)

	def test_blocks_administrator_guest_and_missing_user(self):
		self.assertTrue(flow_steps.run_as_problems("Administrator"))
		self.assertTrue(flow_steps.run_as_problems("Guest"))
		self.assertTrue(flow_steps.run_as_problems(""))

	def test_blocks_disabled_user(self):
		self.assertTrue(self.problems("svc@example.com", ["Sales User"], enabled=0))

	def test_blocks_system_manager(self):
		self.assertTrue(self.problems("svc@example.com", ["Sales User", "System Manager"]))

	def test_blocks_role_the_saver_does_not_hold(self):
		self.assertTrue(self.problems("svc@example.com", ["Sales User", "HR Manager"], acting="me@example.com", acting_roles=["Sales User"]))

	def test_allows_matching_roles(self):
		self.assertEqual(self.problems("svc@example.com", ["Sales User", "All"], acting="me@example.com", acting_roles=["Sales User", "All"]), [])


class TestRunFlowAgent(IntegrationTestCase):
	def run_step(self, ledger, config_node=None, **patches):
		engine = Mock()
		engine._claim_effect.return_value = (ledger, ledger.get("status") == "COMPLETED")
		with (
			patch.dict("sys.modules", {}),
			patch("finbyzai.workflow_builder.engine._claim_effect", engine._claim_effect),
			allowed_run_as(),
			patch.object(flow_steps.hub_adapters, "check_budget", patches.get("check_budget", Mock())),
			patch.object(flow_steps.hub_adapters, "start_agent_run", patches.get("start", Mock(return_value=SimpleNamespace(name="FLOW-RUN-1")))) as start,
			patch.object(flow_steps, "now_datetime", return_value=datetime(2026, 12, 3, 12, 0)),
		):
			result = flow_steps.execute_flow_agent(
				fake_run(), SimpleNamespace(name="TOK-1"), config_node or flow_node(), None, frappe._dict(name="LEAD-1"), {}
			)
		return result, start

	def test_starts_agent_and_parks_token(self):
		ledger = FakeLedger(name="EFF-1", status="STARTED", result_json=None)
		result, start = self.run_step(ledger)
		self.assertEqual(result["status"], "WAIT_EXTERNAL")
		self.assertEqual(result["output"]["flow_run"], "FLOW-RUN-1")
		kwargs = start.call_args.kwargs
		self.assertEqual(start.call_args.args, ("finbyzai/qualifier", "Hi LEAD-1"))
		self.assertEqual((kwargs["run_as"], kwargs["reference_doctype"], kwargs["reference_name"]), ("svc@example.com", "Automation Effect Ledger", "EFF-1"))
		self.assertEqual(kwargs["on_complete"], flow_steps.ON_COMPLETE)
		saved = json.loads(ledger.result_json)
		self.assertEqual(saved["flow_run"], "FLOW-RUN-1")
		self.assertEqual(saved["due_at"], str(datetime(2026, 12, 3, 12, 10)))

	def test_retry_after_start_does_not_start_second_run(self):
		ledger = FakeLedger(name="EFF-1", status="STARTED", result_json=json.dumps({"kind": "flow_agent", "flow_run": "FLOW-RUN-1"}))
		result, start = self.run_step(ledger)
		start.assert_not_called()
		self.assertEqual(result["output"]["flow_run"], "FLOW-RUN-1")

	def test_finished_effect_replays_its_branch(self):
		ledger = FakeLedger(name="EFF-1", status="COMPLETED", result_json=json.dumps({"handle": "success", "answer": "hot"}))
		result, start = self.run_step(ledger)
		start.assert_not_called()
		self.assertEqual((result["status"], result["handle"]), ("COMPLETE", "success"))

	def test_budget_exceeded_takes_failed_path_without_starting(self):
		class BudgetExceeded(Exception):
			pass

		ledger = FakeLedger(name="EFF-1", status="STARTED", result_json=None)
		result, start = self.run_step(ledger, check_budget=Mock(side_effect=BudgetExceeded("daily cap")))
		start.assert_not_called()
		self.assertEqual(result["handle"], "failed")
		self.assertEqual(result["output"]["status"], "BUDGET_EXCEEDED")

	def test_budget_stop_inside_the_bridge_closes_the_effect_and_takes_failed_path(self):
		class BudgetExceeded(Exception):
			pass

		ledger = FakeLedger(name="EFF-1", status="STARTED", result_json=None)
		result, _start = self.run_step(ledger, start=Mock(side_effect=BudgetExceeded("kill switch")))
		self.assertEqual((result["handle"], result["output"]["status"]), ("failed", "BUDGET_EXCEEDED"))
		self.assertEqual(ledger.status, "FAILED")

	def test_other_start_errors_are_raised_not_swallowed(self):
		ledger = FakeLedger(name="EFF-1", status="STARTED", result_json=None)
		with self.assertRaises(RuntimeError):
			self.run_step(ledger, start=Mock(side_effect=RuntimeError("no such agent")))

	def test_run_as_administrator_is_refused(self):
		engine_claim = Mock()
		with patch("finbyzai.workflow_builder.engine._claim_effect", engine_claim), self.assertRaises(AutomationError):
			flow_steps.execute_flow_agent(fake_run(), SimpleNamespace(name="T"), flow_node(run_as="Administrator"), None, None, {})
		engine_claim.assert_not_called()

	def test_missing_agent_is_refused(self):
		with self.assertRaises(AutomationError):
			flow_steps.execute_flow_agent(fake_run(), SimpleNamespace(name="T"), flow_node(agent=""), None, None, {})


class TestFlowCallback(IntegrationTestCase):
	def finish(self, status, *, answer=None, schema=None, reference="Automation Effect Ledger"):
		flow_run = frappe._dict(name="FLOW-RUN-1", status=status, reference_doctype=reference, reference_name="EFF-1", output=answer)
		with (
			patch.object(flow_steps, "_node_output_schema", return_value=schema),
			patch.object(flow_steps, "_resume") as resume,
		):
			flow_steps.on_flow_run_complete(flow_run)
		return resume

	def test_completed_run_resumes_on_success_with_answer(self):
		resume = self.finish("Completed", answer="hot")
		resume.assert_called_once()
		ledger_name, handle, output = resume.call_args.args
		self.assertEqual((ledger_name, handle, output["answer"]), ("EFF-1", "success", "hot"))

	def test_failed_and_denied_runs_take_their_own_paths(self):
		self.assertEqual(self.finish("Failed").call_args.args[1], "failed")
		self.assertEqual(self.finish("Denied").call_args.args[1], "denied")

	def test_unfinished_run_does_not_resume(self):
		self.finish("Running").assert_not_called()
		self.finish("Paused").assert_not_called()

	def test_other_references_are_ignored(self):
		self.finish("Completed", answer="x", reference="Lead").assert_not_called()

	def test_output_schema_failure_takes_failed_path(self):
		schema = {"required": ["score"]}
		self.assertEqual(self.finish("Completed", answer='{"note": "x"}', schema=schema).call_args.args[1], "failed")
		ok = self.finish("Completed", answer='{"score": 5}', schema=schema)
		self.assertEqual((ok.call_args.args[1], ok.call_args.args[2]["answer"]), ("success", {"score": 5}))
		self.assertEqual(self.finish("Completed", answer="not json", schema=schema).call_args.args[1], "failed")


class TestFlowTimeout(IntegrationTestCase):
	def test_only_due_waits_time_out(self):
		now = datetime(2026, 12, 3, 12, 0)
		rows = [
			frappe._dict(name="EFF-DUE", result_json=json.dumps({"due_at": str(now - timedelta(minutes=1))})),
			frappe._dict(name="EFF-LATER", result_json=json.dumps({"due_at": str(now + timedelta(minutes=5))})),
		]
		with (
			patch("frappe.db.table_exists", return_value=True),
			patch("frappe.get_all", return_value=rows),
			patch.object(flow_steps, "now_datetime", return_value=now),
			patch.object(flow_steps, "_resume", return_value=True) as resume,
		):
			self.assertEqual(flow_steps.expire_flow_waits(), 1)
		resume.assert_called_once_with("EFF-DUE", "timed_out", {"status": "TIMED_OUT"})


class TestAIFunctionStep(IntegrationTestCase):
	def run_step(self, result=None, error=None, **config):
		step = node("ai", "action.ai_function", {"function": "score", "inputs": {"text": "Lead {{ doc.name }}"}, "confidence_threshold": 0.7, **config})
		run_function = Mock(side_effect=error, return_value=result)
		with patch.object(flow_steps.hub_adapters, "run_function", run_function):
			out = flow_steps.execute_ai_function(fake_run(), SimpleNamespace(), step, None, frappe._dict(name="LEAD-1"), {})
		return out, run_function

	def test_confident_answer_takes_success(self):
		out, run_function = self.run_step({"output": {"score": 9}, "confidence": 0.9, "ai_call": "AIC-1"})
		self.assertEqual((out["handle"], out["output"]["output"], out["output"]["ai_call"]), ("success", {"score": 9}, "AIC-1"))
		self.assertEqual(run_function.call_args.args, ("score", {"text": "Lead LEAD-1"}))
		self.assertEqual(run_function.call_args.kwargs, {"reference_doctype": "Lead", "reference_name": "LEAD-1"})

	def test_low_confidence_takes_its_path(self):
		out, _ = self.run_step({"output": "x", "confidence": 0.3})
		self.assertEqual(out["handle"], "low_confidence")

	def test_error_takes_failure_path(self):
		out, _ = self.run_step(error=RuntimeError("provider down"))
		self.assertEqual(out["handle"], "failure")
		self.assertIn("provider down", out["output"]["error"])

	def test_error_can_fail_the_workflow(self):
		with self.assertRaises(AutomationError):
			self.run_step(error=RuntimeError("provider down"), failure_mode="fail_workflow")

	def test_function_is_required(self):
		with self.assertRaises(AutomationError):
			self.run_step({"output": 1, "confidence": 1}, function="")


class TestAIChoiceStep(IntegrationTestCase):
	def run_step(self, result=None, error=None, paths=None, **config):
		step = node("ai", "action.ai_choice", {"input": "{{ doc.name }}", "paths": PATHS if paths is None else paths, "confidence_threshold": 0.7, **config})
		run_function = Mock(side_effect=error, return_value=result)
		with (
			patch.object(flow_steps.hub_adapters, "run_function", run_function),
			patch.object(flow_steps, "_open_review_todo", return_value="TODO-1") as todo,
		):
			out = flow_steps.execute_ai_choice(fake_run(), SimpleNamespace(), step, None, frappe._dict(name="LEAD-1"), {})
		return out, run_function, todo

	def test_picks_the_named_path(self):
		out, run_function, todo = self.run_step({"output": "hot", "confidence": 0.9})
		self.assertEqual(out["handle"], "hot")
		todo.assert_not_called()
		sent = run_function.call_args.args
		self.assertEqual(sent[0], "classify")
		self.assertEqual([option["name"] for option in sent[1]["options"]], ["hot", "cold"])

	def test_accepts_label_in_dict_output(self):
		out, *_ = self.run_step({"output": {"label": "cold"}, "confidence": 0.8})
		self.assertEqual(out["handle"], "cold")

	def test_low_confidence_is_uncertain_and_opens_todo(self):
		out, _, todo = self.run_step({"output": "hot", "confidence": 0.4})
		self.assertEqual(out["handle"], "uncertain")
		self.assertEqual(out["output"]["todo"], "TODO-1")

	def test_unknown_pick_is_uncertain(self):
		out, *_ = self.run_step({"output": "warm", "confidence": 0.99})
		self.assertEqual(out["handle"], "uncertain")

	def test_error_takes_failure_path(self):
		out, *_ = self.run_step(error=RuntimeError("down"))
		self.assertEqual(out["handle"], "failure")

	def test_needs_two_paths(self):
		with self.assertRaises(AutomationError):
			self.run_step({"output": "hot", "confidence": 1}, paths=[PATHS[0]])


class TestLegacyAndAdapters(IntegrationTestCase):
	def test_old_understand_with_ai_config_maps_to_a_function(self):
		mapped = flow_steps.legacy_ai_generate_to_function(
			{"mode": "classify_extract", "user_prompt": "Is {{ doc.name }} urgent?", "confidence_threshold": 0.8, "failure_mode": "branch"}
		)
		self.assertEqual(mapped["function"], "classify")
		self.assertEqual(mapped["inputs"]["prompt"], "Is {{ doc.name }} urgent?")
		self.assertEqual((mapped["confidence_threshold"], mapped["failure_mode"]), (0.8, "branch"))

	def test_adapters_give_a_clear_error_before_the_hub_lands(self):
		with patch.object(hub_adapters, "_load", return_value=None):
			with self.assertRaises(hub_adapters.HubNotReady):
				hub_adapters.run_function("score", {})
			with self.assertRaises(hub_adapters.HubNotReady):
				hub_adapters.start_agent_run("a", "b")
			hub_adapters.check_budget(agent="a")  # no ledger yet: allowed
			with hub_adapters.ai_context(workflow_run="RUN-1"):
				pass

	def test_adapters_use_the_real_module_when_present(self):
		module = SimpleNamespace(run_function=Mock(return_value={"output": 1, "confidence": 1}))
		with patch.object(hub_adapters, "_load", return_value=module):
			self.assertEqual(hub_adapters.run_function("score", {"a": 1}, reference_doctype="Lead", reference_name="L1")["output"], 1)
		module.run_function.assert_called_once_with("score", {"a": 1}, reference_doctype="Lead", reference_name="L1")


class TestUnderstandWithAIOnFunctions(IntegrationTestCase):
	SNAPSHOT = {"prompt_mode": "inline", "output_format": "text"}

	def conf(self, on):
		return patch("frappe.conf", new=frappe._dict({"finbyzai_ai_generate_via_functions": 1} if on else {}))

	def test_off_by_default(self):
		from finbyzai.workflow_builder.ai_support import use_hub_function

		with self.conf(False):
			self.assertFalse(use_hub_function("action.ai_generate", self.SNAPSHOT, {}))

	def test_only_plain_text_inline_generate_steps_move(self):
		from finbyzai.workflow_builder.ai_support import use_hub_function

		with self.conf(True):
			self.assertTrue(use_hub_function("action.ai_generate", self.SNAPSHOT, {}))
			self.assertFalse(use_hub_function("action.ai_support_agent", self.SNAPSHOT, {}))
			self.assertFalse(use_hub_function("action.ai_generate", {"prompt_mode": "inline", "output_format": "json"}, {}))
			self.assertFalse(use_hub_function("action.ai_generate", {"prompt_mode": "profile", "output_format": "text"}, {}))

	def test_prompt_goes_through_the_function_for_the_mode(self):
		from finbyzai.workflow_builder import ai_support

		run_function = Mock(return_value={"output": "Hello", "confidence": None, "ai_call": "AIC-1"})
		run = SimpleNamespace(name="RUN-1", record_doctype="Lead", record_name="LEAD-1")
		with (
			patch.object(ai_support, "_provider_prompt", return_value=("SYS", "HUMAN")),
			patch.object(hub_adapters, "run_function", run_function),
			patch("frappe.db.get_value", return_value=frappe._dict(input_tokens=11, output_tokens=7)),
		):
			response = ai_support._invoke_function("action.ai_generate", "draft_reply", self.SNAPSHOT, {}, {}, [], {}, run=run)
		self.assertEqual(run_function.call_args.args, ("draft", {"system": "SYS", "prompt": "HUMAN"}))
		self.assertEqual(run_function.call_args.kwargs, {"reference_doctype": "Lead", "reference_name": "LEAD-1"})
		self.assertEqual(response.content, "Hello")
		self.assertEqual(response.usage_metadata, {"input_tokens": 11, "output_tokens": 7})

	def test_test_ai_path_uses_the_record(self):
		from finbyzai.workflow_builder import ai_support

		run_function = Mock(return_value={"output": "x", "confidence": None, "ai_call": None})
		with (
			patch.object(ai_support, "_provider_prompt", return_value=("S", "H")),
			patch.object(hub_adapters, "run_function", run_function),
		):
			ai_support._invoke_function("action.ai_generate", "summarize", self.SNAPSHOT, {}, {}, [], {}, record=frappe._dict(doctype="Lead", name="LEAD-9"))
		self.assertEqual(run_function.call_args.args[0], "summarize")
		self.assertEqual(run_function.call_args.kwargs, {"reference_doctype": "Lead", "reference_name": "LEAD-9"})

	def test_every_shipped_function_has_its_prompt(self):
		from finbyzai.hub import builtin_functions

		prompt_names = {row["name"] for row in builtin_functions.prompts()}
		functions = {row["name"]: row for row in builtin_functions.functions()}
		for name in ("summarize", "draft", "answer"):
			self.assertEqual(functions[name]["kind"], "Text")
			self.assertIn(functions[name]["prompt"], prompt_names)
		for name, row in functions.items():
			self.assertIn(row["prompt"], prompt_names, name)
		self.assertTrue(set(flow_steps.LEGACY_MODE_TO_FUNCTION.values()) <= set(functions))
