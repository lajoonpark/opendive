"""fastcu.live.session / speech / trace / __main__: the loop with scripted input on the simulated Mac,
with scripted models (the policy itself is tested in test_live_policy.py)."""
import io
import json

import pytest

from fastcu.live import __main__ as cli
from fastcu.live import hands as H
from fastcu.live import trace as TR
from fastcu.live.macos import MacOps
from fastcu.live.policy import Policy, row_from_scores
from fastcu.live.screen import Capturer
from fastcu.live.session import Session
from fastcu.live.speech import END, STOP, WORD, KeyboardSource, LineSource, VoiceSource, WordEvent
from fastcu.mac import ax
from fastcu.schema import HANDOFF, NONE, NOT_YET, load_commands, load_contexts, validate

from test_live_hands import finder_menubar, finder_window
from fake_macos import World


class Model:
    """pending -> {candidate id or special: score}; everything else low; unknown prefixes wait."""

    def __init__(self, table):
        self.table, self.calls = table, []

    def score(self, context, pending, shortlist=None):
        self.calls.append(pending)
        ids = [c.id for c in context.candidates]
        s = {**{i: -10.0 for i in ids}, NOT_YET: 0.0, HANDOFF: -9.0, NONE: -9.0}
        s.update({k: v for k, v in self.table.get(pending, {NOT_YET: 5.0}).items() if k in s})
        row = row_from_scores(s, ids)
        row["shortlist"] = ids[:32]
        return row


@pytest.fixture
def world(monkeypatch, tmp_path):
    w = World()
    w.add_app("Finder", "com.apple.finder", 400, finder_menubar(), finder_window(), front=True)
    w.launchable["Spotify"] = ("com.spotify.client", 700, None, None)
    w.install(monkeypatch)
    d = tmp_path / "Spotify.app"
    d.mkdir()
    w.installed = [{"name": "Spotify", "path": str(d), "root": str(tmp_path), "bundle_id": "com.spotify.client"}]
    return w


def make(world, tmp_path, small, big, dry_run=True, ask=None, allow=None):
    reader = ax.MacReader()
    out = []
    sess = Session(Policy(Model(small), Model(big)), Capturer(reader, app_scanner=lambda: world.installed),
                   H.Hands(MacOps(reader), allow_apps=allow), trace=TR.Trace(str(tmp_path / "traces")),
                   out=out.append, ask=ask, dry_run=dry_run, settle_s=0)
    return sess, out


NF = "menu:finder.file.new_folder"
TRASH = "menu:finder.finder.empty_trash"


def say(sess, line):
    sess.run(LineSource([line]))


def test_dry_run_decides_and_does_nothing(world, tmp_path):
    sess, out = make(world, tmp_path, {"new folder": {NF: 9.0}}, {"new folder": {NF: 0.9}})
    say(sess, "new folder")
    text = "\n".join(out)
    assert "-> wait" in text and f"-> {NF}" in text and "[dry_run] menu File > New Folder" in text
    assert world.performed == []
    ev = TR.read(sess.trace.path)
    assert [e["event"] for e in ev][:3] == ["capture", "word", "decision"]
    assert {"capture", "word", "decision", "plan", "result", "end"} <= {e["event"] for e in ev}
    assert all("t" in e for e in ev)


def test_execute_acts_and_the_next_step_gets_a_fresh_capture(world, tmp_path):
    small = {"open spotify": {"app:Spotify": 3.0, NOT_YET: 4.0}, "and new folder": {NF: 9.0}}
    big = {"open spotify": {"app:Spotify": 0.9}, "and new folder": {NF: 0.9}}
    sess, out = make(world, tmp_path, small, big, dry_run=False)
    say(sess, "open spotify and new folder")
    assert world.opened == ["Spotify"]                  # decided at "and", one word late
    caps = [e for e in TR.read(sess.trace.path) if e["event"] == "capture"]
    assert [c["front"]["name"] for c in caps] == ["Finder", "Spotify"]
    dec = [e for e in TR.read(sess.trace.path) if e["event"] == "decision" and e["terminal"]]
    assert dec[0]["late"] == "connective" and dec[0]["carry"] == ["and"]
    assert sess.policy.context is None                  # command over: everything reset


