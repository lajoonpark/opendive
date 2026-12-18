"""Sign in with ChatGPT (plan usage) for the hand-off: OpenID Connect with PKCE and a loopback callback.

The contract (developers.openai.com/siwc/token-sharing-open-source/sign-in, read 2026-12-16):
  * authorize at AUTHORIZE, exchange the code at TOKEN (form-encoded), both under auth.openai.com
  * the first sign-in registers this app: client_id = "dynamic_agent_client" with `ext_agent_host_id` (an opaque id
    for this Mac, never an email or user id: "urn:uuid:" + a UUIDv4, made once and kept before the first sign-in) and `agent_name_hint` ("OpenDive"); the callback brings the issued
    client id ("oaiapp_..."), which is kept and used for later sign-ins and refreshes
  * redirect: http://127.0.0.1:<port>/auth/callback (127.0.0.1, never "localhost"); the listener starts before the
    browser opens; later sign-ins may use another port, nothing else may change
  * scopes: openid profile email offline_access resource.invoke chatgpt.tokens.use.direct; plan usage is granted
    only when the token response's scope has chatgpt.tokens.use.direct
  * PKCE S256, fresh state / nonce / verifier per attempt; resource = https://api.openai.com/v1
  * access tokens last an hour, refresh tokens 30 days (each refresh gives a new one)
The tokens are kept in the Keychain (fastcu.keychain.CHATGPT), never logged.

Not verified here: the ID token's signature (no RSA in the standard library). Nothing depends on it: the email is
shown in the settings window only, and every request is authorised by the access token itself.

NOT YET RUN against the real service: the first sign-in on the Mac is the test.
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import http.server
import json
import secrets as pysecrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .. import keychain as K

AUTHORIZE = "https://auth.openai.com/api/accounts/authorize"
TOKEN = "https://auth.openai.com/api/accounts/oauth/token"
DISCOVERY = "https://auth.openai.com/.well-known/openid-configuration"
RESOURCE = "https://api.openai.com/v1"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
DYNAMIC = "dynamic_agent_client"
APP_NAME = "OpenDive"
PORT = 1455
CALLBACK = "/auth/callback"
REFRESH_EARLY_S = 120                   # refresh this long before the access token expires
SIGNIN_TIMEOUT_S = 300

DONE_PAGE = """<!doctype html><meta charset="utf-8"><title>OpenDive</title>
<style>body{font:15px -apple-system,system-ui,sans-serif;display:grid;place-items:center;height:90vh;color:#222}
@media(prefers-color-scheme:dark){body{background:#1e1e1e;color:#eee}}</style>
<div><h2 style="font-weight:600">%s</h2><p>%s</p></div>"""


class SignInError(RuntimeError):
    """The sign-in did not work (the message is for the person; never a token)."""


def _b64url(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def pkce() -> tuple[str, str]:
    verifier = _b64url(pysecrets.token_bytes(48))
    return verifier, _b64url(hashlib.sha256(verifier.encode("ascii")).digest())


def jwt_claims(token: str) -> dict:
    """The claims of a JWT WITHOUT checking its signature (display only, see the module docstring)."""
    try:
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (IndexError, ValueError):
        return {}


def authorize_url(client_id: str, host_id: str, redirect: str, state: str, nonce: str, challenge: str,
                  login_hint: str = "") -> str:
    q = {"client_id": client_id, "response_type": "code", "redirect_uri": redirect, "scope": SCOPES,
         "resource": RESOURCE, "state": state, "nonce": nonce, "code_challenge_method": "S256",
         "code_challenge": challenge, "ext_agent_host_id": host_id, "agent_name_hint": APP_NAME}
    if login_hint:
        q["login_hint"] = login_hint
    return AUTHORIZE + "?" + urllib.parse.urlencode(q)


def _post_form(url: str, form: dict, opener=None) -> dict:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(form).encode("ascii"), method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    req.add_header("Accept", "application/json")
    try:
        with (opener or urllib.request.urlopen)(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read() or b"{}")
        except ValueError:
            err = {}
        code = err.get("error") if isinstance(err.get("error"), str) else (err.get("error") or {}).get("code", "")
        raise SignInError(f"OpenAI answered {e.code}" + (f" ({code})" if code else "")) from None
    except (urllib.error.URLError, OSError, http.client.HTTPException):
        raise SignInError("no connection to OpenAI") from None
    except ValueError:
        raise SignInError("OpenAI's answer could not be read") from None


def session_from_tokens(tok: dict, client_id: str, host_id: str, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    scopes = str(tok.get("scope") or "").split()
    claims = jwt_claims(tok.get("id_token") or "")
    return {"client_id": client_id, "host_id": host_id, "access_token": tok.get("access_token") or "",
            "refresh_token": tok.get("refresh_token") or "", "id_token": tok.get("id_token") or "",
            "expires_at": now + float(tok.get("expires_in") or 3600), "scopes": scopes,
            "plan": PLAN_SCOPE in scopes, "email": claims.get("email") or "", "sub": claims.get("sub") or ""}


HOST_ID_FORMS = ("urn:uuid:", "urn:ietf:params:oauth:jwk-thumbprint:", "did:key:")


def new_host_id() -> str:
    """This Mac's `ext_agent_host_id`: a UUIDv4 as urn:uuid:..., made once and kept (one of the three forms the
    token-sharing docs accept: urn:ietf:params:oauth:jwk-thumbprint:..., urn:uuid:..., did:key:...)."""
    import uuid
    return "urn:uuid:" + str(uuid.uuid4())


def host_id_ok(h: str) -> bool:
    return bool(h) and any(h.startswith(p) and len(h) > len(p) for p in HOST_ID_FORMS)


def save(sess: dict, st=None) -> None:
    (st or K.store()).set(K.CHATGPT, json.dumps(sess))


def status(st=None) -> dict:
    """What the settings window shows: {"signed_in", "email", "plan"} (never a token)."""
    s = K.chatgpt_session(st)
    if not s or not s.get("refresh_token"):
        return {"signed_in": False, "email": "", "plan": False}
    return {"signed_in": True, "email": s.get("email") or "", "plan": bool(s.get("plan"))}


def access_token(st=None, opener=None, now: float | None = None) -> str:
    """A valid access token (refreshed when it is about to expire). Raises SignInError when signed out."""
    st = st or K.store()
    s = K.chatgpt_session(st)
    if not s or not s.get("refresh_token"):
        raise SignInError("not signed in to ChatGPT")
    now = time.time() if now is None else now
    if s.get("access_token") and float(s.get("expires_at") or 0) - REFRESH_EARLY_S > now:
        return s["access_token"]
    tok = _post_form(TOKEN, {"grant_type": "refresh_token", "refresh_token": s["refresh_token"],
                             "client_id": s.get("client_id") or DYNAMIC, "resource": RESOURCE}, opener)
    if not tok.get("access_token"):
        raise SignInError("the ChatGPT sign-in has ended; sign in again")
    new = session_from_tokens({**{"refresh_token": s["refresh_token"], "id_token": s.get("id_token", ""),
                                  "scope": " ".join(s.get("scopes") or [])}, **tok},
                              s.get("client_id") or DYNAMIC, s.get("host_id") or "", now)
    if not new["email"]:
        new["email"], new["sub"] = s.get("email", ""), s.get("sub", "")
    save(new, st)
    return new["access_token"]


def sign_out(st=None, opener=None) -> None:
    """Revoke the refresh token at OpenAI (best effort), then forget the sign-in (the host id is kept)."""
    st = st or K.store()
    s = K.chatgpt_session(st) or {}
    if s.get("refresh_token"):
        try:
            with (opener or urllib.request.urlopen)(DISCOVERY, timeout=10) as r:
                rev = json.loads(r.read() or b"{}").get("revocation_endpoint")
            if rev:
                _post_form(rev, {"token": s["refresh_token"], "token_type_hint": "refresh_token",
                                 "client_id": s.get("client_id") or DYNAMIC}, opener)
        except Exception:
            pass
    keep = {k: s[k] for k in ("client_id", "host_id") if s.get(k)}
    if keep:
        save(keep, st)
    else:
        st.delete(K.CHATGPT)


class SignIn:
    """One sign-in attempt. start() -> the URL to open in the browser; the result comes to on_done(ok, message)
    on the listener's thread once the browser comes back (or after SIGNIN_TIMEOUT_S)."""

    def __init__(self, on_done, st=None, opener=None, port: int = PORT):
        self.on_done, self.st, self.opener, self.port = on_done, st or K.store(), opener, port
        prev = K.chatgpt_session(self.st) or {}
        self.client_id = prev.get("client_id") or DYNAMIC
        self.host_id = prev.get("host_id") or ""
        if not host_id_ok(self.host_id):
            # chosen and kept before the first sign-in, in a form OpenAI accepts (an earlier random string got
            # "Invalid authorize request ... ext_agent_host_id" on the owner's Mac, 12-17)
            self.host_id = new_host_id()
            try:
                save({**prev, "host_id": self.host_id}, self.st)
            except K.SecretError:
                pass
        self.state, self.nonce = _b64url(pysecrets.token_bytes(24)), _b64url(pysecrets.token_bytes(24))
        self.verifier, self.challenge = pkce()
        self.server = None
        self.finished = False
        self.result: tuple[bool, str] | None = None
        self.lock = threading.Lock()

    def start(self) -> str:
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                u = urllib.parse.urlparse(self.path)
                if u.path != CALLBACK:
                    self.send_response(404)
                    self.end_headers()
                    return
                ok, msg = outer.callback(dict(urllib.parse.parse_qsl(u.query)))
                body = (DONE_PAGE % (("You're signed in", "OpenDive can use your ChatGPT plan. You can close this tab.")
                                     if ok else ("Sign-in didn't finish", msg))).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                threading.Thread(target=outer.close, daemon=True).start()

            def log_message(self, *a):          # nothing in the log (the query holds the code)
                pass

        for port in (self.port, 0):             # 1455 first, else any free port (only the port may vary)
            try:
                self.server = http.server.HTTPServer(("127.0.0.1", port), Handler)
                break
            except OSError:
                if port == 0:
                    raise SignInError("could not open the sign-in callback on this Mac") from None
        self.redirect = f"http://127.0.0.1:{self.server.server_address[1]}{CALLBACK}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        threading.Timer(SIGNIN_TIMEOUT_S, self.timeout).start()
        return authorize_url(self.client_id, self.host_id, self.redirect, self.state, self.nonce, self.challenge)

    def callback(self, q: dict) -> tuple[bool, str]:
        with self.lock:
            if self.finished:
                # a second visit (the browser retries, or the page is reloaded): the same answer as the first
                return self.result or (False, "This sign-in already finished. Start again from OpenDive's settings.")
            self.finished = True
        try:
            if q.get("error"):
                raise SignInError("ChatGPT did not allow the sign-in" + (
                    f" ({q.get('error_description') or q['error']})" if q.get("error") != "access_denied" else ""))
            if q.get("state") != self.state:
                raise SignInError("the sign-in answer did not match this attempt")
            if not q.get("code"):
                raise SignInError("ChatGPT sent no sign-in code")
            issued = q.get("client_id") or self.client_id
            tok = _post_form(TOKEN, {"grant_type": "authorization_code", "client_id": issued, "code": q["code"],
                                     "code_verifier": self.verifier, "redirect_uri": self.redirect,
                                     "resource": RESOURCE}, self.opener)
            claims = jwt_claims(tok.get("id_token") or "")
            if claims.get("nonce") and claims["nonce"] != self.nonce:
                raise SignInError("the sign-in answer did not match this attempt")
            sess = session_from_tokens(tok, issued, self.host_id)
            if not sess["refresh_token"]:
                raise SignInError("ChatGPT gave no lasting sign-in")
            save(sess, self.st)
            ok, msg = True, (f"Signed in as {sess['email']}." if sess["email"] else "Signed in.")
            if not sess["plan"]:
                ok, msg = False, ("Signed in, but ChatGPT did not allow plan usage for apps on this account "
                                  "(Plus or Pro is needed).")
        except SignInError as e:
            ok, msg = False, str(e)[:1].upper() + str(e)[1:] + "."
        except Exception as e:  # noqa: BLE001  (never leave the page and Settings without an answer)
            import sys
            print(f"chatgpt sign-in: {type(e).__name__} during the code exchange", file=sys.stderr)
            ok, msg = False, f"Something went wrong finishing the sign-in ({type(e).__name__}). Try again."
        self.result = (ok, msg)
        self._done(ok, msg)
        return ok, msg

    def timeout(self) -> None:
        with self.lock:
            if self.finished:
                return
            self.finished = True
        self.close()
        self._done(False, "The sign-in timed out. Try again.")

    def cancel(self) -> None:
        with self.lock:
            self.finished = True
        self.close()

    def close(self) -> None:
        if self.server is not None:
            try:
                self.server.shutdown()
                self.server.server_close()
            except Exception:
                pass
            self.server = None

    def _done(self, ok: bool, msg: str) -> None:
        try:
            self.on_done(ok, msg)
        except Exception:
            pass
