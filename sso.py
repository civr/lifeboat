"""Signing in with OpenID Connect: Keystone, or any other provider.

Authorization code flow with PKCE, state and nonce. PyJWT checks the ID token. The Lifeboat password always
keeps working next to it: when the provider itself is down, you need Lifeboat to get it back."""
import base64
import hashlib
import json
import secrets
import time
import urllib.error
import urllib.request
from urllib.parse import quote, urlencode, urlsplit

import jwt

import db
from pve import PVEError

ALGORITHMS = ["RS256", "RS384", "RS512", "PS256", "ES256", "ES384", "EdDSA"]  # never "none" or a shared secret
WAIT = 600  # seconds to complete a sign-in
pending = {}  # state -> what belongs to this sign-in


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None  # a redirect would take the client secret to another address


opener = urllib.request.build_opener(NoRedirect)


def saved():
    return json.loads(db.setting("sso", "null"))


def config():
    """The settings, but only while single sign-on is turned on."""
    c = saved()
    return c if c and c.get("enabled", True) else None


def http_json(url, data=None, headers=None):
    if urlsplit(url).scheme not in ("http", "https"):
        raise PVEError(f"Not a web address: {url}", 400)
    request = urllib.request.Request(url, urlencode(data).encode() if data else None, {"Accept": "application/json", **(headers or {})})
    try:
        with opener.open(request, timeout=10) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            body = json.load(e)
            text = body.get("error_description") or body.get("error")
        except (ValueError, AttributeError):
            text = None
        raise PVEError(f"The sign-in provider answered: {text or e}", 400)
    except (OSError, ValueError) as e:
        raise PVEError(f"Cannot reach the sign-in provider at {url}: {e}", 400)


def discover(issuer):
    found = http_json(issuer.rstrip("/") + "/.well-known/openid-configuration")
    if not isinstance(found, dict) or found.get("issuer", "").rstrip("/") != issuer.rstrip("/"):
        raise PVEError(f"This provider calls itself {found.get('issuer') if isinstance(found, dict) else 'something else'}. "
                       "Enter exactly that address.", 400)
    if not all(found.get(k) for k in ("authorization_endpoint", "token_endpoint", "jwks_uri")):
        raise PVEError("This provider does not offer OpenID Connect sign-in", 400)
    return found


def redirect_uri(c):
    return c["public_url"] + "/api/sso/callback"


def start():
    """Returns the address of the provider and a secret for this browser."""
    c = config()
    if not c:
        raise PVEError("Single sign-on is not set up", 404)
    provider = discover(c["issuer"])
    for key in [k for k, v in list(pending.items()) if v["at"] < time.time() - WAIT]:
        pending.pop(key, None)
    if len(pending) > 1000:
        raise PVEError("Too many sign-ins at once. Try again in a few minutes.", 429)
    state, browser, verifier, nonce = (secrets.token_urlsafe(32) for _ in range(4))
    pending[state] = {"at": time.time(), "browser": browser, "verifier": verifier, "nonce": nonce, "provider": provider}
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return provider["authorization_endpoint"] + ("&" if "?" in provider["authorization_endpoint"] else "?") + urlencode({
        "response_type": "code", "client_id": c["client_id"], "redirect_uri": redirect_uri(c),
        "scope": "openid profile email groups" if c["provider"] == "keystone" else c["scope"],
        "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256"}), browser


def finish(state, code, browser):
    """Checks the answer of the provider. Returns the person, or raises."""
    c, mine = config(), pending.pop(state or "", None)
    if not c or not mine or mine["at"] < time.time() - WAIT or not secrets.compare_digest(mine["browser"], browser or ""):
        raise PVEError("This sign-in expired or was started in another browser. Try again.", 400)
    provider = mine["provider"]
    basic = base64.b64encode(f"{quote(c['client_id'], safe='')}:{quote(c['client_secret'], safe='')}".encode()).decode()
    token = http_json(provider["token_endpoint"], {"grant_type": "authorization_code", "code": code,
                      "redirect_uri": redirect_uri(c), "code_verifier": mine["verifier"]}, {"Authorization": f"Basic {basic}"})
    raw = token.get("id_token", "")
    try:
        keys = jwt.PyJWKSet.from_dict(http_json(provider["jwks_uri"]))
        kid = jwt.get_unverified_header(raw).get("kid")
        key = next((k for k in keys.keys if k.key_id == kid), None) if kid else keys.keys[0]
        if key is None:
            raise jwt.InvalidKeyError("unknown signing key")
        claims = jwt.decode(raw, key, algorithms=[a for a in ALGORITHMS if a == key.algorithm_name], audience=c["client_id"],
                            issuer=provider["issuer"], leeway=30, options={"require": ["exp", "iat", "iss", "aud", "sub"]})
    except jwt.PyJWTError as e:
        raise PVEError(f"The answer of the sign-in provider is not valid: {e}", 400)
    if not secrets.compare_digest(str(claims.get("nonce", "")), mine["nonce"]):
        raise PVEError("The answer of the sign-in provider belongs to another sign-in", 400)
    groups = claims.get(c["claim"])
    if groups is None and provider.get("userinfo_endpoint") and token.get("access_token"):
        info = http_json(provider["userinfo_endpoint"], headers={"Authorization": f"Bearer {token['access_token']}"})
        if info.get("sub") == claims["sub"]:
            groups = info.get(c["claim"])
    groups = [groups] if isinstance(groups, str) else groups if isinstance(groups, list) else []
    name = claims.get("name") or claims.get("preferred_username") or claims.get("email") or claims["sub"]
    # Keystone can also give the role itself: Groups > the group > Lifeboat.
    given = claims.get("roles") if c["provider"] == "keystone" else None
    given = given if isinstance(given, list) else []
    # The highest role counts. An account at the provider alone is not enough to get in.
    role = next((r for r, key in (("admin", "group"), ("operator", "operator_group"), ("viewer", "viewer_group"))
                 if r in given or (c.get(key) and c[key] in groups)), None)
    if not role:
        raise PVEError(f"{name} has no role or group that may use Lifeboat", 403)
    return {"name": str(name), "role": role, "sub": claims["sub"], "id_token": raw}


def logout_url(id_token):
    c = config()
    try:
        end = c and discover(c["issuer"]).get("end_session_endpoint")
    except PVEError:
        return None  # signed out of Lifeboat is what counts
    if not end:
        return None
    return end + ("&" if "?" in end else "?") + urlencode({"id_token_hint": id_token, "client_id": c["client_id"],
                                                          "post_logout_redirect_uri": c["public_url"] + "/"})