def test_confirm_gate_asks_even_when_executing(world, tmp_path):
    small = {"empty the trash": {TRASH: 9.0}}
    big = {"empty the trash": {TRASH: 0.9}}
    asked = []
    sess, out = make(world, tmp_path, small, big, dry_run=False, ask=lambda q: asked.append(q) or False)
    say(sess, "empty the trash")
    assert asked and "irreversible" in asked[0] and world.performed == []
    assert any("[declined]" in o for o in out)
    sess2, _ = make(world, tmp_path, small, big, dry_run=False, ask=lambda q: True)
    say(sess2, "empty the trash")
    assert world.performed == [("Empty Trash…", "AXPress")]


def test_stop_word_and_ctrl_c_drop_everything(world, tmp_path):
    sess, out = make(world, tmp_path, {}, {})
    say(sess, "new folder stop")
    assert any("[stopped: stop word]" in o for o in out) and not any("[dry_run]" in o for o in out)
    sess.on_event(WordEvent(WORD, "new"))
    sess.on_event(WordEvent(STOP))
    assert sess.policy.context is None and sess.words == []
    # "stop" followed by another word is an ordinary word of the command
    m = Model({})
    sess.policy.small = m
    say(sess, "stop the music")
    assert "stop the" in m.calls and "stop the music" in m.calls


def test_handoff_takes_the_rest_of_the_command(world, tmp_path):
    small = {"plan my": {NONE: -9.0, HANDOFF: 1.0, NOT_YET: 5.0}}
    big = {"plan my": {HANDOFF: 0.9}}
    sess, out = make(world, tmp_path, small, big)
    sess.run(LineSource(["plan my and book a trip"]))
    text = "\n".join(out)
    assert "[hand-off] needs reasoning" in text and "'plan my and book a trip'" in text


def test_stale_screen_is_captured_and_decided_again(world, tmp_path, monkeypatch):
    sess, out = make(world, tmp_path, {"new folder": {NF: 9.0}}, {"new folder": {NF: 0.9}}, dry_run=False)
    world.launchable["Notes"] = ("com.apple.Notes", 800, None, None)
    real_plan = sess.hands.plan

    def plan_then_switch(*a, **k):
        p = real_plan(*a, **k)
        if not world.opened:
            ax.MacReader().activate("Notes")             # someone switched apps before the action
        return p
    monkeypatch.setattr(sess.hands, "plan", plan_then_switch)
    say(sess, "new folder")
    assert any(e["event"] == "stale" for e in TR.read(sess.trace.path))
    assert world.performed == []                        # Notes has no New Folder: nothing done
    assert any("screen changed" in o for o in out)


def test_allow_list_blocks(world, tmp_path):
    sess, out = make(world, tmp_path, {"new folder": {NF: 9.0}}, {"new folder": {NF: 0.9}}, dry_run=False,
                     allow={"Spotify"})
    say(sess, "new folder")
    assert world.performed == [] and any("[blocked]" in o for o in out)


def test_keyboard_source_words_backspace_enter_ctrl_c():
    chars = iter("opn\x7fen  spotify\rx\x03")
    ks = KeyboardSource(stream=io.StringIO(""), out=io.StringIO())
    evs = [(e.kind, e.text) for e in ks._read(lambda: next(chars, ""))]
    assert evs == [(WORD, "open"), (WORD, "spotify"), (END, ""), (STOP, "")]
    ks2 = KeyboardSource(stream=io.StringIO("y"), out=io.StringIO())
    assert ks2.ask("ok?") is True


def test_line_source_and_voice_source():
    evs = [(e.kind, e.text) for e in LineSource(["open notes\n", "\n", "go"]).events()]
    assert evs == [(WORD, "open"), (WORD, "notes"), (END, ""), (WORD, "go"), (END, "")]
    from fastcu.live import voice
    assert VoiceSource is voice.VoiceSource          # the real source (tests/test_live_voice.py)


