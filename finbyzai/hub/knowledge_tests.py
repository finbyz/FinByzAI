"""Question test sets for knowledge bases and agents.

Each Knowledge Test is answered by the `grounded_answer` Flow Agent on the strict input,
then the `knowledge_judge` Flow Agent checks the expected facts and link, or that it
refused when it must. A run stores a pass rate.

The agents wait for the flow server, so a run is always a background job (`start_run`).
"""

from __future__ import annotations

import frappe
from frappe import _

from finbyzai.flow_jobs.knowledge_tests import GROUNDED_ANSWER, KNOWLEDGE_JUDGE
from finbyzai.hub import flow_bridge, knowledge

RUN_DOCTYPE = "Knowledge Test Run"
# two agent runs per question, one after the other
RUN_TIMEOUT = 3600


def start_run(*, knowledge_base: str | None = None, agent: str | None = None) -> str:
	if not (knowledge_base or agent):
		frappe.throw(_("Pick a knowledge base or an agent."))
	run = frappe.get_doc(
		{"doctype": "Knowledge Test Run", "knowledge_base": knowledge_base, "agent": agent, "status": "Running"}
	).insert(ignore_permissions=True)
	frappe.enqueue(
		"finbyzai.hub.knowledge_tests.execute_run",
		queue="long",
		timeout=RUN_TIMEOUT,
		enqueue_after_commit=True,
		run=run.name,
	)
	return run.name


def execute_run(run: str) -> None:
	doc = frappe.get_doc("Knowledge Test Run", run)
	filters = {"agent": doc.agent} if doc.agent else {"knowledge_base": doc.knowledge_base}
	tests = frappe.get_all("Knowledge Test", filters=filters, fields=["*"], order_by="creation asc")
	kbs = flow_bridge.agent_knowledge_bases(doc.agent) if doc.agent else [doc.knowledge_base]
	try:
		for test in tests:
			doc.append("results", run_test(test, kbs, run=run))
	except Exception:
		doc.status = "Failed"
		frappe.log_error(title=f"Knowledge Test Run {run} failed")
	else:
		doc.status = "Done"
	doc.total = len(doc.results)
	doc.passed = sum(1 for row in doc.results if row.passed)
	doc.pass_rate = (doc.passed / doc.total * 100) if doc.total else 0
	doc.save(ignore_permissions=True)


def run_test(test, kbs: list[str], run: str | None = None) -> dict:
	"""One question: search here, then the answer and its verdict. `run` is the Knowledge Test
	Run the cost rows point at."""
	passages = knowledge.retrieve(kbs, test.question)
	reference = {"reference_doctype": RUN_DOCTYPE if run else None, "reference_name": run}
	answer = GROUNDED_ANSWER.run(
		{
			"rule": knowledge.STRICT_RULE,
			"sources": knowledge.format_passages(passages) or "(no sources found)",
			"question": test.question,
		},
		**reference,
	)
	verdict = KNOWLEDGE_JUDGE.run(
		{
			"question": test.question,
			"answer": answer,
			"expected_facts": test.expected_facts or "",
			"expected_url": test.expected_url or "",
			"must_refuse": bool(test.must_refuse),
		},
		**reference,
	)
	return {
		"test": test.name,
		"passed": int(bool(verdict.get("passed"))),
		"answer": answer[:2000],
		"reason": (verdict.get("reason") or "")[:500],
	}
