"""Knowledge tests as Flow Agents: one answers from the passages given, one judges the answer.

The passages are searched in `hub.knowledge_tests` and sent in the message, so the agents
need no knowledge base or tool and the test measures the search plus the answer, as before.
"""

from __future__ import annotations

from finbyzai.hub.flow_tasks import FlowTask

# the rule, sources and question change per run, so they are the message
GROUNDED_ANSWER = FlowTask(
	app="finbyzai",
	name="grounded_answer",
	description="Answer a question from the sources given with it (knowledge tests, strict mode).",
	model="anthropic/claude-haiku-5-5",
	instructions="You answer questions for FinByz Tech. Follow the rule given with the question.",
	template="""{{ rule }}

Sources:
{{ sources }}

Question: {{ question }}""",
	max_iterations=1,
	timeout=120,
)

KNOWLEDGE_JUDGE = FlowTask(
	app="finbyzai",
	name="knowledge_judge",
	description="Judge a knowledge test answer: expected facts, link, or refusal.",
	model="anthropic/claude-sonnet-5-5",
	instructions="""You check an answer from a knowledge base test.
If must_refuse is true, the answer passes only when it says it does not know (or cannot
answer from its sources) and invents nothing.
Otherwise the answer passes only when it states every expected fact (same meaning is
enough, wording may differ) and, when expected links are given, cites at least one of them.
In the JSON, "reason" is one short sentence.""",
	template="""Question: {{ question }}
must_refuse: {{ must_refuse }}
Expected facts (one per line):
{{ expected_facts }}
Expected links (one per line, any one is enough):
{{ expected_url }}

Answer to check:
{{ answer }}""",
	schema={
		"type": "object",
		"properties": {"passed": {"type": "boolean"}, "reason": {"type": "string"}},
		"required": ["passed", "reason"],
	},
	max_iterations=1,
	timeout=120,
)


def agents() -> list:
	"""For the `flow_agents` hook."""
	return [GROUNDED_ANSWER.agent(), KNOWLEDGE_JUDGE.agent()]
