from finbyzai.hub.model_migration import move_llm_settings_to_flow


def execute():
	"""TASK41805: model settings move from LLM Provider / LLM to Flow Provider / Flow Model."""
	move_llm_settings_to_flow()
