"""Sign-in for the web pages.

Preferred: Google sign-in (OpenID Connect, authorization-code flow), limited to the e-mail
addresses in ALLOWED_EMAILS. Fallback: one shared password (DASHBOARD_PASSWORD), used only
while Google is not configured. With neither, the site refuses to serve anything.

Settings (all in the Render dashboard, never in git):
  GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET   from Google Cloud Console
  ALLOWED_EMAILS                           comma-separated list of Google accounts that may enter
  SESSION_SECRET                           optional; otherwise derived from GOOGLE_CLIENT_SECRET
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
ISSUERS = {"https://accounts.google.com", "accounts.google.com"}
SESSION_COOKIE = "btw_session"
STATE_COOKIE = "btw_oauth"
SESSION_DAYS = 14


class AuthError(Exception):
    pass


def google_configured() -> bool:
    return bool(os.environ.get("GOOGLE_CLIENT_ID") and os.environ.get("GOOGLE_CLIENT_SECRET"))


def allowed_emails() -> set[str]:
    return {e.strip().lower() for e in os.environ.get("ALLOWED_EMAILS", "").split(",") if e.strip()}


def _key() -> bytes:
    secret = os.environ.get("SESSION_SECRET") or os.environ.get("GOOGLE_CLIENT_SECRET") or ""
    return hashlib.sha256(b"btw-session|" + secret.encode()).digest()


def sign(payload: dict, ttl_s: int) -> str:
    body = dict(payload, exp=int(time.time()) + ttl_s)
    raw = base64.urlsafe_b64encode(json.dumps(body, separators=(",", ":")).encode()).decode().rstrip("=")
    mac = hmac.new(_key(), raw.encode(), hashlib.sha256).hexdigest()
    return f"{raw}.{mac}"


def unsign(token: str | None) -> dict | None:
    if not token or "." not in token:
        return None
    raw, _, mac = token.rpartition(".")
    good = hmac.new(_key(), raw.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(mac, good):
        return None
    try:
        body = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
    except ValueError:
        return None
    return body if body.get("exp", 0) > time.time() else None


def session_email(token: str | None) -> str | None:
    body = unsign(token)
    email = (body or {}).get("email", "")
    return email if email and email.lower() in allowed_emails() else None


def login_redirect(redirect_uri: str) -> tuple[str, str]:
    """Return (google url, signed state cookie value)."""
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    params = {
        "client_id": os.environ["GOOGLE_CLIENT_ID"], "redirect_uri": redirect_uri, "response_type": "code",
        "scope": "openid email", "state": state, "nonce": nonce, "prompt": "select_account",
    }
    return AUTH_URL + "?" + urllib.parse.urlencode(params), sign({"state": state, "nonce": nonce}, 600)


def exchange_code(code: str, redirect_uri: str) -> dict:
    """Trade the one-time code for tokens, directly with Google over TLS."""
    data = urllib.parse.urlencode({
        "code": code, "client_id": os.environ["GOOGLE_CLIENT_ID"],
        "client_secret": os.environ["GOOGLE_CLIENT_SECRET"], "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }).encode()
    req = urllib.request.Request(TOKEN_URL, data=data, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as err:
        raise AuthError(f"Google refused the sign-in (HTTP {err.code})") from None
    except (urllib.error.URLError, ValueError):
        raise AuthError("Could not reach Google") from None


def verified_email(tokens: dict, nonce: str) -> str:
    """Check the ID token. It came straight from Google's token endpoint over TLS, so its signature
    need not be re-checked (OpenID Connect Core 3.1.3.7); the claims still are."""
    try:
        payload = tokens["id_token"].split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (KeyError, IndexError, ValueError):
        raise AuthError("Google sent no usable identity") from None
    if claims.get("iss") not in ISSUERS or claims.get("aud") != os.environ.get("GOOGLE_CLIENT_ID"):
        raise AuthError("Identity was not issued for this site")
    if claims.get("exp", 0) < time.time() or not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
        raise AuthError("Sign-in expired or was replayed")
    if not claims.get("email_verified"):
        raise AuthError("Google account e-mail is not verified")
    return str(claims.get("email", "")).lower()