def test_trace_summary_has_no_text_and_export_makes_a_valid_set(world, tmp_path):
    sess, _ = make(world, tmp_path, {"new folder": {NF: 9.0}}, {"new folder": {NF: 0.9}})
    say(sess, "new folder")
    say(sess, "nothing here")
    ev = TR.read(sess.trace.path)
    s = TR.summarize(ev)
    assert s["commands"] == 2 and s["words"] == 4 and s["results"] == {"menu:dry_run": 1}
    blob = json.dumps(s)
    assert "folder" not in blob and "Finder" not in blob and "New Folder" not in blob
    assert s["ms"]["small"]["n"] >= 4
    out = tmp_path / "case"
    assert TR.export(ev, str(out)) == (2, 2)
    cmds = load_commands(str(out / "commands.jsonl"))
    ctx = load_contexts(str(out / "contexts.jsonl"))
    assert validate(cmds, ctx) == [] and cmds[0].steps[0].gold.candidate_ids == [NF]
    assert (out / ".gitignore").read_text().strip().endswith("*")
    assert (tmp_path / "traces" / ".gitignore").exists()


def test_cli_summarize_export_and_no_mac(world, tmp_path, capsys, monkeypatch):
    sess, _ = make(world, tmp_path, {"new folder": {NF: 9.0}}, {"new folder": {NF: 0.9}})
    say(sess, "new folder")
    assert cli.main(["--summarize", sess.trace.path]) == 0
    assert json.loads(capsys.readouterr().out)["commands"] == 1
    assert cli.main(["--export", sess.trace.path, "--out", str(tmp_path / "x")]) == 0
    monkeypatch.setattr("sys.platform", "linux")         # first: on a Mac --voice would really start (models, mic)
    assert cli.main(["--voice"]) == 2
    assert cli.main(["--line"]) == 2                    # not a Mac: explains and exits


def test_route_slot_values_and_their_source_are_printed_before_acting(world, tmp_path):
    WS = "route:web.search"
    sess, out = make(world, tmp_path, {"search the web for cats": {WS: 9.0}}, {"search the web for cats": {WS: 0.9}})
    say(sess, "search the web for cats")
    i = next(i for i, o in enumerate(out) if "[slots]" in o)
    assert out[i] == "  [slots] {'query': 'cats'} (heuristic)"
    assert any("[dry_run]" in o for o in out[i + 1:])
    plan = next(e for e in TR.read(sess.trace.path) if e["event"] == "plan")
    assert plan["slots_source"] == "heuristic" and plan["slots"] == {"query": "cats"}


# ---------------------------------------------------------------- the whenbig policy in the session

from fastcu.live.policy_whenbig import WhenbigPolicy, load_settings  # noqa: E402
from fastcu.live.session import BigAnswer, BigWorker  # noqa: E402

SPOT = "app:Spotify"
FIN = "app:Finder"            # the second step: on the Spotify screen (no Finder menus there)
WB_SMALL = {"open spotify": {SPOT: 9.0}, "and open finder": {FIN: 9.0}, "empty the trash": {TRASH: 9.0}}
WB_BIG = {"open spotify": {SPOT: 0.9, NOT_YET: 0.01}, "and open finder": {FIN: 0.9, NOT_YET: 0.01},
          "open": {NOT_YET: 0.9}, "and": {NOT_YET: 0.9}, "and open": {NOT_YET: 0.9},
          "empty the trash": {TRASH: 0.9, NOT_YET: 0.5}}


def make_wb(world, tmp_path, launch=None, dry_run=False, ask=None, big=None):
    reader = ax.MacReader()
    out = []
    pol = WhenbigPolicy(Model(WB_SMALL), big or Model(WB_BIG), load_settings("balanced", "95", fast_path=False, pair="v2"), launch=launch)
    sess = Session(pol, Capturer(reader, app_scanner=lambda: world.installed),
                   H.Hands(MacOps(reader), allow_apps=None), trace=TR.Trace(str(tmp_path / "traces")),
                   out=out.append, ask=ask, dry_run=dry_run, settle_s=0)
    return sess, out


def test_whenbig_session_acts_mid_sentence_and_says_so(world, tmp_path):
    sess, out = make_wb(world, tmp_path)
    say(sess, "open spotify and open finder")
    text = "\n".join(out)
    assert world.opened == ["Spotify", "Finder"]
    line = next(o for o in out if "-> app:Spotify" in o)
    assert "gate open" in line and "2B: app:Spotify" in line and "ACTED ON ITS OWN" in line and "late" not in line
    assert "gate closed" in text                          # "open": the 2B is not asked
    ev = TR.read(sess.trace.path)
    fires = [e for e in ev if e["event"] == "fire"]
    assert [(f["candidate"], f["deciding_word"], f["own"], f["words_after"]) for f in fires][0] == (SPOT, 2, True, 0)
    assert fires[0]["word_to_action_ms"] is not None and fires[0]["word_to_action_ms"] >= 0
    s = TR.summarize(ev)
    assert s["earliness"]["actions"] == 2 and s["earliness"]["own"] == 2 and s["earliness"]["own_share"] == 1.0
    assert s["earliness"]["big_calls"] >= 2 and s["earliness"]["stale_answers_dropped"] == 0
    assert "spotify" not in json.dumps(s).lower()


