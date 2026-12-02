from finbyzai.install import _sync_llm_providers, _sync_llms


def execute():
	"""Create the Claude 5.5 LLM records before app fixtures (AI Agents) that link to them are imported.

	after_migrate creates them too, but fixtures are synced before after_migrate runs.
	"""
	_sync_llm_providers()
	_sync_llms()
