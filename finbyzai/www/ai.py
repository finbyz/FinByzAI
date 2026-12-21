from frappe import _

from finbyzai.hub.access import STUDIO_ROLES
from finbyzai.www.workflow import build_context

no_cache = 1


def get_context(context=None):
	"""FinByzAI Studio shares its entry page and boot data with the workflow builder.
	It also opens for the hub roles (FinByzAI User / Manager): its APIs accept them, and the
	workflow pages inside it keep their own role checks."""
	return build_context(STUDIO_ROLES, _("open FinByzAI Studio"))