def test_whenbig_session_async_answer_after_the_connective_still_fires(world, tmp_path):
    """Deterministic async: the test plays the worker. The answer for 'open spotify' arrives after
    'and' was heard; it still fires, and 'and' starts the next step on a fresh capture."""
    import queue
    started = []
    sess, out = make_wb(world, tmp_path, launch=started.append)
    sess.events = queue.Queue()
    for w in ["open", "spotify", "and"]:
        sess.dispatch(WordEvent(WORD, w))
    assert world.opened == [] and [m.pending for m in started] == ["open spotify"]
    m = started[0]
    sess.dispatch(BigAnswer(m, sess.policy.big.score(m.context, m.pending), 400.0))
    assert world.opened == ["Spotify"]
    caps = [e for e in TR.read(sess.trace.path) if e["event"] == "capture"]
    assert len(caps) == 2                                # "and" re-heard on a fresh screen
    fire = next(e for e in TR.read(sess.trace.path) if e["event"] == "fire")
    assert fire["own"] and fire["deciding_word"] == 2 and fire["words_after"] == 1
    for w in ["open", "finder"]:
        sess.dispatch(WordEvent(WORD, w))
    m2 = started[-1]
    assert m2.pending == "and open finder"
    sess.dispatch(WordEvent(END))
    assert sess.ending and sess.policy.waiting()
    sess.dispatch(WordEvent(WORD, "next"))                # a new command waits for this one to end
    assert sess.deferred
    sess.dispatch(BigAnswer(m2, sess.policy.big.score(m2.context, m2.pending), 400.0))
    assert not sess.ending and sess.policy.context is None
    assert world.opened == ["Spotify", "Finder"]


def test_whenbig_session_drops_a_stale_answer(world, tmp_path):
    import queue
    started = []
    sess, out = make_wb(world, tmp_path, launch=started.append)
    sess.events = queue.Queue()
    sess.dispatch(WordEvent(WORD, "open"))
    sess.dispatch(WordEvent(WORD, "spotify"))
    sess.dispatch(WordEvent(STOP))                       # Ctrl-C: the pending step is reset
    m = started[0]
    sess.dispatch(BigAnswer(m, sess.policy.big.score(m.context, m.pending), 400.0))
    assert world.opened == [] and any("too late: dropped" in o for o in out)
    assert TR.summarize(TR.read(sess.trace.path))["earliness"]["stale_answers_dropped"] == 1


class SlowBig(Model):
    """A 2B that takes 50 ms (Event.wait: the fake Mac patches time.sleep away)."""

    def score(self, context, pending, shortlist=None):
        import threading
        threading.Event().wait(0.05)
        return super().score(context, pending, shortlist)


def test_whenbig_session_async_with_a_real_worker_thread(world, tmp_path):
    import queue
    events = queue.Queue()
    big = SlowBig(WB_BIG)
    sess, out = make_wb(world, tmp_path, launch=BigWorker(big, events), big=big)
    sess.events = events
    sess.run(LineSource(["open spotify and open finder"]))
    assert sess.policy.context is None
    assert world.opened == ["Spotify", "Finder"]
    s = TR.summarize(TR.read(sess.trace.path))
    assert s["commands"] == 1 and s["earliness"]["actions"] == 2


