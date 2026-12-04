from finbyzai.www.workflow import get_context as _get_context

no_cache = 1


def get_context(context=None):
	"""FinByzAI Studio shares its entry page, access check and boot data with the workflow builder."""
	return _get_context()
