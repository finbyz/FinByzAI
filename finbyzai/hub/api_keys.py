"""AI API Keys: who may call the public API, and what the key lets them do (TASK41814).

A key is `<key id>.<secret>`. Only the SHA-256 of the secret is stored, and the secret is
shown once, when the key is made. A public key (for the chat widget) is its key id alone:
it can chat with one agent, only from its allowed origins.

A key only narrows its owner's rights. A call with a secret key runs as the owner, so
Frappe's own permissions apply on top of the key's agent and function lists, and an owner
who loses access to an agent loses it through the key too.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass

import frappe
from frappe import _
from frappe.utils import now_datetime

KEY = "AI API Key"
KEY_HEADER = "X-FinByzAI-Key"
VISITOR_HEADER = "X-FinByzAI-Visitor"
VISITOR_COOKIE = "finbyzai_visitor"
VISITOR_DAYS = 30
SCOPES = {"chat": "scope_chat", "run_function": "scope_run_function", "read_runs": "scope_read_runs"}
NO_SECRET = hashlib.sha256(b"finbyzai-no-such-key").hexdigest()  # compared when the key id is unknown


@dataclass
class Caller:
	key: object  # the AI API Key document
	user: str  # who the call runs as
	origin: str | None
	visitor: str | None = None

	@property
	def public(self) -> bool:
		return self.key.key_type == "Public"


# --- making keys -----------------------------------------------------------------------


def new_credentials(key_type: str) -> tuple[str, str, str]:
	"""(key id, secret, hash of the secret). A public key has no secret."""
	prefix = "fzp" if key_type == "Public" else "fzs"
	key_id = f"{prefix}_{frappe.generate_hash(length=16)}"
	if key_type == "Public":
		return key_id, "", ""
	secret = frappe.generate_hash(length=40)
	return key_id, secret, hash_secret(secret)


def hash_secret(secret: str) -> str:
	return hashlib.sha256((secret or "").encode()).hexdigest()


def origins(key) -> list[str]:
	return [line.strip().rstrip("/").lower() for line in (key.allowed_origins or "").splitlines() if line.strip()]


# --- checking a call -------------------------------------------------------------------


AUTH_FAILURE_LIMIT = 20
AUTH_FAILURE_WINDOW = 60


def authenticate(scope: str) -> Caller:
	"""The caller of this request, or an error. Every failure to authenticate looks the same."""
	raw = (frappe.get_request_header(KEY_HEADER) or "").strip()
	key_id, _dot, secret = raw.partition(".")
	_check_auth_failure_throttle(key_id)
	name = frappe.db.get_value(KEY, {"key_id": key_id}) if key_id else None
	key = frappe.get_doc(KEY, name) if name else None
	if not _credentials_ok(key, secret):
		_deny(key_id)
	if not key.enabled or (key.expires_on and key.expires_on <= now_datetime()):
		_deny(key_id)
	if key.owner_user == "Guest":
		_deny(key_id)  # a key cannot be owned by Guest; refuse rather than run anonymously
	if not key.get(SCOPES[scope]):
		frappe.throw(_("This key is not allowed to do that."), frappe.PermissionError)
	owner_active = frappe.db.get_value("User", key.owner_user, "enabled")
	if not owner_active:
		_deny(key_id)
	origin = _check_origin(key)
	if not hit(f"key:{key.name}", key.rate_limit_per_minute or 60, 60):
		frappe.throw(_("Too many calls. Try again in a minute."), frappe.TooManyRequestsError)
	_touch(key.name)
	return Caller(key=key, user=key.owner_user, origin=origin)


def _credentials_ok(key, secret: str) -> bool:
	if key is None:
		hmac.compare_digest(NO_SECRET, hash_secret(secret))  # same work for a key id that does not exist
		return False
	if key.key_type == "Public":
		return not secret
	return hmac.compare_digest(key.secret_hash or NO_SECRET, hash_secret(secret))


def _auth_failure_bucket(key_id: str) -> str:
	ip = getattr(frappe.local, "request_ip", None) or "unknown"
	return f"authfail:{key_id or 'none'}:{ip}"


def _check_auth_failure_throttle(key_id: str) -> None:
	"""Refuse outright once this key id / IP pair has failed authentication too often recently,
	so a brute-force guesser cannot keep probing secrets at full speed."""
	bucket = frappe.cache.make_key(f"finbyzai-ratelimit:{_auth_failure_bucket(key_id)}", shared=True)
	count = frappe.cache.get(bucket) or 0  # raw redis get: `bucket` is already a made key, like incrby below
	if int(count) >= AUTH_FAILURE_LIMIT:
		frappe.throw(_("Too many failed attempts. Try again later."), frappe.TooManyRequestsError)


def _record_auth_failure(key_id: str) -> None:
	bucket = frappe.cache.make_key(f"finbyzai-ratelimit:{_auth_failure_bucket(key_id)}", shared=True)
	count = frappe.cache.incrby(bucket, 1)
	if count == 1:
		frappe.cache.expire(bucket, AUTH_FAILURE_WINDOW)


def _deny(key_id: str | None = None):
	_record_auth_failure(key_id or "")
	frappe.throw(_("Invalid or expired API key."), frappe.AuthenticationError)


def _check_origin(key) -> str | None:
	origin = (frappe.get_request_header("Origin") or "").strip().rstrip("/").lower() or None
	if key.key_type == "Secret":
		if origin:
			# a secret in a web page is a leaked secret
			frappe.throw(_("A secret key is for servers, not for browsers. Use a public key."), frappe.PermissionError)
		return None
	if not origin or origin not in origins(key):
		frappe.throw(_("This origin is not allowed for this key."), frappe.PermissionError)
	return origin


def _touch(name: str) -> None:
	"""last_used, at most once a minute so a busy key does not write on every call."""
	if hit(f"touch:{name}", 1, 60):
		frappe.db.set_value(KEY, name, "last_used", now_datetime(), update_modified=False)


def hit(bucket: str, limit: int, seconds: int) -> bool:
	"""Count one call in a fixed window. False when the window's `limit` is already used."""
	window = int(time.time() // seconds)
	cache_key = frappe.cache.make_key(f"finbyzai-ratelimit:{bucket}:{window}", shared=True)
	count = frappe.cache.incrby(cache_key, 1)
	if count == 1:
		frappe.cache.expire(cache_key, seconds)
	return count <= limit


# --- what the key may reach ------------------------------------------------------------


def may_use_agent(caller: Caller, agent: str) -> bool:
	"""The agent is in the key's list and the user the call runs as may read it."""
	if agent not in [row.agent for row in caller.key.allowed_agents]:
		return False
	if caller.public:
		return widget_agent_ok(caller.key, agent)
	return bool(frappe.has_permission("Flow Agent", "read", agent, user=caller.user))


def may_run_function(caller: Caller, function: str) -> bool:
	if caller.public or function not in [row.function for row in caller.key.allowed_functions]:
		return False
	return bool(frappe.has_permission("AI Function", "read", function, user=caller.user))


def widget_agent_ok(key, agent: str) -> bool:
	"""A public key reaches an agent only while the agent's own profile has the widget on, with this key."""
	profile = frappe.db.get_value(
		"AI Agent Profile", {"agent": agent}, ["widget_enabled", "widget_key"], as_dict=True
	)
	return bool(profile and profile.widget_enabled and profile.widget_key == key.name)


def chat_user(caller: Caller, agent: str) -> str:
	"""Who the agent runs as: the key's owner, or for a visitor the agent's own service user."""
	if not caller.public:
		return caller.user
	from finbyzai.workflow_builder.flow_steps import run_as_problems

	user = frappe.db.get_value("AI Agent Profile", {"agent": agent}, "widget_run_as")
	if run_as_problems(user):
		frappe.throw(_("This agent's visitor chat is misconfigured."), frappe.PermissionError)
	return user


# --- anonymous visitors ----------------------------------------------------------------


def issue_visitor_token(key_id: str) -> tuple[str, str]:
	"""(visitor id, signed token). The token carries the id, the key and an expiry."""
	visitor = frappe.generate_hash(length=20)
	expires = int(time.time()) + VISITOR_DAYS * 86400
	body = f"{visitor}.{key_id}.{expires}"
	return visitor, f"{body}.{_sign(body)}"


def visitor_from_token(token: str | None, key_id: str) -> str | None:
	"""The visitor id when `token` is signed, not expired and made for this key."""
	try:
		visitor, token_key, expires, signature = (token or "").split(".")
	except ValueError:
		return None
	body = f"{visitor}.{token_key}.{expires}"
	if not hmac.compare_digest(signature, _sign(body)) or token_key != key_id or int(expires) < time.time():
		return None
	return visitor


def _sign(body: str) -> str:
	from frappe.utils.password import get_encryption_key

	secret = hashlib.sha256(f"finbyzai-visitor:{get_encryption_key()}".encode()).digest()
	return hmac.new(secret, body.encode(), hashlib.sha256).hexdigest()


# --- CORS ------------------------------------------------------------------------------

CORS_CACHE = "finbyzai_widget_origins"


def set_cors(*_args, **_kwargs) -> None:
	"""before_request: on the public API, allow the browser to call from the origins of the
	enabled public keys. The key's own list is checked again on the call itself."""
	request = getattr(frappe.local, "request", None)
	if not request or not request.path.startswith("/api/method/finbyzai.hub.api.v1."):
		return
	frappe.local.allow_cors = widget_origins()


def widget_origins() -> list[str]:
	cached = frappe.cache.get_value(CORS_CACHE)
	if cached is not None:
		return cached
	found: set[str] = set()
	for name in frappe.get_all(KEY, filters={"key_type": "Public", "enabled": 1}, pluck="name"):
		found.update(origins(frappe.get_doc(KEY, name)))
	found = sorted(found)
	frappe.cache.set_value(CORS_CACHE, found, expires_in_sec=300)
	return found


def clear_cors_cache(*_args, **_kwargs) -> None:
	frappe.cache.delete_value(CORS_CACHE)