def test_whenbig_session_async_confirmation_is_the_next_word(world, tmp_path):
    import queue
    events = queue.Queue()
    big = SlowBig(WB_BIG)
    sess, out = make_wb(world, tmp_path, launch=BigWorker(big, events), big=big)
    sess.events = events
    sess.run(LineSource(["empty the trash", "y"]))
    assert world.performed == [("Empty Trash…", "AXPress")]
    conf = [e for e in TR.read(sess.trace.path) if e["event"] == "confirm"]
    assert conf and conf[0]["answer"] is True
    events2 = queue.Queue()
    sess2, _ = make_wb(world, tmp_path, launch=BigWorker(big, events2), big=big)
    sess2.events = events2
    world.performed.clear()
    sess2.run(LineSource(["empty the trash", "no"]))
    assert world.performed == []
    events3 = queue.Queue()                              # paced: the answer is said after the question
    sess3, out3 = make_wb(world, tmp_path, launch=BigWorker(big, events3), big=big)
    sess3.events = events3
    sess3.run(LineSource(["empty the trash", "yes"], wps=20, eos_s=0.1))
    assert world.performed == [("Empty Trash…", "AXPress")] and sess3.policy.context is None


def test_line_source_paces_words_like_speech():
    slept = []
    evs = list(LineSource(["a b"], wps=2.5, eos_s=0.5, sleep=slept.append).events())
    assert [e.kind for e in evs] == [WORD, WORD, END] and slept == [0.4, 0.4, 0.5]


def test_cli_has_the_whenbig_flags():
    a = cli.build_parser().parse_args([])
    assert (a.policy, a.eagerness, a.gate, a.async_2b, a.pair) == ("whenbig", "eager", "95", False, None)
    assert (cli.DEFAULT_POLICY, cli.DEFAULT_EAGERNESS, cli.DEFAULT_GATE, cli.DEFAULT_PAIR) == ("whenbig", "eager", "95", "v3a")
    a = cli.build_parser().parse_args(["--policy", "endsignal", "--eagerness", "careful", "--gate", "98",
                                       "--async-2b"])
    assert (a.policy, a.eagerness, a.gate, a.async_2b) == ("endsignal", "careful", "98", True)
    assert cli.build_parser().parse_args(["--policy", "old"]).policy == "old"     # the earlier name
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["--eagerness", "reckless"])


class _Loaded:
    """Stands in for brain.BiencWhen / D1Which in a whole `python -m fastcu.live` run."""

    def __init__(self, model):
        self.model, self.merged, self.load_s = model, False, 0.0

    def load(self):
        return self

    def warm_up(self):
        return 0.0

    def score(self, *a):
        return self.model.score(*a)


@pytest.mark.parametrize("extra", [[], ["--async-2b"]])
def test_cli_whole_run_with_the_whenbig_policy(world, tmp_path, monkeypatch, capsys, extra):
    from fastcu.live import brain as B
    monkeypatch.setattr(B, "BiencWhen", lambda *a, **k: _Loaded(Model(WB_SMALL)))
    monkeypatch.setattr(B, "D1Which", lambda *a, **k: _Loaded(SlowBig(WB_BIG)))
    monkeypatch.setattr(B, "check_whenbig_adapter", lambda *a: {})
    from fastcu.live import screen
    real = screen.Capturer
    monkeypatch.setattr(screen, "Capturer", lambda reader, **k: real(reader, app_scanner=lambda: world.installed, **k))
    monkeypatch.setattr("sys.stdin", io.StringIO("open spotify and open finder\n"))
    rc = cli.main(["--line", "--execute", "--slots", "none", "--no-fetch", "--trace-dir", str(tmp_path / "t")] + extra)
    assert rc == 0 and world.opened == ["Spotify", "Finder"]
    err = capsys.readouterr().err
    assert "policy whenbig: eagerness eager" in err and ("2B async" if extra else "2B sync") in err
    trace = next((tmp_path / "t").glob("session-*.jsonl"))
    assert cli.main(["--summarize", str(trace)]) == 0
    s = json.loads(capsys.readouterr().out)
    assert s["config"]["policy"] == "whenbig" and s["config"]["big_mode"] == ("async" if extra else "sync")
    assert s["earliness"]["actions"] == 2 and s["earliness"]["own_share"] == 1.0




