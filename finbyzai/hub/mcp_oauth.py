"""OAuth 2.1 with PKCE for MCP servers, one token per user.

Every user signs in with their own account on the outside system; nobody shares a
token. Flow:

1. `discover(server)`: protected-resource metadata (RFC 9728), then the authorization
   server's metadata (RFC 8414, OpenID as fallback). Dynamic client registration
   (RFC 7591) when the server offers it and no client id is set.
2. `start_login(server)`: a PKCE verifier and state go to Redis for 10 minutes; the user
   opens the returned URL.
3. The callback page (www/mcp_oauth_callback.py) calls `finish_login(code, state)`, which
   checks the state belongs to the signed-in user and stores the tokens on an MCP Server
   Token row (Password fields).
4. `access_token(server, user)` refreshes 5 minutes before expiry under a Redis lock, so
   parallel calls reuse one refresh.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from typing import Any
from urllib.parse import urlencode, urlparse

import frappe
from frappe import _
from frappe.utils import add_to_date, get_datetime, get_url, now_datetime

from finbyzai.hub.mcp_client import check_url, http_client

STATE_TTL = 600
REFRESH_EARLY_MINUTES = 5
LOCK_SECONDS = 30
CALLBACK_PATH = "/mcp_oauth_callback"
TOKEN_DOCTYPE = "MCP Server Token"


class NeedsLogin(Exception):
	"""The user has no usable token for this server: they must sign in first."""

	def __init__(self, server: str):
		super().__init__(_("Sign in to {0} first: open the MCP Server and click Sign In.").format(server))
		self.server = server


def redirect_uri() -> str:
	return get_url(CALLBACK_PATH)


# --- discovery ----------------------------------------------------------------------


def discover(server: str, *, transport=None) -> dict[str, Any]:
	doc = frappe.get_doc("MCP Server", server)
	parsed = urlparse(doc.url)
	origin = f"{parsed.scheme}://{parsed.netloc}"
	with http_client(transport) as http:
		resource_meta = _get_json(http, f"{origin}/.well-known/oauth-protected-resource{parsed.path}") or _get_json(
			http, f"{origin}/.well-known/oauth-protected-resource"
		)
		issuer = ((resource_meta or {}).get("authorization_servers") or [origin])[0]
		issuer_parsed = urlparse(issuer)
		issuer_origin = f"{issuer_parsed.scheme}://{issuer_parsed.netloc}"
		path = issuer_parsed.path.rstrip("/")
		auth_meta = (
			_get_json(http, f"{issuer_origin}/.well-known/oauth-authorization-server{path}")
			or _get_json(http, f"{issuer_origin}/.well-known/openid-configuration{path}")
			or {}
		)
		if not auth_meta.get("authorization_endpoint") or not auth_meta.get("token_endpoint"):
			frappe.throw(_("{0} does not publish OAuth metadata.").format(server))
		if "S256" not in (auth_meta.get("code_challenge_methods_supported") or ["S256"]):
			frappe.throw(_("{0} does not support PKCE (S256).").format(server))
		values = {
			"authorization_endpoint": check_url(auth_meta["authorization_endpoint"]),
			"token_endpoint": check_url(auth_meta["token_endpoint"]),
			"registration_endpoint": auth_meta.get("registration_endpoint"),
			"oauth_resource": (resource_meta or {}).get("resource") or doc.url,
		}
		if not doc.oauth_client_id and values["registration_endpoint"]:
			values["oauth_client_id"] = _register(http, check_url(values["registration_endpoint"]), doc)
	frappe.db.set_value("MCP Server", server, values)
	return values


def _get_json(http, url: str) -> dict | None:
	try:
		response = http.get(check_url(url), headers={"Accept": "application/json"})
	except Exception:
		return None
	if response.status_code != 200:
		return None
	try:
		return response.json()
	except ValueError:
		return None


def _register(http, endpoint: str, doc) -> str:
	response = http.post(
		endpoint,
		json={
			"client_name": f"FinByzAI ({frappe.local.site})",
			"redirect_uris": [redirect_uri()],
			"grant_types": ["authorization_code", "refresh_token"],
			"response_types": ["code"],
			"token_endpoint_auth_method": "none",
		},
	)
	if response.status_code >= 400:
		frappe.throw(_("Client registration at {0} failed: {1}").format(doc.title, response.text[:300]))
	data = response.json()
	if data.get("client_secret"):
		frappe.get_doc("MCP Server", doc.name).db_set("oauth_client_secret", data["client_secret"])
	return data["client_id"]


# --- sign in ------------------------------------------------------------------------


def start_login(server: str) -> str:
	"""The authorization URL for the signed-in user."""
	doc = frappe.get_doc("MCP Server", server)
	if not doc.authorization_endpoint or not doc.oauth_client_id:
		discover(server)
		doc.reload()
	if not doc.oauth_client_id:
		frappe.throw(_("{0} has no client ID. Register one with the provider and enter it.").format(server))
	verifier = secrets.token_urlsafe(64)
	state = secrets.token_urlsafe(32)
	frappe.cache.set_value(
		_state_key(state), {"server": server, "user": frappe.session.user, "verifier": verifier}, expires_in_sec=STATE_TTL
	)
	params = {
		"response_type": "code",
		"client_id": doc.oauth_client_id,
		"redirect_uri": redirect_uri(),
		"code_challenge": _challenge(verifier),
		"code_challenge_method": "S256",
		"state": state,
		"resource": doc.oauth_resource or doc.url,
	}
	if doc.oauth_scopes:
		params["scope"] = doc.oauth_scopes
	return f"{doc.authorization_endpoint}?{urlencode(params)}"


def finish_login(code: str, state: str, *, transport=None) -> str:
	"""Exchange the code; returns the server name."""
	pending = frappe.cache.get_value(_state_key(state))
	frappe.cache.delete_value(_state_key(state))
	if not pending:
		frappe.throw(_("This sign-in link has expired. Start again from the MCP Server."))
	if pending["user"] != frappe.session.user:
		frappe.throw(_("This sign-in was started by another user."), frappe.PermissionError)
	doc = frappe.get_doc("MCP Server", pending["server"])
	tokens = _token_request(
		doc,
		{
			"grant_type": "authorization_code",
			"code": code,
			"redirect_uri": redirect_uri(),
			"code_verifier": pending["verifier"],
			"resource": doc.oauth_resource or doc.url,
		},
		transport,
	)
	save_tokens(doc.name, frappe.session.user, tokens)
	return doc.name


def _challenge(verifier: str) -> str:
	digest = hashlib.sha256(verifier.encode()).digest()
	return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _state_key(state: str) -> str:
	return f"finbyzai_mcp_oauth:{state}"


# --- tokens -------------------------------------------------------------------------


def access_token(server: str, user: str, *, transport=None) -> str:
	row = _token_row(server, user)
	if not row:
		raise NeedsLogin(server)
	if not _expiring(row.expires_at):
		return _password(row.name, "access_token")
	with frappe.cache.lock(frappe.cache.make_key(f"finbyzai_mcp_refresh:{server}:{user}"), timeout=LOCK_SECONDS, blocking_timeout=LOCK_SECONDS):
		# another worker may have refreshed while we waited; it leaves the new token here
		fresh = frappe.cache.get_value(_fresh_key(server, user))
		if fresh and not _expiring(fresh["expires_at"]):
			from frappe.utils.password import decrypt

			return decrypt(fresh["token"])
		refresh = _password(row.name, "refresh_token")
		if not refresh:
			raise NeedsLogin(server)
		doc = frappe.get_doc("MCP Server", server)
		tokens = _token_request(
			doc, {"grant_type": "refresh_token", "refresh_token": refresh, "resource": doc.oauth_resource or doc.url}, transport
		)
		tokens.setdefault("refresh_token", refresh)
		save_tokens(server, user, tokens)
		return tokens["access_token"]


def save_tokens(server: str, user: str, tokens: dict[str, Any]) -> None:
	from frappe.utils.password import encrypt, set_encrypted_password

	if not tokens.get("access_token"):
		frappe.throw(_("The server returned no access token."))
	expires_at = add_to_date(now_datetime(), seconds=int(tokens.get("expires_in") or 3600))
	row = _token_row(server, user)
	if not row:
		doc = frappe.get_doc(
			{
				"doctype": TOKEN_DOCTYPE,
				"parent": server,
				"parenttype": "MCP Server",
				"parentfield": "user_tokens",
				"user": user,
				"idx": frappe.db.count(TOKEN_DOCTYPE, {"parent": server}) + 1,
			}
		).insert(ignore_permissions=True)
		name = doc.name
	else:
		name = row.name
	values = {"expires_at": expires_at, "scope": (tokens.get("scope") or "")[:140]}
	for field in ("access_token", "refresh_token"):
		if tokens.get(field):
			set_encrypted_password(TOKEN_DOCTYPE, name, tokens[field], field)
			# the column holds a mask; left empty, the next save of the server deletes the token
			values[field] = "*" * 8
	frappe.db.set_value(TOKEN_DOCTYPE, name, values)
	frappe.cache.set_value(
		_fresh_key(server, user),
		{"token": encrypt(tokens["access_token"]), "expires_at": str(expires_at)},
		expires_in_sec=LOCK_SECONDS * 4,
	)


def sign_out(server: str, user: str) -> None:
	row = _token_row(server, user)
	if row:
		from frappe.utils.password import delete_all_passwords_for

		delete_all_passwords_for(TOKEN_DOCTYPE, row.name)
		frappe.db.delete(TOKEN_DOCTYPE, {"name": row.name})
	frappe.cache.delete_value(_fresh_key(server, user))


def _token_request(doc, data: dict, transport) -> dict[str, Any]:
	data = {**data, "client_id": doc.oauth_client_id}
	secret = doc.get_password("oauth_client_secret", raise_exception=False)
	if secret:
		data["client_secret"] = secret
	with http_client(transport) as http:
		response = http.post(check_url(doc.token_endpoint), data=data, headers={"Accept": "application/json"})
	if response.status_code >= 400:
		if data["grant_type"] == "refresh_token":
			raise NeedsLogin(doc.name)
		frappe.throw(_("Sign-in to {0} failed: {1}").format(doc.title, response.text[:300]))
	try:
		return response.json()
	except ValueError:
		frappe.throw(_("{0} returned tokens in an unknown format.").format(doc.title))


def _token_row(server: str, user: str):
	return frappe.db.get_value(TOKEN_DOCTYPE, {"parent": server, "parenttype": "MCP Server", "user": user}, ["name", "expires_at"], as_dict=True)


def _password(name: str, field: str) -> str | None:
	from frappe.utils.password import get_decrypted_password

	return get_decrypted_password(TOKEN_DOCTYPE, name, field, raise_exception=False)


def _expiring(expires_at) -> bool:
	return not expires_at or get_datetime(expires_at) <= add_to_date(now_datetime(), minutes=REFRESH_EARLY_MINUTES)


def _fresh_key(server: str, user: str) -> str:
	return f"finbyzai_mcp_fresh:{server}:{user}"


@frappe.whitelist(methods=["POST"])
def login_url(server: str) -> str:
	"""For the Sign In button."""
	from finbyzai.hub.mcp import require_server_access

	require_server_access(server)
	return start_login(server)


@frappe.whitelist(methods=["POST"])
def logout(server: str) -> None:
	sign_out(server, frappe.session.user)

