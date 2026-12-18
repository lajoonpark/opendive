"""Jev (TypeSafe) as the "which" step: the question it is asked, the answer mapped back, fall-back to the 2B,
the Settings switch and key. No network: the HTTP call is a fake."""
import json

import pytest

from fastcu import keychain as K
from fastcu import settings as ST
from fastcu.live import jev as J
from fastcu.schema import HANDOFF, NONE, NOT_YET, Candidate, Context
from fastcu.ui import prefs as P


def ctx():
    return Context(id="c1", front_app="Spotify", window_title="Spotify Premium", candidates=[
        Candidate(id="m1", kind="menu", text="File > New Playlist", app="Spotify"),
        Candidate(id="e1", kind="element", text="Play", app="Spotify"),
        Candidate(id="e2", kind="element", text="Play", app="Spotify"),     # same text: numbered
        Candidate(id="a1", kind="app", text="Notes"),
    ])


class Local:
    def __init__(self):
        self.calls = 0

    def score(self, context, pending, shortlist):
        self.calls += 1
        return {"best_cand": "local", "fixed": {}}

    def warm_up(self, context=None):
        return 12.0


def fake_post(answer_for):
    seen = []

    def post(url, body, key, timeout):
        seen.append((url, body, key, timeout))
        crit = body["questions"][J.QUESTION]["criteria"]
        return {"model": "jev-1.14.0", "answers": {J.QUESTION: {"type": "choice", "choice": answer_for,
                "probabilities": {n: (0.9 if n == answer_for else 0.1 / (len(crit) - 1)) for n in crit}}}}
    post.seen = seen
    return post


def test_question_names_the_screen_as_the_person_sees_it():
    body, names = J.question(ctx(), "play the")
    crit = body["questions"]["action"]["criteria"]
    assert body["questions"]["action"]["type"] == "choice"
    assert "Front app: Spotify" in body["state"] and 'Heard so far: "play the"' in body["state"]
    assert names["On screen: Play [Spotify]"] == "e1" and names["On screen: Play [Spotify] (2)"] == "e2"
    assert {names["Wait"], names["Hand off"], names["None of these"]} == {NOT_YET, HANDOFF, NONE}
    assert crit["Wait"] and crit["On screen: Play [Spotify]"] is None
    assert len(crit) == 4 + 3


def test_jev_answers_and_the_row_reads_like_the_2b():
    post = fake_post("On screen: Play [Spotify]")
    local = Local()
    w = J.JevWhich(local, use=True, read_key=lambda: "ts-key-0123456789abcdef")
    w.client.post = post
    row = w.score(ctx(), "play", ["e1", "m1"])                       # the shortlist is what Jev sees
    assert row["best_cand"] == "e1" and row["by"] == "jev" and local.calls == 0
    assert abs(row["best_cand_score"] - 0.9) < 1e-9 and set(row["fixed"]) == {NOT_YET, HANDOFF, NONE}
    url, body, key, timeout = post.seen[0]
    assert url == J.API and key == "ts-key-0123456789abcdef" and body["model"] == "jev-latest"
    assert len(body["questions"]["action"]["criteria"]) == 2 + 3
    assert w.status()["on"] and w.status()["version"] == "jev-1.14.0" and w.warm_up() == 0.0


def test_off_no_key_or_failure_falls_back_to_kinglet():
    local, logs = Local(), []
    w = J.JevWhich(local, use=False, read_key=lambda: "ts-key-0123456789abcdef", log=logs.append)
    assert w.score(ctx(), "play", None)["best_cand"] == "local" and w.warm_up() == 12.0
    w.use = True
    w._key = None
    assert not w.on() and w.score(ctx(), "play", None)["best_cand"] == "local"
    w.reload_key()

    def down(*a):
        raise J.JevError("can't reach TypeSafe (offline?)")
    w.client.post = down
    assert w.score(ctx(), "play", None)["best_cand"] == "local"
    assert w.score(ctx(), "play", None)["best_cand"] == "local"
    assert w.status()["error"].startswith("can't reach") and w.fallbacks == 2
    assert len([s for s in logs if "Kinglet" in s]) == 1                 # said once, not per word
    w.client.post = fake_post("Open app: Notes")
    assert w.score(ctx(), "notes", None)["best_cand"] == "a1" and w.status()["error"] == ""