def test_a_pause_after_type_in_holds_the_command_for_the_words(world, tmp_path):
    """Owner, 12-17: "type in" ... "how's it going" was two commands (the first typed "in")."""
    import queue
    from fastcu.live import session as SE
    started = []
    sess, out = make_wb(world, tmp_path, launch=started.append)
    sess.events = queue.Queue()
    for w in ["type", "in"]:
        sess.dispatch(WordEvent(WORD, w))
    sess.dispatch(WordEvent(END))
    assert any("[waiting]" in o for o in out) and not sess.ending and sess.policy.pending == "type in"
    timer = sess.events.get(timeout=SE.HOLD_S + 2)       # the hold timer's event (no words came yet in the test)
    assert isinstance(timer, SE._HoldOver)
    for w in ["how", "is", "it", "going"]:
        sess.dispatch(WordEvent(WORD, w))
    assert sess.policy.pending == "type in how is it going"
    sess.dispatch(timer)                                 # words came: the timer ends nothing
    assert sess.policy.pending == "type in how is it going" and sess.heard[:2] == ["type", "in"]
    sess.dispatch(WordEvent(END))                        # the second pause ends it as usual (held once only)
    assert not any("[waiting]" in o for o in out[out.index(next(o for o in out if "[waiting]" in o)) + 1:])


def test_the_hold_ends_the_command_when_nothing_more_is_said(world, tmp_path):
    import queue
    from fastcu.live import session as SE
    sess, out = make_wb(world, tmp_path, launch=lambda m: None)
    sess.events = queue.Queue()
    for w in ["search", "for"]:
        sess.dispatch(WordEvent(WORD, w))
    sess.dispatch(WordEvent(END))
    assert sess.hold_used
    sess.dispatch(SE._HoldOver(sess.hold_token))
    ends = [e for e in TR.read(sess.trace.path) if e["event"] == "end"]
    assert sess.ending or ends                           # it ended (or waits for the 2B's last answer)


def test_other_commands_are_not_held_and_noise_is_not_a_command(world, tmp_path):
    from fastcu.live import session as SE
    assert SE.slot_opener("type in") and SE.slot_opener("and search for") and not SE.slot_opener("type hello")
    assert not SE.slot_opener("open spotify")
    assert SE.noise("m") and SE.noise("mm") and SE.noise("um okay") and not SE.noise("open notes")
    sess, out = make_wb(world, tmp_path)
    say(sess, "m")
    assert world.opened == [] and any("is not a command" in o for o in out)


def test_the_rest_of_a_split_sentence_picks_no_menu_item_on_its_own(world, tmp_path):
    """Owner, 12-18: pauses split the sentence; every piece did nothing, then "and put it in a note" picked
    Terminal's Shell > Export Text As...."""
    import os
    import time as _t
    from types import SimpleNamespace as NS
    from fastcu.live import session as SE
    sess, out = make_wb(world, tmp_path)
    say(sess, "m")                                       # a command that did nothing
    assert sess.prev_nothing_t is not None
    sess.words = ["and", "put", "it", "in", "a", "note"]
    assert sess.split_rest()
    ran = []
    sess.hands = NS(plan=lambda *a, **k: ran.append("plan"), execute=lambda *a, **k: ran.append("execute"))
    sess.screen = NS(candidate=lambda cid: NS(kind="menu", id=cid))
    sess._act(NS(answer="menu:shell.export", pending="and put it in a note"))
    assert ran == [] and any("rest of a sentence" in o for o in out)
    sess.words = ["put", "it", "in", "a", "note"]        # no connective: an ordinary command
    assert not sess.split_rest()
    sess.words = ["and", "open", "notes"]
    sess.prev_nothing_t = _t.monotonic() - SE.FOLLOW_S - 1   # long after: a new command
    assert not sess.split_rest()
    sess.prev_nothing_t = None                           # the one before acted: "and play drake" may act
    assert not sess.split_rest()


@pytest.mark.parametrize("answer,yes", [("do it", True), ("go ahead", True), ("yeah", True), ("sure", True),
                                        ("okay", True), ("confirm", True), ("do not", False), ("nope", False)])
def test_a_spoken_confirmation_takes_the_usual_yes_words(world, tmp_path, answer, yes):
    """Owner, 12-18: "Can I verbally confirm?" (and "confirm" was heard as "conferent")."""
    import queue
    events = queue.Queue()
    big = SlowBig(WB_BIG)
    sess, out = make_wb(world, tmp_path, launch=BigWorker(big, events), big=big)
    sess.events = events
    world.performed.clear()
    sess.run(LineSource(["empty the trash", answer]))
    assert (world.performed == [("Empty Trash…", "AXPress")]) is yes
    assert sess.policy.context is None or not sess.policy.pending.startswith("it")


