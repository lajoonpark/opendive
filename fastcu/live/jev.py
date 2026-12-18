"""Jev (TypeSafe AI's cloud model) as Kinglet's "which" step, behind the same BigModel interface as D1Which.

Kinglet acts in two steps: a 23M model on this Mac decides WHEN the words are enough and shortlists the
on-screen actions, then a 2B model picks WHICH one. Jev answers typed questions (one choice out of up to 255
options, with a probability for each), so it can take the second step: the screen's shortlisted actions plus
"wait / hand off / none of these" become one Choice question about what was heard. Timing, the clicks and
the typing stay on this Mac.

What leaves the Mac while Jev is on: the words heard for the current step, the front app, window title and
focused element, and the text of the shortlisted actions. No audio and no screenshots.

When Jev can't answer (no key, offline, an error, slower than TIMEOUT_S), the 2B on this Mac answers that
moment instead, so a network problem never leaves a command hanging.

API (docs.typesafe.ai, 2026-12-16): POST https://api.typesafe.ai/v1/systemone, Authorization: Bearer KEY,
{"state", "model", "questions": {id: {"type": "choice", "instructions", "criteria": {name: description}}}}
-> {"model", "answers": {id: {"choice", "probabilities": {name: p}, "confidence"}}, "usage"}.
"""
from __future__ import annotations

import json
import ssl
import threading
import time
import urllib.error
import urllib.request
from dataclasses import replace

from ..schema import NONE, NOT_YET, HANDOFF, SPECIALS, Context
from .policy import row_from_scores

API = "https://api.typesafe.ai/v1/systemone"
DEFAULT_MODEL = "jev-latest"
TIMEOUT_S = 2.5          # past this the 2B on this Mac answers the moment (the person is mid-sentence)
MAX_OPTIONS = 255        # Jev's limit for one Choice question
QUESTION = "action"
INSTRUCTIONS = (
    "A person is speaking a command to their Mac, word by word. Given what is on screen and the words heard "
    "so far, pick the one on-screen action that does what they asked. Pick Wait if the words so far are not "
    "a finished instruction yet (more words are likely coming). Pick Hand off if it needs planning or several "
    "steps. Pick None of these if it is finished but no listed action does it.")
SPECIAL_NAMES = {NOT_YET: "Wait", HANDOFF: "Hand off", NONE: "None of these"}
SPECIAL_DESC = {
    NOT_YET: "The instruction is not finished yet.",
    HANDOFF: "This needs planning or several steps, not one direct action.",
    NONE: "The instruction is finished, but no listed action does it.",
}


class JevError(RuntimeError):
    """Jev did not answer; the message is short and safe to show (it never holds the key)."""


def question(context: Context, pending: str) -> tuple[dict, dict]:
    """(request body without the model, option name -> candidate id or special). Names are the candidates'
    own text, numbered only when two read the same, so Jev reads the screen as the person sees it."""
    names: dict[str, str] = {}
    criteria: dict[str, str | None] = {}
    for c in context.candidates[: MAX_OPTIONS - len(SPECIALS)]:
        base = c.render()
        name, n = base, 2
        while name in names or name in SPECIAL_NAMES.values():
            name, n = f"{base} ({n})", n + 1
        names[name] = c.id
        criteria[name] = None
    for s in SPECIALS:
        names[SPECIAL_NAMES[s]] = s
        criteria[SPECIAL_NAMES[s]] = SPECIAL_DESC[s]
    state = f'{context.line()}\nHeard so far: "{pending}"'
    body = {"state": state, "questions": {QUESTION: {"type": "choice", "instructions": INSTRUCTIONS,
                                                     "criteria": criteria}}}
    return body, names


def _post(url: str, body: dict, key: str, timeout: float) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "OpenDive"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context()) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read().decode()).get("error")
            detail = detail.get("message") if isinstance(detail, dict) else detail
        except Exception:
            detail = ""
        why = {401: "the TypeSafe key was not accepted", 403: "this TypeSafe key can't use Jev",
               429: "TypeSafe says too many requests; try again in a moment"}.get(e.code, f"TypeSafe answered {e.code}")
        raise JevError(why + (f" ({str(detail)[:120]})" if detail and e.code not in (401,) else "")) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, TimeoutError) or "timed out" in str(reason):
            raise JevError("Jev took too long to answer") from None
        raise JevError("can't reach TypeSafe (offline?)") from None
    except ValueError:
        raise JevError("TypeSafe sent an answer that isn't JSON") from None