def test_check_reports_a_short_safe_message():
    c = J.JevClient(lambda: "ts-key-0123456789abcdef", post=fake_post("Open app: Spotify"))
    ok, msg = c.check()
    assert ok and msg.startswith("Connected. jev-1.14.0 answered in")

    def denied(*a):
        raise J.JevError("the TypeSafe key was not accepted")
    ok, msg = J.JevClient(lambda: "ts-secret-value-xyz", post=denied).check()
    assert not ok and msg == "The TypeSafe key was not accepted." and "ts-secret" not in msg


class FakeHandoff:
    values = {}

    def reconfigure(self, values):
        return {}

    def status(self):
        return None


def test_settings_switch_key_and_state(tmp_path):
    st = K.MemoryStore()
    w = J.JevWhich(Local(), use=False, read_key=lambda: K.key(K.TYPESAFE_KEY, {}, st)[0])
    w.client.post = fake_post("Open app: Spotify")
    pushed = []
    pr = P.Prefs(push=pushed.append, path=str(tmp_path / "s.toml"), env={}, store=st, actions=w,
                 run_async=lambda fn: fn())
    s = pr.state()["actions"]
    assert (s["chosen"], s["current"]) == ("kinglet", "kinglet") and not s["key"]["saved"]
    pr.command({"cmd": "set", "key": "actions.model", "value": "jev"})
    assert w.use and ST.load(pr.path, env={}).values["actions.model"] == "jev"
    assert pushed[-1]["actions"]["current"] == "kinglet"                 # chosen, but no key yet
    pr.command({"cmd": "save_key", "provider": "typesafe", "value": "ts-key-0123456789abcdef"})
    a = pushed[-1]["actions"]
    assert a["key"]["saved"] and a["current"] == "jev" and w.on()
    assert "ts-key-0123456789abcdef" not in json.dumps(pushed[-1])           # the page never gets the key
    assert "ts-key" not in open(pr.path).read()
    pr.command({"cmd": "remove_key", "provider": "typesafe"})
    assert not w.on() and pushed[-1]["actions"]["current"] == "kinglet"
    pr.command({"cmd": "set", "key": "actions.model", "value": "nope"})
    assert pushed[-1]["flash"]["kind"] == "error"


def test_prefs_without_a_run_shows_what_is_chosen(tmp_path):
    st = K.MemoryStore()
    pr = P.Prefs(path=str(tmp_path / "s.toml"), env={}, store=st)
    pr.command({"cmd": "set", "key": "actions.model", "value": "jev"})
    assert pr.state()["actions"]["current"] == "kinglet"
    st.set(K.TYPESAFE_KEY, "ts-key-0123456789abcdef")
    assert pr.state()["actions"]["current"] == "jev"


def test_typesafe_key_from_the_environment_wins():
    assert K.key(K.TYPESAFE_KEY, {"TYPESAFE_API_KEY": "from-env-0123456789"}, K.MemoryStore()) == (
        "from-env-0123456789", "env")
    assert K.looks_like(K.TYPESAFE_KEY, "sk-ant-api03-0123456789abcdef").startswith("That is an Anthropic key")


def test_make_jev_reads_the_settings(monkeypatch):
    from fastcu.live import __main__ as M
    monkeypatch.setattr(K, "key", lambda name, env=None, st=None: ("ts-key-0123456789abcdef", "env"))
    w = M.make_jev(Local(), {"actions.model": "jev", "actions.jev_model": "jev-1.14"})
    assert w.use and w.client.model == "jev-1.14" and w.on()
    assert M.jev_of(w) is w and M.jev_of(type("O", (), {"_big": w})()) is w and M.jev_of(Local()) is None


@pytest.mark.parametrize("code,word", [(401, "not accepted"), (429, "too many")])
def test_http_errors_are_short(monkeypatch, code, word):
    import io
    import urllib.error
    import urllib.request

    def boom(*a, **k):
        raise urllib.error.HTTPError(J.API, code, "x", {}, io.BytesIO(b'{"error": {"message": "nope"}}'))
    monkeypatch.setattr(urllib.request, "urlopen", boom)
    with pytest.raises(J.JevError, match=word):
        J._post(J.API, {}, "k", 1)