def test_a_step_that_finds_nothing_hands_the_whole_command_off(world, tmp_path):
    """Owner's Mac 12-18: "X and Y" split at the connective; a step found nothing on the screen and the
    command just ended. Now the whole sentence goes to the agent, with the steps already done as history."""
    small = {"open spotify": {"app:Spotify": 3.0, NOT_YET: 4.0}, "and open the latest episode": {NONE: 6.0}}
    big = {"open spotify": {"app:Spotify": 0.9}, "and open the latest episode": {NONE: 0.9}}
    sess, out = make(world, tmp_path, small, big, dry_run=False)
    say(sess, "open spotify and open the latest episode")
    text = "\n".join(out)
    assert world.opened == ["Spotify"]
    assert "the whole command goes to the agent" in text
    assert "'open spotify and open the latest episode'" in text
    ev = [e for e in TR.read(sess.trace.path) if e["event"] == "handoff_missed"]
    assert ev and ev[0]["acted"] and ev[0]["missed"] == ["and open the latest episode"]
    # one step that finds nothing stays a plain miss (stray speech never reaches the agent this way)
    sess2, out2 = make(world, tmp_path, {"frobnicate the": {NONE: 6.0}}, {"frobnicate the": {NONE: 0.9}})
    say(sess2, "frobnicate the")
    assert any("[none]" in o for o in out2) and not any("[hand-off]" in o for o in out2)


def test_a_leftover_piece_after_an_action_is_not_handed_off(world, tmp_path):
    """Owner's Mac 12-18: "... then lower the volume a bit": the volume acted on its own and "a bit" found
    nothing. That piece does not start with a connective: no hand-off."""
    small = {"open spotify": {"app:Spotify": 3.0, NOT_YET: 4.0}, "and a bit": {NONE: 6.0}}
    sess, out = make(world, tmp_path, small, {"open spotify": {"app:Spotify": 0.9}}, dry_run=False)
    sess.policy.small.table["a bit"] = {NONE: 6.0}
    sess._missed_to_handoff()                      # nothing yet: no-op
    sess.steps, sess.missed, sess.heard = ["app:Spotify", NONE], ["a bit"], ["open", "spotify", "a", "bit"]
    sess._missed_to_handoff()
    assert sess.handoff is None
    sess.missed = ["and a bit"]
    sess._missed_to_handoff()
    assert sess.handoff == ["open", "spotify", "a", "bit"]


def test_a_lone_verb_or_a_dangling_word_holds_the_command():
    """Owner, 12-18: "draft an email to sam" became "Nothing does draft" + "Nothing does an email to sam".
    Incomplete commands are held at a pause; complete ones never are (earliness)."""
    from fastcu.live import session as SE
    for held in ("draft", "draft an email", "draft an email to", "write an email to", "email", "open the",
                 "send a text", "search youtube for"):
        assert SE.slot_opener(held), held
    for done in ("draft an email to sam", "turn wifi on", "zoom in", "undo that", "turn the volume up",
                 "open spotify", "play some jazz", "text sam I'm on my way", "new folder"):
        assert not SE.slot_opener(done), done


def test_a_command_may_be_held_at_more_than_one_pause(world, tmp_path):
    import queue
    sess, out = make_wb(world, tmp_path, launch=lambda m: None)
    sess.events = queue.Queue()
    sess.dispatch(WordEvent(WORD, "draft"))
    sess.dispatch(WordEvent(END))
    assert sess.holds == 1 and sess.policy.pending == "draft"
    for w in ["an", "email", "to"]:
        sess.dispatch(WordEvent(WORD, w))
    sess.dispatch(WordEvent(END))
    assert sess.holds == 2 and sess.policy.pending == "draft an email to"
    assert not any("Nothing does" in o or "[none]" in o for o in out)


