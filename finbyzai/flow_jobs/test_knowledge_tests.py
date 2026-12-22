from contextlib import ExitStack
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from finbyzai.flow_jobs import knowledge_tests as job
from finbyzai.hub import flow_bridge, flow_tasks, knowledge, knowledge_tests

KB = "hubtest-kb-flow"
PASSAGE = {"text": "FinByz was founded in 2016.", "title": "About", "url": "https://finbyz.tech/about"}


class TestKnowledgeTestsFlow(IntegrationTestCase):
	def setUp(self):
		stack = ExitStack()
		self.addCleanup(stack.close)
		stack.enter_context(
			patch("frappe.flow.doctype.flow_knowledge_settings.flow_knowledge_settings.require_embedding_model")
		)
		flow_bridge.ensure_knowledge_base(KB)
		frappe.db.delete("Knowledge Test", {"knowledge_base": KB})  # rows of the test before
		stack.enter_context(patch.object(flow_tasks, "run_as_user", return_value="flow@example.com"))
		stack.enter_context(patch.object(flow_bridge, "new_job_session", return_value="s1"))
		self.search = stack.enter_context(patch.object(flow_bridge, "knowledge_search", return_value=[PASSAGE]))
		self.stack = stack

	def model(self, *outputs):
		"""The flow server answers with `outputs` in turn; an Exception in the list is raised."""
		replies = [
			text if isinstance(text, Exception) else frappe._dict(name=f"r{i}", session="s1", output=text)
			for i, text in enumerate(outputs)
		]
		return self.stack.enter_context(patch.object(flow_bridge, "run_and_wait", side_effect=replies))

	def make_run(self, *tests):
		for values in tests:
			frappe.get_doc({"doctype": "Knowledge Test", "knowledge_base": KB, **values}).insert()
		return frappe.get_doc({"doctype": "Knowledge Test Run", "knowledge_base": KB, "status": "Running"}).insert()

	def test_agents_are_declared_without_tools(self):
		answer, judge = job.agents()
		self.assertEqual((answer.name, answer.app), ("finbyzai/grounded_answer", "finbyzai"))
		self.assertEqual((judge.name, judge.model), ("finbyzai/knowledge_judge", "anthropic/claude-sonnet-5-5"))
		self.assertEqual(answer.model, "anthropic/claude-haiku-5-5")
		self.assertFalse(answer.tools or judge.tools)
		self.assertIn('"passed"', judge.instructions)
		# nothing that changes per run sits in the instructions
		self.assertNotIn("{{", answer.instructions + judge.instructions)

	def test_inputs_reach_both_messages(self):
		run = self.make_run(
			{
				"question": "When was FinByz founded?",
				"expected_facts": "Founded in 2016",
				"expected_url": "https://finbyz.tech/about",
			}
		)
		model = self.model("Founded in 2016 (https://finbyz.tech/about).", '{"passed": true, "reason": "fact and link"}')
		knowledge_tests.execute_run(run.name)
		(answer_call, judge_call) = model.call_args_list
		self.assertEqual(self.search.call_args.args[:2], ([KB], "When was FinByz founded?"))
		self.assertEqual(answer_call.args[0], "finbyzai/grounded_answer")
		self.assertEqual(
			answer_call.args[1],
			f"{knowledge.STRICT_RULE}\n\nSources:\nSource: https://finbyz.tech/about (About)\n"
			"FinByz was founded in 2016.\n\nQuestion: When was FinByz founded?",
		)
		self.assertEqual(judge_call.args[0], "finbyzai/knowledge_judge")
		for part in (
			"Question: When was FinByz founded?",
			"must_refuse: False",
			"Founded in 2016",
			"https://finbyz.tech/about\n\nAnswer to check:\nFounded in 2016 (https://finbyz.tech/about).",
		):
			self.assertIn(part, judge_call.args[1])
		for call in (answer_call, judge_call):
			self.assertEqual(call.kwargs["reference_doctype"], "Knowledge Test Run")
			self.assertEqual(call.kwargs["reference_name"], run.name)

	def test_no_passages_still_carries_the_rule(self):
		self.search.return_value = []
		run = self.make_run({"question": "Price of X?", "must_refuse": 1})
		model = self.model("I do not know.", '{"passed": true, "reason": "refused"}')
		knowledge_tests.execute_run(run.name)
		self.assertIn("Sources:\n(no sources found)\n\nQuestion: Price of X?", model.call_args_list[0].args[1])
		self.assertIn("must_refuse: True", model.call_args_list[1].args[1])

	def test_run_scores_and_saves_rows(self):
		run = self.make_run({"question": "When founded?"}, {"question": "Price of X?", "must_refuse": 1})
		self.model(
			"Founded in 2016.",
			'{"passed": true, "reason": "fact present"}',
			"It costs 5." + "x" * 3000,
			'```json\n{"passed": false, "reason": "did not refuse"}\n```',
		)
		knowledge_tests.execute_run(run.name)
		run.reload()
		self.assertEqual((run.status, run.total, run.passed, run.pass_rate), ("Done", 2, 1, 50))
		self.assertEqual((run.results[0].answer, run.results[0].passed), ("Founded in 2016.", 1))
		self.assertEqual(run.results[1].reason, "did not refuse")
		self.assertEqual(len(run.results[1].answer), 2000)

	def test_bad_verdict_is_asked_again_once(self):
		run = self.make_run({"question": "When founded?"})
		model = self.model("Founded in 2016.", "it passed", '{"passed": true, "reason": "ok"}')
		knowledge_tests.execute_run(run.name)
		run.reload()
		self.assertEqual((run.status, run.passed), ("Done", 1))
		self.assertEqual(model.call_count, 3)

	def test_failure_keeps_finished_rows_and_marks_the_run(self):
		run = self.make_run({"question": "When founded?"}, {"question": "Price of X?", "must_refuse": 1})
		self.model(
			"Founded in 2016.",
			'{"passed": true, "reason": "fact present"}',
			flow_bridge.RunNotFinished("Flow run r2 did not finish in 120 seconds."),
		)
		knowledge_tests.execute_run(run.name)
		run.reload()
		self.assertEqual((run.status, run.total, run.passed), ("Failed", 1, 1))
		self.assertTrue(frappe.db.exists("Error Log", {"method": f"Knowledge Test Run {run.name} failed"}))

	def test_start_run_only_enqueues(self):
		model = self.model()
		with patch.object(knowledge_tests.frappe, "enqueue") as enqueue:
			name = knowledge_tests.start_run(knowledge_base=KB)
		self.assertEqual(frappe.db.get_value("Knowledge Test Run", name, "status"), "Running")
		self.assertEqual(enqueue.call_args.args[0], "finbyzai.hub.knowledge_tests.execute_run")
		self.assertEqual(enqueue.call_args.kwargs["run"], name)
		self.assertEqual(enqueue.call_args.kwargs["queue"], "long")
		model.assert_not_called()