class JevClient:
    def __init__(self, key_fn, model: str = DEFAULT_MODEL, post=None, url: str = API, timeout: float = TIMEOUT_S):
        """key_fn() -> the TypeSafe key or None (read per call, so a key saved in Settings works at once).
        post(url, body, key, timeout) -> dict: tests pass a fake."""
        self.key_fn, self.model, self.url, self.timeout = key_fn, model, url, timeout
        self.post = post or _post
        self.version = ""

    def choose(self, context: Context, pending: str) -> dict[str, float]:
        """Probability per option id (candidates and the three fixed answers)."""
        key = self.key_fn()
        if not key:
            raise JevError("no TypeSafe key")
        body, names = question(context, pending)
        body["model"] = self.model
        out = self.post(self.url, body, key, self.timeout)
        try:
            probs = out["answers"][QUESTION]["probabilities"]
        except (KeyError, TypeError):
            raise JevError("TypeSafe's answer had no probabilities") from None
        self.version = str(out.get("model") or self.model)
        scores = {i: 0.0 for i in names.values()}
        for name, p in (probs or {}).items():
            if name in names:
                try:
                    scores[names[name]] = float(p)
                except (TypeError, ValueError):
                    pass
        return scores

    def check(self) -> tuple[bool, str]:
        """One tiny question (the Test button). (ok, message for the person)."""
        from ..schema import Candidate
        ctx = Context(id="test", front_app="Finder", candidates=[
            Candidate(id="a", kind="app", text="Spotify"), Candidate(id="b", kind="app", text="Notes")])
        t = time.perf_counter()
        try:
            scores = self.choose(ctx, "open spotify")
        except JevError as e:
            return False, str(e)[:1].upper() + str(e)[1:] + "."
        ms = (time.perf_counter() - t) * 1000
        good = max(scores, key=scores.get) == "a"
        return True, (f"Connected. {self.version} answered in {ms:.0f} ms." if good
                      else f"Connected, but {self.version} picked the wrong answer on a test question.")


class JevWhich:
    """BigModel: Jev when `use` is on (actions.model = "jev") and a key is saved, else (and whenever Jev fails)
    the 2B. The Settings window flips `use` and calls reload_key() while OpenDive runs. The key is read once
    and kept (reading the Keychain costs a process per read; a moment must not pay for it)."""

    def __init__(self, local, client: JevClient | None = None, use: bool = False, read_key=None, log=None):
        self.local = local
        self.read_key = read_key or (lambda: None)
        self._key = None
        self.client = client or JevClient(lambda: self._key)
        self.use = bool(use)
        self.log = log or (lambda s: None)
        self.lock = threading.Lock()
        self.last_error = ""          # the latest failure ("" after a good answer): Settings shows it
        self.last_ms: float | None = None
        self.calls = self.fallbacks = 0
        self.reload_key()

    def reload_key(self) -> None:
        try:
            self._key = self.read_key() or None
        except Exception:
            self._key = None

    def has_key(self) -> bool:
        return bool(self.client.key_fn())

    # D1Which's extras, for the start-up line and the warm-up
    merged = property(lambda self: getattr(self.local, "merged", None))
    load_s = property(lambda self: getattr(self.local, "load_s", None))

    def on(self) -> bool:
        try:
            return self.use and bool(self.client.key_fn())
        except Exception:
            return False

    def warm_up(self, context: Context | None = None) -> float:
        if self.on():                 # nothing to warm on this Mac; the 2B warms again when Kinglet is picked
            return 0.0
        return self.local.warm_up(context) if hasattr(self.local, "warm_up") else 0.0

    def score(self, context: Context, pending: str, shortlist: list[str] | None) -> dict:
        if not self.on():
            return self.local.score(context, pending, shortlist)
        ctx = context
        if shortlist is not None:
            keep = set(shortlist)
            ctx = replace(context, candidates=[c for c in context.candidates if c.id in keep])
        t = time.perf_counter()
        try:
            scores = self.client.choose(ctx, pending)
        except Exception as e:
            msg = str(e) if isinstance(e, JevError) else f"Jev failed ({type(e).__name__})"
            with self.lock:
                self.fallbacks += 1
                changed, self.last_error = msg != self.last_error, msg
            if changed:
                self.log(f"jev: {msg}; Kinglet on this Mac answers instead")
            return self.local.score(context, pending, shortlist)
        with self.lock:
            self.calls += 1
            self.last_ms = (time.perf_counter() - t) * 1000
            if self.last_error:
                self.log("jev: answering again")
            self.last_error = ""
        row = row_from_scores(scores, [c.id for c in ctx.candidates])
        row["slot_p"] = {c.id: scores[c.id] for c in ctx.candidates if c.slots}
        row["by"] = "jev"
        return row

    def status(self) -> dict:
        with self.lock:
            return {"on": self.on(), "error": self.last_error, "ms": self.last_ms, "calls": self.calls,
                    "fallbacks": self.fallbacks, "version": self.client.version}