def test_a_cut_at_a_connective_that_does_nothing_is_undone(world, tmp_path):
    """Owner's Mac 12-18: Earlybird's live "and" for "an" cut "draft" | "and email to sam" (the 2B said not-yet
    at 0.99); both pieces did nothing. A first piece that does nothing at a connective rejoins the rest."""
    whole = "draft and email to sam"
    small = {"draft": {NONE: 8.0}, whole: {NF: 9.0}}
    big = {"draft": {NONE: 0.9}, whole: {NF: 0.9}}
    sess, out = make(world, tmp_path, small, big)
    say(sess, whole)
    text = "\n".join(out)
    assert "[rejoined]" in text and f"-> {NF}" in text and "[none]" not in text
    ev = TR.read(sess.trace.path)
    held = [e for e in ev if e["event"] == "decision" and e.get("held")]
    assert held and held[0]["answer"] == NONE                  # the interface shows nothing for it
    # the cut stays when the first piece acts
    sess2, out2 = make(world, tmp_path, {"open spotify": {"app:Spotify": 3.0, NOT_YET: 4.0}, "and new folder": {NF: 9.0}},
                       {"open spotify": {"app:Spotify": 0.9}, "and new folder": {NF: 0.9}}, dry_run=False)
    say(sess2, "open spotify and new folder")
    assert world.opened == ["Spotify"] and not any("[rejoined]" in o for o in out2)


def test_a_rejoined_x_and_y_that_finds_nothing_is_handed_off(world, tmp_path):
    whole = "search youtube for the podcast and open the latest episode"
    small = {"search youtube for the podcast": {NONE: 8.0}, whole: {NONE: 8.0}}
    sess, out = make(world, tmp_path, small, {"search youtube for the podcast": {NONE: 0.9}, whole: {NONE: 0.9}})
    say(sess, whole)
    text = "\n".join(out)
    assert "[rejoined]" in text and "the whole command goes to the agent" in text and f"'{whole}'" in text


def test_a_pause_that_would_do_nothing_keeps_listening(world, tmp_path):
    """Only an end of speech whose answer is "nothing does it" waits (NONE_HOLD_S); words in that time join
    the command and it is decided again with all of them; nothing that acts waits."""
    import queue
    from fastcu.live import session as SE
    started = []
    small = Model({**WB_SMALL, "frob widget": {NONE: 9.0}, "frob widget open spotify": {SPOT: 9.0}})
    big = Model({**WB_BIG, "frob widget": {NONE: 0.9}, "frob widget open spotify": {SPOT: 0.9}})
    reader = ax.MacReader()
    out = []
    pol = WhenbigPolicy(small, big, load_settings("balanced", "95", fast_path=False, pair="v2"), launch=started.append)
    sess = Session(pol, Capturer(reader, app_scanner=lambda: world.installed), H.Hands(MacOps(reader)),
                   trace=TR.Trace(str(tmp_path / "traces")), out=out.append, dry_run=False, settle_s=0)
    sess.events = queue.Queue()
    for w in ["frob", "widget"]:
        sess.dispatch(WordEvent(WORD, w))
    for m in list(started):
        sess.dispatch(BigAnswer(m, big.score(m.context, m.pending), 100.0))
    sess.dispatch(WordEvent(END))
    for m in started[len(started) - 1:]:
        if sess.policy.waiting():
            sess.dispatch(BigAnswer(m, big.score(m.context, m.pending), 100.0))
    assert sess.none_held is not None and not any("[none]" in o for o in out), out
    n = len(started)
    for w in ["open", "spotify"]:
        sess.dispatch(WordEvent(WORD, w))
    for m in started[n:]:
        if sess.policy.waiting() or not sess.policy.committed:
            sess.dispatch(BigAnswer(m, big.score(m.context, m.pending), 100.0))
    assert world.opened == ["Spotify"] and not any("[none]" in o for o in out)
    # nothing more: the hold ends with the usual line
    sess2_out = []
    sess.out = sess2_out.append
    sess._reset()
    assert sess.none_held is None


def test_session_traces_older_than_a_week_are_deleted(tmp_path):
    """Owner 12-18: the command history on disk is capped (trace.KEEP_DAYS); other files are left alone."""
    import os
    import time as _t
    from fastcu.live import trace as TRm
    old, new, other = (tmp_path / "session-20261201-000000.jsonl", tmp_path / "session-20261217-000000.jsonl",
                       tmp_path / "notes.txt")
    for f in (old, new, other):
        f.write_text("{}\n")
    week = 7 * 86400
    os.utime(old, (_t.time() - week - 60,) * 2)
    os.utime(other, (_t.time() - week - 60,) * 2)
    TRm.Trace(str(tmp_path))
    assert not old.exists() and new.exists() and other.exists()
