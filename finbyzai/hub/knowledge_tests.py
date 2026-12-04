"""Question test sets for knowledge bases and agents.

Each Knowledge Test is answered by the `grounded_answer` function on the strict input,
then the `knowledge_judge` function checks the expected facts and link, or that it
refused when it must. A run stores a pass rate.
"""

from __future__ import annotations

import frappe
from frappe import _

from finbyzai.hub import flow_bridge, functions, knowledge


def start_run(*, knowledge_base: str | None = None, agent: str | None = None) -> str:
	if not (knowledge_base or agent):
		frappe.throw(_("Pick a knowledge base or an agent."))
	run = frappe.get_doc(
		{"doctype": "Knowledge Test Run", "knowledge_base": knowledge_base, "agent": agent, "status": "Running"}
	).insert(ignore_permissions=True)
	frappe.enqueue("finbyzai.hub.knowledge_tests.execute_run", queue="long", enqueue_after_commit=True, run=run.name)
	return run.name


def execute_run(run: str) -> None:
	doc = frappe.get_doc("Knowledge Test Run", run)
	filters = {"agent": doc.agent} if doc.agent else {"knowledge_base": doc.knowledge_base}
	tests = frappe.get_all("Knowledge Test", filters=filters, fields=["*"], order_by="creation asc")
	kbs = flow_bridge.agent_knowledge_bases(doc.agent) if doc.agent else [doc.knowledge_base]
	try:
		for test in tests:
			doc.append("results", run_test(test, kbs))
	except Exception:
		doc.status = "Failed"
		frappe.log_error(title=f"Knowledge Test Run {run} failed")
	else:
		doc.status = "Done"
	doc.total = len(doc.results)
	doc.passed = sum(1 for row in doc.results if row.passed)
	doc.pass_rate = (doc.passed / doc.total * 100) if doc.total else 0
	doc.save(ignore_permissions=True)


def run_test(test, kbs: list[str]) -> dict:
	passages = knowledge.retrieve(kbs, test.question)
	question = (
		f"{knowledge.STRICT_RULE}\n\nSources:\n{knowledge.format_passages(passages) or '(no sources found)'}"
		f"\n\nQuestion: {test.question}"
	)
	answer = functions.run_function("grounded_answer", {"question": question})["output"] or ""
	verdict = functions.run_function(
		"knowledge_judge",
		{
			"question": test.question,
			"answer": answer,
			"expected_facts": test.expected_facts or "",
			"expected_url": test.expected_url or "",
			"must_refuse": bool(test.must_refuse),
		},
	)["output"]
	return {
		"test": test.name,
		"passed": int(bool(verdict.get("passed"))),
		"answer": answer[:2000],
		"reason": (verdict.get("reason") or "")[:500],
	}
