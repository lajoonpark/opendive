"""Goal mode (fastcu.goal): the loop's gates and limits, the local chooser's shortlist and prompt, the teacher's
answer parsing, the recorder and the training rows. Fakes only (no Mac, no model, no network)."""
from __future__ import annotations

from dataclasses import dataclass, field

from fastcu.goal import prompt as P
from fastcu.goal import record as R
from fastcu.goal.loop import Choice, GoalLoop, KingletChooser
from fastcu.goal.teacher import TeacherChooser, parse
from fastcu.live import hands as H
from fastcu.live.screen import Screen
from fastcu.schema import Candidate, Context


def ctx(cid, app, *cands, window=""):
    return Context(id=cid, front_app=app, window_title=window, candidates=list(cands))


SETTINGS_HOME = ctx("s1", "System Settings",
                    Candidate("el:appearance", "element", "Appearance", app="System Settings"),
                    Candidate("el:wifi", "element", "Wi-Fi", app="System Settings"),
                    Candidate("app:Notes", "app", "Notes"))
SETTINGS_APPEARANCE = ctx("s2", "System Settings",
                          Candidate("el:appearance", "element", "Appearance", app="System Settings"),
                          Candidate("el:dark", "element", "Dark", app="System Settings"),
                          Candidate("el:light", "element", "Light", app="System Settings"))
SETTINGS_DARK = ctx("s3", "System Settings",
                    Candidate("el:appearance", "element", "Appearance", app="System Settings"),
                    Candidate("el:dark", "element", "Dark (selected)", app="System Settings"),
                    Candidate("el:light", "element", "Light", app="System Settings"))
TRANSITIONS = {("s1", "el:appearance"): SETTINGS_APPEARANCE, ("s2", "el:dark"): SETTINGS_DARK}


class World:
    """A tiny desktop: the screen changes when a candidate is acted on (TRANSITIONS)."""
    def __init__(self, start=SETTINGS_HOME):
        self.now = start
        self.acted: list[str] = []

    def capture(self):
        return Screen(self.now, {}, {"name": self.now.front_app, "pid": 1, "bundle_id": "x"})


class FakeHands:
    def __init__(self, world, fail=()):
        self.world, self.fail = world, set(fail)

    def plan(self, cand, screen, pending="", values=None):
        p = H.Plan(cand.id, cand.kind, f"press {cand.text}", screen.front.get("name", ""), slots=values or {})
        cid = screen.context.id

        def run():
            if cand.id in self.fail:
                return H.Result(H.FAILED, cand.id, cand.kind, p.what, reason="it did not work")
            self.world.acted.append(cand.id)
            self.world.now = TRANSITIONS.get((cid, cand.id), self.world.now)
            return H.Result(H.DONE, cand.id, cand.kind, p.what)
        p.run = run
        return p

    def execute(self, plan, dry_run=False):
        return plan.run()


class Scripted:
    """A chooser that answers by screen id."""
    def __init__(self, answers):
        self.answers = answers
        self.seen = []

    def choose(self, goal, history, screen):
        self.seen.append((screen.context.id, list(history)))
        a = self.answers[screen.context.id]
        return a if isinstance(a, Choice) else Choice(a)


def loop(world, chooser, **kw):
    return GoalLoop(world.capture, chooser, FakeHands(world, kw.pop("fail", ())), sleep=lambda s: None, out=lambda s: None, **kw)


def test_loop_reaches_the_goal_and_keeps_history():
    w = World()
    ch = Scripted({"s1": "el:appearance", "s2": "el:dark", "s3": P.DONE})
    o = loop(w, ch).run("turn on dark mode", history=["Open app: System Settings"])
    assert o.status == "done" and w.acted == ["el:appearance", "el:dark"]
    assert o.actions == 2 and len(o.steps) == 3
    assert ch.seen[1][1] == ["Open app: System Settings", "On screen: Appearance [System Settings]"]
    # every screen got the keys overlay
    assert any(c.id == "key:return" for c in o.steps[0].context.candidates)


def test_repeating_an_action_on_an_unchanged_screen_is_stuck():
    w = World()
    o = loop(w, Scripted({"s1": "el:wifi"})).run("open wifi twice")
    assert o.status == "stuck" and w.acted == ["el:wifi"]


def test_limits_stop_and_waits():
    w = World()
    o = loop(w, Scripted({"s1": P.WAIT}), max_waits=2).run("x")
    assert o.status == "stuck" and len(o.steps) == 3
    o = loop(World(), Scripted({"s1": "el:appearance"}), stop=lambda: True).run("x")
    assert o.status == "stopped" and not o.steps


def test_final_tier_asks_and_a_no_ends_the_run():
    send = Candidate("el:send", "element", "Send", app="Mail", tier="final")
    w = World(ctx("m", "Mail", send))
    asked = []
    o = loop(w, Scripted({"m": "el:send"}), ask=lambda what, why: asked.append(what) or False).run("send it")
    assert o.status == "declined" and asked and w.acted == []


def test_two_failures_end_the_run_and_failures_are_in_the_history():
    w = World()
    ch = Scripted({"s1": "el:appearance"})
    o = loop(w, ch, fail={"el:appearance"}).run("dark mode")
    assert o.status == "failed" and o.history[0].startswith("failed: On screen: Appearance")


class FakeModel:
    """system_one_batch with a fixed preference: the option text containing `want`."""
    def __init__(self, want):
        self.want, self.requests = want, []

    def system_one_batch(self, reqs):
        self.requests.extend(reqs)
        out = []
        for state, q in reqs:
            texts = list(q["pick"]["criteria"])
            p = {t: (0.9 if self.want in t else 0.1 / max(1, len(texts) - 1)) for t in texts}
            out.append({"answers": {"pick": {"probabilities": p}}})
        return out


class FakeSmall:
    def score(self, context, pending):
        return {"shortlist": [c.id for c in context.candidates][:1]}


def test_kinglet_chooser_prompt_and_shortlist():
    m = FakeModel("Dark")
    kc = KingletChooser(FakeSmall(), m, k=1)
    w = World(SETTINGS_APPEARANCE)
    s = w.capture()
    s = Screen(P.with_keys(s.context), {}, s.front)
    c = kc.choose("turn on dark mode", ["Open app: System Settings"], s)
    assert c.answer == "el:dark" and c.who == "kinglet"
    state, q = m.requests[0]
    assert state.startswith('Goal: "turn on dark mode" | Done so far: 1. Open app: System Settings')
    assert q["pick"]["instructions"] == P.QUESTION
    texts = list(q["pick"]["criteria"])
    assert texts[-3:] == [P.FIXED_TEXT[f] for f in P.FIXED]
    assert "Press: Return" in texts                      # keys are always shown
    app_only = ctx("a", "Finder", Candidate("app:Notes", "app", "Notes"), Candidate("app:Mail", "app", "Mail"))
    assert KingletChooser(FakeSmall(), m, k=1).shortlist("x", [], app_only) == ["app:Notes", "app:Mail"]   # every app stays


def test_teacher_parse_and_slots():
    ids = {"route:type", "el:a"}
    tu = lambda inp: {"output": {"message": {"content": [{"toolUse": {"name": "choose", "input": inp}}]}}}
    assert parse(tu({"option": "@done", "reason": "ok"}), ids).answer == P.DONE
    assert parse(tu({"option": "el:zz", "reason": "?"}), ids).answer == P.STUCK
    c = parse(tu({"option": "route:type", "text": "milk", "reason": "type"}), ids)
    assert c.answer == "route:type" and c.values == {"text": "milk"}

    class RT:
        def converse(self, **kw):
            self.kw = kw
            return {**tu({"option": "route:type", "text": "milk", "reason": "r"}),
                    "usage": {"inputTokens": 10, "outputTokens": 2}}
    rt = RT()
    t = TeacherChooser(rt, screenshot=lambda: b"png")
    s = Screen(ctx("n", "Notes", Candidate("route:type", "route", "Type text", slots=["text"])), {}, {"name": "Notes"})
    c = t.choose("type milk", [], s)
    assert c.values == {"text": "milk"} and t.usage == {"calls": 1, "input_tokens": 10, "output_tokens": 2}
    assert rt.kw["messages"][0]["content"][1]["image"]["source"]["bytes"] == b"png"
    assert "route:type\tAction: Type text <text>" in rt.kw["messages"][0]["content"][0]["text"]


def test_recorder_and_training_rows(tmp_path):
    w = World()
    o = loop(w, Scripted({"s1": "el:appearance", "s2": "el:dark", "s3": P.DONE})).run("dark mode")
    rec = R.Recorder(str(tmp_path))
    rec.write({"id": "t1", "app": "System Settings", "split": "train"}, "teacher", o, judge={"ok": True})
    o2 = loop(World(), Scripted({"s1": P.STUCK})).run("nothing")
    rec.write({"id": "t2", "split": "train"}, "teacher", o2, judge={"ok": False})
    eps, ctxs = R.load(str(tmp_path))
    assert set(ctxs) == {"s1", "s2", "s3"} and len(eps) == 2
    rows = R.training_rows(eps, ctxs)
    assert [r["gold"] for r in rows] == ["el:appearance", "el:dark", P.DONE]
    assert rows[2]["history"] == ["On screen: Appearance [System Settings]", "On screen: Dark [System Settings]"]


def test_hands_key_and_given_route_values():
    class Ops:
        def __init__(self):
            self.keys, self.scrolls, self.typed = [], [], []

        def key(self, combo):
            self.keys.append(combo)

        def scroll(self, x, y, d, n):
            self.scrolls.append(d)
    ops = Ops()
    hands = H.Hands(ops)
    s = Screen(P.with_keys(ctx("t", "TextEdit")), {}, {"name": "TextEdit"})
    r = hands.execute(hands.plan(s.candidate("key:return"), s), dry_run=False)
    assert r.ok and ops.keys == ["return"]
    hands.execute(hands.plan(s.candidate("key:scroll_down"), s), dry_run=False)
    assert ops.scrolls == ["down"]
    typ = Candidate("route:type", "route", "Type text", slots=["text"], tier="change")
    s2 = Screen(ctx("t2", "TextEdit", typ), {"route:type": {"route": "route:type"}}, {"name": "TextEdit"})
    p = hands.plan(typ, s2, pending="make a note that says buy milk", values={"text": "buy milk"})
    assert p.slots == {"text": "buy milk"} and p.slots_source == "given"


def test_side_labels_and_open_popup_menu_items(monkeypatch):
    from fastcu.mac import convert as C
    from fastcu.mac import walk as W
    monkeypatch.setattr(W, "GOAL_READ", True)                # goal mode's wider read (off in one-step mode)
    win = {"role": "AXWindow", "frame": [0, 0, 800, 600], "children": [
        {"role": "AXStaticText", "value": "alert:", "frame": [10, 10, 40, 20]},
        {"role": "AXPopUpButton", "value": "None", "frame": [60, 10, 80, 20], "children": [
            {"role": "AXMenu", "frame": [60, 30, 120, 100], "children": [
                {"role": "AXMenuItem", "title": "None", "frame": [60, 30, 120, 20]},
                {"role": "AXMenuItem", "title": "1 hour before", "frame": [60, 50, 120, 20]}]}]},
        {"role": "AXStaticText", "value": "travel time:", "frame": [10, 40, 60, 20]},
        {"role": "AXPopUpButton", "value": "None", "frame": [80, 40, 80, 20]},
        {"role": "AXButton", "title": "OK", "frame": [10, 80, 40, 20]}]}
    cands, extras, _ = C.element_candidates(win, "Calendar")
    texts = [c.text for c in cands]
    assert "alert: None" in texts and "travel time: None" in texts
    assert "1 hour before" in texts and "OK" in texts
    assert extras[next(c.id for c in cands if c.text == "1 hour before")]["role"] == "menu item"
    # the walk reads an open pop-up's menu, even where it hangs outside the clip
    go, st = W.window_visit({"role": "AXPopUpButton"}, {}, 3, {"clip": [0, 0, 10, 10], "in_web": False})
    assert go and st["clip"] is None and st["menu_owner"]
    go, _ = W.window_visit({"role": "AXMenu"}, {}, 4, st)
    assert go
    go, _ = W.window_visit({"role": "AXMenu"}, {}, 4, {"clip": None, "in_web": False})
    assert not go


def test_runnable_keeps_type_and_web_routes_drops_unwired_ones():
    from fastcu.goal import prompt as P
    from fastcu.mac.convert import Candidate
    keep = [Candidate(id=i, kind="route", text=i) for i in ("route:type", "route:web.open", "route:finder.go_to_folder")]
    drop = [Candidate(id=i, kind="route", text=i) for i in ("route:calendar.new_event", "route:notes.search")]
    assert all(P.runnable(c) for c in keep)
    assert not any(P.runnable(c) for c in drop)
    assert P.runnable(Candidate(id="sys:volume_up", kind="system", text="Volume up"))


def test_list_row_found_through_parents_and_editable_fields_kept():
    from fastcu.live import hands as H

    class Ops:
        def __init__(self, nodes):
            self.n = nodes

        def attr(self, el, name):
            return self.n.get(el, {}).get(name)

    ops = Ops({"name": {"AXRole": "AXTextField", "AXParent": "cell"}, "cell": {"AXRole": "AXCell", "AXParent": "row"},
               "row": {"AXRole": "AXRow"}, "title": {"AXRole": "AXTextField", "AXEditable": True, "AXParent": "row"},
               "lone": {"AXRole": "AXTextField", "AXParent": "win"}, "win": {"AXRole": "AXWindow"}})
    assert H._list_row(ops, "name") == "row" and H._list_row(ops, "row") == "row"
    assert H._list_row(ops, "lone") is None
    assert not H._editable_text(ops, "name") and H._editable_text(ops, "title")


def test_pickers_jev_transport_handoff_json_and_settings():
    from fastcu.goal import pickers as PK
    from fastcu.goal import prompt as P
    from fastcu.schema import Candidate, Context

    ctx = Context(id="t", front_app="Notes", candidates=[
        Candidate(id="el:new_note-1", kind="element", text="New Note"),
        Candidate(id="route:type", kind="route", text="Type text", slots=["text"])])

    class Scr:
        context = ctx

    sent = []

    def post(url, body, key, timeout):
        sent.append((url, body, key))
        opts = list(body["questions"]["pick"]["criteria"])
        return {"answers": {"pick": {"probabilities": {o: (0.9 if o.startswith("New Note") or "New Note" in o else 0.01)
                                                       for o in opts}}}}
    ch = PK.make_chooser("jev", small=None, jev=PK.JevSystemOne(key_fn=lambda: "k", model="jev-x", post=post))
    c = ch.choose("make a new note", [], Scr())
    assert c.answer == "el:new_note-1" and c.who == "jev"
    assert sent[0][1]["model"] == "jev-x" and sent[0][2] == "k" and "state" in sent[0][1]

    seen = {}

    def complete(system, user, png):
        seen["sys"], seen["user"] = system, user
        return 'Sure: {"option": "route:type", "text": "groceries", "reason": "the field has focus"}'
    h = PK.make_chooser("handoff", complete=complete, label="m")
    c = h.choose("type groceries", ["clicked New Note"], Scr())
    assert c.answer == "route:type" and c.values == {"text": "groceries"} and c.who == "handoff:m"
    assert "JSON" in seen["sys"] and "route:type" in seen["user"]
    assert PK.parse_json_choice("no json here", {"a"}).answer == P.STUCK
    assert PK.parse_json_choice('{"option": "@done", "reason": "x"}', {"a"}).answer == P.DONE

    assert PK.picker_of({}) == "kinglet" and PK.picker_of({"actions.model": "jev"}) == "jev"
    assert PK.picker_of({"actions.model": "jev"}, jev_key=False) == "kinglet"
    assert PK.picker_of({"handoff.mode": "online"}, handoff_ready=True) == "handoff"
    assert PK.picker_of({"handoff.mode": "online"}, handoff_ready=False) == "kinglet"
    assert PK.picker_of({"handoff.mode": "local", "actions.model": "jev"}, handoff_ready=True) == "jev"
    assert PK.picker_of({"goal.picker": "handoff", "actions.model": "jev"}) == "handoff"
    from fastcu import settings as S
    assert S.SCHEMA["goal.picker"][0] == "auto" and S.SCHEMA["goal.on"][0] is True


def test_open_menu_items_past_the_window_are_kept_in_goal_read(monkeypatch):
    from fastcu.mac import convert as C, walk as W
    items = [{"role": "AXMenuItem", "title": f"Font {i}", "enabled": True, "frame": [100, 100 + 20 * i, 200, 20]}
             for i in range(300)]
    win = {"role": "AXWindow", "frame": [0, 0, 500, 400], "children": [
        {"role": "AXPopUpButton", "description": "typeface", "frame": [10, 10, 80, 20],
         "children": [{"role": "AXMenu", "children": items}]}]}
    monkeypatch.setattr(W, "GOAL_READ", False)
    off, _, _ = C.element_candidates(win, "TextEdit")
    monkeypatch.setattr(W, "GOAL_READ", True)
    on, _, st = C.element_candidates(win, "TextEdit")
    assert not any(c.text == "Font 299" for c in off)
    assert any(c.text == "Font 299" for c in on) and st["dropped_by_cap"] == 0


def test_shortlist_ranks_elements_past_max_shown():
    from dataclasses import dataclass
    from fastcu.goal.loop import KingletChooser

    @dataclass
    class C:
        id: str
        kind: str

    @dataclass
    class Ctx:
        candidates: list

    class Small:
        def score(self, ctx, goal):
            return {"shortlist": [c.id for c in ctx.candidates if c.id == "el:comic_sans_ms-1"]}
    ctx = Ctx([C(f"el:f{i}", "element") for i in range(100)] + [C("el:comic_sans_ms-1", "element")])
    ch = KingletChooser(Small(), None, k=4, max_shown=10)
    shown = ch.shortlist("comic sans", [], ctx)
    assert "el:comic_sans_ms-1" in shown and "el:f50" not in shown and "el:f0" in shown


def test_date_pickers_take_their_rows_label_and_part(monkeypatch):
    from fastcu.mac import convert as C, walk as W
    monkeypatch.setattr(W, "GOAL_READ", True)
    st = lambda v, x, y, w: {"role": "AXStaticText", "value": v, "frame": [x, y, w, 18]}
    dt = lambda v, x, y, w: {"role": "AXDateTimeArea", "value": v, "frame": [x, y, w, 24], "enabled": True}
    pop = {"role": "AXPopover", "frame": [524, 237, 326, 400], "children": [
        {"role": "AXCheckBox", "value": 0, "frame": [651, 361, 16, 16]}, st("All Day:", 589, 359, 48),
        dt("2026-12-22 10:00", 649, 382, 80), dt("2026-12-22 10:00", 733, 384, 65), st("Starts:", 595, 385, 42),
        dt("2026-12-22 11:00", 649, 409, 80), dt("2026-12-22 11:00", 733, 411, 65), st("Ends:", 601, 412, 36)]}
    win = {"role": "AXWindow", "frame": [0, 0, 1024, 768], "children": [pop]}
    got = [c.text for c in C.element_candidates(win, "Calendar")[0] if c.detail == "date field"]
    assert got == ["Starts: Dec 22, 2026", "Starts: 10:00 AM", "Ends: Dec 22, 2026", "Ends: 11:00 AM"]


def test_date_value_from_spoken_text():
    import datetime as dt
    from fastcu.live.hands import _date_value as D
    c = dt.datetime(2026, 12, 22, 10, 0)
    assert D(c, "2 pm") == dt.datetime(2026, 12, 22, 14, 0) and D(c, "12:30 am").hour == 0
    assert D(c, "dec 23") == dt.datetime(2026, 12, 23, 10, 0) and D(c, "hello") is None and D(c, "2") is None


def test_untitled_switches_take_their_rows_label(monkeypatch):
    from fastcu.mac import convert as C, walk as W
    monkeypatch.setattr(W, "GOAL_READ", True)
    st = lambda v, x, y, w, h=16: {"role": "AXStaticText", "value": v, "frame": [x, y, w, h]}
    sw = lambda v, y: {"role": "AXCheckBox", "subrole": "AXSwitch", "value": v, "frame": [920, y, 38, 18],
                       "enabled": True}
    grp = {"role": "AXGroup", "frame": [667, 149, 300, 89], "children": [
        st("Date", 710, 159, 28), st("Tomorrow", 710, 177, 51, 14), sw(1, 158), st("Time", 680, 212, 60, 17),
        sw(0, 211)]}
    win = {"role": "AXWindow", "frame": [0, 0, 1024, 768], "children": [grp]}
    got = [c.text for c in C.element_candidates(win, "Reminders")[0]]
    assert got == ["Date: on", "Time: off"]


def test_text_only_list_rows_are_items_in_goal_read(monkeypatch):
    from fastcu.mac import convert as C, walk as W
    row = lambda y, t: {"role": "AXGroup", "frame": [220, y, 804, 84], "children": [
        {"role": "AXStaticText", "value": t, "frame": [256, y + 14, 732, 57]}]}
    win = {"role": "AXWindow", "frame": [0, 0, 1024, 768], "children": [
        {"role": "AXGroup", "frame": [0, 30, 1024, 681], "children": [row(130, "Acquired, Nvidia Part I"),
                                                                       row(214, "Acquired, Nvidia Part II")]}]}
    monkeypatch.setattr(W, "GOAL_READ", False)
    assert C.element_candidates(win, "Podcasts")[0] == []
    monkeypatch.setattr(W, "GOAL_READ", True)
    got = [(c.text, c.detail) for c in C.element_candidates(win, "Podcasts")[0]]
    assert got == [("Acquired, Nvidia Part I", "item"), ("Acquired, Nvidia Part II", "item")]


def test_labelled_fields_in_rows_are_kept_in_goal_read(monkeypatch):
    from fastcu.mac import convert as C, walk as W
    row = lambda y, lab, v: {"role": "AXRow", "frame": [490, y, 460, 22], "children": [
        {"role": "AXCell", "frame": [496, y + 1, 448, 20], "children": [
            {"role": "AXStaticText", "value": lab, "frame": [583, y + 4, 58, 18]},
            {"role": "AXTextField", "value": v, "frame": [646, y + 2, 61, 18], "enabled": True}]}]}
    file_row = {"role": "AXRow", "frame": [490, 400, 460, 22], "children": [
        {"role": "AXCell", "frame": [496, 401, 448, 20], "children": [
            {"role": "AXImage", "frame": [500, 401, 16, 16]},
            {"role": "AXTextField", "value": "todo.txt", "frame": [520, 402, 80, 18], "enabled": True}]}]}
    win = {"role": "AXWindow", "frame": [0, 0, 1024, 768], "children": [
        {"role": "AXTable", "frame": [489, 299, 462, 390], "children": [row(300, "mobile", "555-0101"),
                                                                     row(322, "home", ""), file_row]}]}
    monkeypatch.setattr(W, "GOAL_READ", True)
    got = [(c.text, c.detail) for c in C.element_candidates(win, "Contacts")[0] if c.detail == "text field"]
    assert got == [("mobile: 555-0101", "text field"), ("home: (empty)", "text field")]


def test_handed_off_routes_through_goal_mode_when_reasoning_is_on():
    from types import SimpleNamespace as NS
    from fastcu.live.session import Session
    calls = []

    class HO:
        mode, label, values = "online", "Sol", {"handoff.max_steps": 7, "handoff.max_seconds": 30.0}
        def __init__(self, yes=True):
            self.yes = yes
        def confirm(self, text, s):
            calls.append(("confirm", text))
            return self.yes
        def run(self, text, s, confirmed=False):
            calls.append(("agent", text, confirmed))

    class GM:
        online = True
        def online_chooser(self, ho, hands):
            return "sol-chooser"
        def run(self, text, s, chooser=None, where=None, max_steps=None, max_seconds=None):
            calls.append(("goal", text, chooser, where, max_steps, max_seconds))

    fake = NS(handoff_ctl=HO(), goal_ctl=GM(), hands=None, out=lambda *_: None, trace=NS(log=lambda *a, **k: None))
    Session._handed_off(fake, "plan my trip")
    assert calls == [("confirm", "plan my trip"), ("goal", "plan my trip", "sol-chooser", "with Sol", 7, 30.0)]
    calls.clear()
    fake.handoff_ctl = HO(yes=False)                  # ask first, said no: nothing runs
    Session._handed_off(fake, "x")
    assert calls == [("confirm", "x")]
    calls.clear()
    fake.handoff_ctl, fake.goal_ctl = HO(), GM()
    fake.goal_ctl.online = False                      # goal.picker set to a local picker: the screenshot agent
    Session._handed_off(fake, "y")
    assert calls == [("agent", "y", False)]
    calls.clear()
    fake.handoff_ctl.mode = "local"                   # Reasoning off: the local picker, nothing online
    Session._handed_off(fake, "z")
    assert calls == [("goal", "z", None, None, None, None)]


def test_kinglet_first_escalates_on_stuck_or_unsure_and_stays_escalated():
    from fastcu.goal import pickers as PK, prompt as P
    from fastcu.goal.loop import Choice

    class Fixed:
        def __init__(self, answers, who):
            self.answers, self.who, self.n, self.last_shown = list(answers), who, 0, ["a"]
        def choose(self, goal, history, screen):
            self.n += 1
            return self.answers.pop(0)

    k = Fixed([Choice("a", p=0.9, ms=40), Choice(P.STUCK, p=0.8, ms=50)], "kinglet")
    r = Fixed([Choice("b"), Choice(P.DONE)], "handoff:Sol")
    e = PK.EscalatingChooser(k, r, below=0.5)
    assert e.choose("g", [], None).answer == "a" and e.escalated_at is None and e.who == "kinglet"
    assert e.choose("g", [], None).answer == "b" and e.escalated_at == 2 and e.escalate_ms == 50
    assert e.choose("g", [], None).answer == P.DONE and k.n == 2 and e.who == "handoff:Sol"
    k2 = Fixed([Choice("a", p=0.3, ms=30)], "kinglet")
    e2 = PK.EscalatingChooser(k2, Fixed([Choice("c")], "handoff:Sol"), below=0.5)
    assert e2.choose("g", [], None).answer == "c" and e2.escalated_at == 1
    k3 = Fixed([Choice(P.WAIT, p=0.2)], "kinglet")            # a low-confidence wait is not a reason to escalate
    assert PK.EscalatingChooser(k3, None).choose("g", [], None).answer == P.WAIT
    from fastcu import settings as S
    assert S.SCHEMA["goal.kinglet_first"][0] is False


def test_dagger_labels_every_step_and_overrides_early_done():
    from fastcu.goal import pickers as PK, prompt as P, record as R
    from fastcu.goal.loop import Choice

    class Fixed:
        def __init__(self, answers):
            self.answers, self.last_shown = list(answers), []

        def choose(self, goal, history, screen):
            return Choice(self.answers.pop(0), None, 0.9)

    d = PK.DaggerChooser(Fixed([P.DONE, "el:a-1"]), Fixed(["el:b-1", "el:a-1"]), beta=0.0)
    c1 = d.choose("g", [], None)
    assert c1.answer == "el:b-1" and c1.label["answer"] == "el:b-1" and c1.label["student"] == P.DONE
    c2 = d.choose("g", [], None)
    assert c2.answer == "el:a-1" and c2.label["agree"] and d.took == {"student": 1, "teacher": 0, "overrode_end": 1}
    ep = {"task_id": "t", "goal": "g", "steps": [{"context_id": "x", "history": [], "label": {"answer": "el:b-1"}},
                                                  {"context_id": "y", "history": ["h"]}]}
    rows = R.label_rows([ep], {"x": object(), "y": object()})
    assert [r["gold"] for r in rows] == ["el:b-1"]


def test_thought_examples_and_runtime_fake():
    from fastcu.goal import examples as GE, prompt as P
    assert P.with_thought("S", "  the folder exists, now rename it ") == 'S | Thought: "the folder exists, now rename it"'
    GE.THOUGHT = True
    try:
        assert GE.thinks({"history": ["x"], "thought": "next open it"})
        assert not GE.thinks({"history": [], "thought": "next open it"})      # first step: no thought
        assert not GE.thinks({"history": ["x"], "thought": ""})
    finally:
        GE.THOUGHT = False
    from fastcu.goal.loop import write_thought

    class W:
        def write(self, prompt):
            assert prompt.endswith("Thought:")
            return '"open the file" then more'
    assert write_thought(W(), P.thought_prompt("S", ["a", "b"])) == "open the file\" then more"


def test_goal_mode_switches_to_the_goal_adapter_only_while_it_runs(monkeypatch):
    from types import SimpleNamespace as NS
    from fastcu.goal import live as GL

    class Big:
        def __init__(self):
            self.active, self.added = "default", {}
        def add_adapter(self, name, path):
            self.added[name] = path
        def use_adapter(self, name):
            before, self.active = self.active, name
            return before

    seen = []

    class Loop:
        def __init__(self, *a, **k):
            pass
        def run(self, goal, history=()):
            seen.append(big.active)
            return NS(status="done", text="ok", actions=1, seconds=0.1)

    monkeypatch.setattr(GL, "GoalLoop", Loop)
    big = Big()
    gm = GL.GoalMode(None, big, chooser="c", goal_adapter="runs/goal-r2")
    assert big.added == {"goal": "runs/goal-r2"} and big.active == "default"
    sess = NS(stop_gate=None, out=lambda *_: None, capturer=NS(capture=None), hands=NS(goal_steps=False),
              trace=NS(log=None), dry_run=False, acted=[])
    gm.run("do the thing", sess)
    assert seen == ["goal"] and big.active == "default"      # one-step commands keep their adapter
    plain = GL.GoalMode(None, Big(), chooser="c")             # no goal adapter: nothing switches
    plain.run("x", sess)
    assert plain.goal_adapter is None and seen[-1] == "default"


def test_the_handoff_picker_reads_a_wrapped_or_cut_off_answer():
    """Owner's Mac, 12-18: Sonnet 5.5 answered '<invoke name="out">{"option": "@wait", ...' and the run ended stuck."""
    from fastcu.goal import pickers as PK
    ids = {"route:web.search"}
    assert PK.parse_json_choice('<invoke name="out">{"option": "@wait", "reason": "loading"}</invoke>', ids).answer == "@wait"
    assert PK.parse_json_choice('<invoke name="out">{"option": "@wait", "reason": "still lo', ids).answer == "@wait"
    c = PK.parse_json_choice('{"option": "route:web.search", "text": "a {b}"} and a stray }', ids)
    assert c.answer == "route:web.search" and c.values == {"text": "a {b}"}
    assert PK.parse_json_choice("no answer", ids).answer == "@stuck"


def test_the_handoff_picker_reads_an_xml_tool_call_and_asks_again_when_unreadable():
    """Owner's Mac, 12-18 01:24Z: '<invoke name="bash"><parameter name="option">@wait</parameter>...' ended a run."""
    from fastcu.goal import pickers as PK
    ids = {"route:web.search"}
    xml = ('<invoke name="bash">\n<parameter name="option">route:web.search</parameter>\n'
           '<parameter name="text">italian near me</parameter>\n<parameter name="rea')
    c = PK.parse_json_choice(xml, ids)
    assert c.answer == "route:web.search" and c.values == {"text": "italian near me"}
    assert PK.parse_json_choice('<parameter name="option">@wait</parameter>', ids).answer == "@wait"

    class Screen:
        class context:
            candidates = []
    replies = ["garbled", '{"option": "@wait", "reason": "loading"}']
    seen = []

    def complete(system, user, png):
        seen.append(user)
        return replies.pop(0)
    ch = PK.HandoffChooser(complete, "t")
    import fastcu.goal.teacher as T
    orig = T.user_text
    T.user_text = lambda g, h, ctx: "U"
    try:
        assert ch.choose("g", [], Screen()).answer == "@wait"
    finally:
        T.user_text = orig
    assert ch.calls == 2 and seen[1].endswith(PK.RETRY_NOTE)
    real = PK.HandoffChooser(lambda s, u, p: '{"option": "@stuck", "reason": "no"}', "t")
    T.user_text = lambda g, h, ctx: "U"
    try:
        assert real.choose("g", [], Screen()).answer == "@stuck" and real.calls == 1   # a real @stuck: once
    finally:
        T.user_text = orig


def test_the_handoff_picker_reads_every_reply_shape_it_has_been_or_could_be_given():
    """Every shape a hand-off model has answered in (or plausibly will): JSON in fences or prose, drafts, XML tool
    calls (namespaced too), near-JSON, other key names, decorated ids, cut-off replies, tool calls from the OpenAI
    adapters' functions, Bedrock toolUse / reasoning blocks, refusals. Owner's Mac 12-18: two runs ended stuck."""
    from types import SimpleNamespace as NS
    from fastcu.goal import pickers as PK
    ids = {"route:web.search", "el:12", "el:1", "el:new_note-1", "menu:File > New Note", "key:return",
           "route:type", "key:scroll_down"}
    ns = "an" + "tml:"                                   # a namespaced tag, built so no literal tag is in this file

    def tag(name, attrs, body):
        return f"<{name}{attrs}>{body}</{name}>"
    read = [                                             # (reply, answer, text)
        ('{"option": "el:12", "text": "", "reason": "x"}', "el:12", None),
        ('```json\n{"option": "el:12", "text": "pizza", "reason": "x"}\n```', "el:12", "pizza"),
        ('```\n{"option": "@wait"}\n```', "@wait", None),
        ('The page is loading, so waiting.\n\n{"option": "@wait", "reason": "loading"}\nHope that helps!', "@wait", None),
        ('Draft: {"option": "el:1"}\nActually the field first: {"option": "el:12"}', "el:12", None),   # the last
        ('Format: {"option": "<id>"}. Answer: {"option": "el:12"}', "el:12", None),             # the last usable
        ("<function_calls>\n" + tag("invoke", ' name="choose"', "\n" + tag("parameter", ' name="option"', "el:12")
                                    + "\n" + tag("parameter", ' name="text"', "pizza") + "\n") + "\n</function_calls>",
         "el:12", "pizza"),
        (tag(ns + "function_calls", "", tag(ns + "invoke", ' name="choose"', tag(ns + "parameter", ' name="option"',
                                                                                 "@done"))), "@done", None),
        (tag("invoke", " name='x'", tag("parameter", " name='option'", "el:12")), "el:12", None),
        ('<tool_call>{"name": "choose", "arguments": {"option": "el:12", "text": "hi"}}</tool_call>', "el:12", "hi"),
        ('<tool_call>{"name": "choose", "arguments": "{\\"option\\": \\"el:12\\"}"}</tool_call>', "el:12", None),
        ("<option>@wait</option>", "@wait", None),
        ("<answer>\n<option>el:12</option>\n<text>hi</text>\n</answer>", "el:12", "hi"),
        ("{'option': 'el:12', 'text': 'hi', 'reason': \"it's there\"}", "el:12", "hi"),     # a Python dict repr
        ('{"option": "el:12", "reason": "x",}', "el:12", None),
        ("{\u201coption\u201d: \u201cel:12\u201d, \u201creason\u201d: \u201cx\u201d}", "el:12", None),
        ("{option: el:12, reason: it is there}", "el:12", None),
        ('{"Option": "el:12"}', "el:12", None), ('{"choice": "el:12"}', "el:12", None),
        ('{"answer": "@done"}', "@done", None), ('{"id": "el:12", "reason": "r"}', "el:12", None),
        ('{"option": "  `el:12`.  "}', "el:12", None), ('{"option": "\\"el:12\\""}', "el:12", None),
        ('{"option": "el:12 (Search field)"}', "el:12", None), ('{"option": "EL:12"}', "el:12", None),
        ('{"option": "el:new_note-1"}', "el:new_note-1", None),
        ('{"option": "menu:File > New Note"}', "menu:File > New Note", None),
        ("Option: el:12\nReason: the field", "el:12", None), ("**Option:** `el:12`\n**Text:** pizza", "el:12", "pizza"),
        ("@wait", "@wait", None), ("`el:12`", "el:12", None), ("Done.", "@done", None),
        ('{"option": "wait"}', "@wait", None), ('{"option": "Done"}', "@done", None),
        ('{"option": "Wait: the screen is still changing"}', "@wait", None),
        ('{"option": "el:12", "text": "piz', "el:12", None),           # cut off: a cut-off text is not typed
        ('```json\n{"option": "@wait", "reason": "lo', "@wait", None),
        ('<invoke name="b">\n<parameter name="option">el:12</parameter>\n<parameter name="rea', "el:12", None),
        ("<thinking>maybe {\"option\": \"el:1\"}</thinking>{\"option\": \"el:12\"}", "el:12", None),
        ("<thinking>going with {\"option\": \"el:12\"} because", "el:12", None),    # cut off while thinking
        ('{"tool_use": "wait", "input": {"duration": 1.0}}', "@wait", None),        # the adapters' functions
        ('{"tool_use": "key", "input": {"text": "Return"}}', "key:return", None),
        ('{"tool_use": "type", "input": {"text": "pizza"}}', "route:type", "pizza"),
        ('{"tool_use": "scroll", "input": {"scroll_direction": "down"}}', "key:scroll_down", None),
        ('{"tool_calls": [{"id": "c1", "type": "function", "function": {"name": "choose", '
         '"arguments": "{\\"option\\": \\"el:12\\"}"}}]}', "el:12", None),
    ]
    for reply, answer, text in read:
        c = PK.parse_json_choice(reply, ids)
        assert (c.answer, c.values) == (answer, {"text": text} if text else None), reply
    unreadable = ['{"option": "el:1', '<invoke name="b"><parameter name="option">el:1',     # el:1 or el:12?
                  "I can't help with that.", "", "garbled", 'Options: {"id": "el:1", "text": "Search"}',
                  '{"tool_use": "left_click", "input": {"coordinate": [1, 2]}}']
    for reply in unreadable:
        c, readable = PK._choice(reply, ids)
        assert c.answer == "@stuck" and not readable and ("could not be read" in c.why or "empty" in c.why), reply
    c, readable = PK._choice('{"option": "el:99", "reason": "x"}', ids)
    assert c.answer == "@stuck" and readable and "not on the list" in c.why
    c, readable = PK._choice('{"tool_use": "type", "input": {"text": "x"}}', {"el:1"})   # route:type not listed
    assert c.answer == "@stuck" and not readable

    # what the clients hand back: Anthropic SDK objects, the OpenAI adapters' dicts, Bedrock Converse
    sdk = NS(content=[NS(type="thinking", thinking='{"option": "el:1"}'),
                      NS(type="tool_use", id="t", name="choose", input={"option": "el:12", "text": "x"})],
             stop_reason="tool_use")
    assert PK.parse_json_choice(PK._text_of(sdk), ids).answer == "el:12"
    gpt = {"content": [{"type": "tool_use", "id": "c", "name": "wait", "input": {"duration": 1.0},
                        "toolset_name": "computer"}, {"type": "responses_raw", "items": [{"type": "function_call"}]}],
           "stop_reason": "tool_use"}
    assert PK.parse_json_choice(PK._text_of(gpt), ids).answer == "@wait"
    refused = {"content": [], "stop_reason": "refusal", "stop_details": {"category": "refusal", "explanation": "no"}}
    assert "refused" in PK.parse_json_choice(PK._text_of(refused), ids).why
    assert PK._text_of(NS(content=[NS(type="text", text='{"option": "@done"}')], stop_reason="end_turn")) \
        == '{"option": "@done"}'

    class Runtime:
        def __init__(self, content):
            self.content = content

        def converse(self, **kw):
            return {"output": {"message": {"role": "assistant", "content": self.content}}, "stopReason": "end_turn"}
    blocks = [{"reasoningContent": {"reasoningText": {"text": '{"option": "el:1"}', "signature": "s"}}},
              {"toolUse": {"toolUseId": "u", "name": "choose", "input": {"option": "el:12"}}}]
    assert PK.parse_json_choice(PK.bedrock_complete(Runtime(blocks), "m")("s", "u", None), ids).answer == "el:12"
    blocks = [{"reasoningContent": {"reasoningText": {"text": "hmm"}}}, {"text": '{"option": "@wait"}'}]
    assert PK.parse_json_choice(PK.bedrock_complete(Runtime(blocks), "m")("s", "u", None), ids).answer == "@wait"

    # a refusal is asked again once, then ends stuck with the why
    import fastcu.goal.teacher as T

    class Screen:
        class context:
            candidates = []
    seen = []

    def refuse(system, user, png):
        seen.append(user)
        return "I can't help with that."
    orig, T.user_text = T.user_text, (lambda g, h, ctx: "U")
    try:
        c = PK.HandoffChooser(refuse, "t").choose("g", [], Screen())
        listed = PK.HandoffChooser(lambda s, u, p: '{"option": "el:99"}', "t")
        assert listed.choose("g", [], Screen()).answer == "@stuck" and listed.calls == 1   # not on the list: once
    finally:
        T.user_text = orig
    assert c.answer == "@stuck" and len(seen) == 2 and "asked twice" in c.why and "can't help" in c.why


def test_handoff_picker_request_gives_claude_a_schema_low_effort_and_room_and_openai_adapters_no_agent_tools():
    """Owner's Mac 12-18: Sonnet 5.5 always thinks; at max_tokens 800 with no effort its answers came back cut off or
    as tool-call text. Claude gets structured output (ANSWER_SCHEMA) at low effort with room to think; a model that
    refuses those fields gets the plain request from then on. The OpenAI adapters get no click/type/done tools."""
    from fastcu.goal import pickers as PK

    class BadRequestError(Exception):
        pass

    class Claude:
        def __init__(self, reject=False):
            self.calls, self.reject = [], reject
            self.messages = self

        def create(self, **kw):
            self.calls.append(kw)
            if self.reject and "output_config" in kw:
                raise BadRequestError("output_config.effort: not supported on this model")
            return {"content": [{"type": "thinking", "thinking": ""},
                                {"type": "text", "text": '{"option": "@wait", "text": "", "noted": "", "reason": "x"}'}],
                    "stop_reason": "end_turn"}
    cl = Claude()
    c = PK.client_complete(cl, "claude-sonnet-5-5")
    assert PK.parse_json_choice(c("s", "u", b"png"), set()).answer == "@wait" and c.last == {"stop": "end_turn"}
    kw = cl.calls[0]
    assert kw["max_tokens"] >= 4000 and kw["output_config"]["effort"] == "low"
    assert kw["output_config"]["format"] == {"type": "json_schema", "schema": PK.ANSWER_SCHEMA}
    assert kw["messages"][0]["content"][1]["type"] == "image"
    old = Claude(reject=True)
    c = PK.client_complete(old, "claude-sonnet-4-5")
    c("s", "u", None), c("s", "u", None)
    assert ["output_config" in k for k in old.calls] == [True, False, False]

    class Adapter:                      # fastcu.agent.openai_* clients
        screenshot_each_turn = True

        def __init__(self):
            self.calls, self.messages = [], self

        def create(self, **kw):
            self.calls.append(kw)
            return {"content": [{"type": "text", "text": '{"option": "@done"}'}], "stop_reason": "end_turn"}
    ad = Adapter()
    PK.client_complete(ad, "gpt")("s", "u", None)
    assert ad.calls[0]["plain"] is True and "output_config" not in ad.calls[0]

    from fastcu.agent import openai_bedrock as OB, openai_responses as OR

    class Runtime:
        def __init__(self):
            self.kw = None

        def converse(self, **kw):
            self.kw = kw
            return {"output": {"message": {"role": "assistant", "content": [{"text": "{}"}]}}, "stopReason": "end_turn"}
    rt = Runtime()
    msg = [{"role": "user", "content": [{"type": "text", "text": "u"}]}]
    OB.ConverseClient(rt).create(model="m", max_tokens=10, system="S", messages=msg, plain=True)
    assert "toolConfig" not in rt.kw and rt.kw["system"] == [{"text": "S"}]
    OB.ConverseClient(rt).create(model="m", max_tokens=10, system="S", messages=msg)
    assert rt.kw["toolConfig"]["tools"] and rt.kw["system"][0]["text"].startswith("S") and len(rt.kw["system"][0]["text"]) > 1
    rc = OR.ResponsesClient(lambda: "k")
    b = rc.body("m", 10, "S", [], plain=True)
    assert "tools" not in b and "tool_choice" not in b and b["instructions"] == "S"
    assert rc.body("m", 10, "S", [])["tools"]


def test_handoff_picker_notes_what_a_screen_shows_and_carries_it_into_a_follow_up():
    """'find a good italian restaurant and put it in a note' (owner's Mac 12-18) searched, opened Notes, went back
    to the browser and waited: only action lines go from step to step. The model's `noted` is shown back to it as
    "Noted so far", and GoalMode keeps the notes (plus the request and its result) for CARRY_S."""
    from fastcu.goal import pickers as PK, live as GL
    import fastcu.goal.teacher as T

    class Screen:
        class context:
            candidates = []
    replies = ['{"option": "@wait", "text": "", "noted": "Lupa: 4.7, 170 Thompson St", "reason": "read"}',
               '{"option": "@done", "text": "", "noted": "", "reason": "ok"}']
    seen = []

    def complete(system, user, png):
        seen.append(user)
        return replies.pop(0)
    orig, T.user_text = T.user_text, (lambda g, h, ctx: "Goal\n\nOptions (id, tab, text):\nx")
    try:
        assert "noted" in PK._system() and "Noted so far" in PK._system()
        ch = PK.HandoffChooser(complete, "t")
        a = ch.choose("g", [], Screen())
        assert a.noted == "Lupa: 4.7, 170 Thompson St" and "noted:" in a.why
        ch.choose("g", ["Search the web"], Screen())
        assert "Noted so far: Lupa: 4.7, 170 Thompson St\n\nOptions" in seen[1]
        replies.append('{"option": "@wait", "noted": "x"}')
        ch.choose("another goal", [], Screen())                    # a new goal: its own notes
        assert "Noted so far" not in seen[2]

        gm = GL.GoalMode.__new__(GL.GoalMode)
        gm.notes, gm.notes_t, t = [], 0.0, [1000.0]
        gm.clock = lambda: t[0]
        carried = gm.carried_notes()
        carried += ["Lupa: 4.7", "earlier request 'find italian': done, ok"]
        gm.notes_t = 1000.0
        t[0] = 1000.0 + GL.CARRY_S - 1
        assert gm.carried_notes() == ["Lupa: 4.7", "earlier request 'find italian': done, ok"]
        follow = PK.HandoffChooser(lambda s, u, p: (seen.append(u), '{"option": "@done"}')[1], "t",
                                   notes=gm.carried_notes())
        follow.choose("now text that to sam", [], Screen())
        assert "Noted so far: Lupa: 4.7 | earlier request" in seen[-1]
        t[0] = 1000.0 + GL.CARRY_S + 1
        assert gm.carried_notes() == []
    finally:
        T.user_text = orig


def test_replay_find_italian_restaurants_and_put_them_in_a_note():
    """The owner's request (12-18), replayed through the hand-off loop with the screens the practice Mac showed:
    Finder -> Maps -> its search field (a SwiftUI field: a coordinate click focuses it, typed keys fill it) ->
    results -> Notes. The reasoning model (scripted here, answering as GPT-6.1 Sol did on the practice Mac) notes
    the results before it leaves Maps; the note step reads them back from "Noted so far"; each done step tells it
    what the Mac saw; a second click on the field is allowed (the picture may change where the list does not)."""
    from fastcu.goal import pickers as PK
    finder = ctx("f", "Finder", Candidate("app:Maps", "app", "Maps"), Candidate("app:Notes", "app", "Notes"))
    maps = ctx("m1", "Maps", Candidate("el:apple_maps-1", "element", "Apple Maps", app="Maps", detail="search field"),
               Candidate("app:Notes", "app", "Notes"),
               Candidate("route:type", "route", "Type text", slots=["text"], detail="into the focused field, no Enter"))
    typed = ctx("m2", "Maps", *maps.candidates,
                Candidate("el:olive", "element", "Olive Garden Italian Restaurant, 389 East Shaw Ave", app="Maps"),
                Candidate("el:luna", "element", "Luna Pizzeria & Italian Restaurant, 349 Pollasky Ave", app="Maps"))
    notes = ctx("n1", "Notes", Candidate("route:notes.new_note", "route", "New note with text", app="Notes",
                                         slots=["text"]), Candidate("app:Maps", "app", "Maps"))
    saved = ctx("n2", "Notes", Candidate("el:note", "element", "Italian near me: Olive Garden, Luna Pizzeria",
                                         app="Notes"))
    w = World(finder)
    posts = {"el:apple_maps-1": "clicked into it; the keyboard is in a text field", "route:type": "text is in the field"}
    moves = {("f", "app:Maps"): maps, ("m1", "route:type"): typed, ("m2", "app:Notes"): notes,
             ("n1", "route:notes.new_note"): saved}

    class Hands(FakeHands):
        def plan(self, cand, screen, pending="", values=None):
            p = H.Plan(cand.id, cand.kind, f"press {cand.text}", screen.front.get("name", ""), slots=values or {})
            cid = screen.context.id

            def run():
                self.world.acted.append(cand.id)
                self.world.now = moves.get((cid, cand.id), self.world.now)
                return H.Result(H.DONE, cand.id, cand.kind, p.what, post_check=posts.get(cand.id))
            p.run = run
            return p
    answers = iter([
        '{"option": "app:Maps", "text": "", "noted": "", "reason": "Maps finds restaurants"}',
        '{"option": "el:apple_maps-1", "text": "", "noted": "", "reason": "focus the search"}',
        '{"option": "el:apple_maps-1", "text": "", "noted": "", "reason": "focus it again"}',   # allowed (REPEATS_OK)
        '{"option": "route:type", "text": "good italian restaurants", "noted": "", "reason": "search"}',
        '{"option": "app:Notes", "text": "", "noted": "Olive Garden (389 East Shaw Ave); Luna Pizzeria (349 '
        'Pollasky Ave)", "reason": "results read; write them down"}',
        '{"option": "route:notes.new_note", "text": "Italian near me: Olive Garden, Luna Pizzeria", "noted": "", '
        '"reason": "write the note from my notes"}',
        '{"option": "@done", "text": "", "noted": "", "reason": "the note lists them"}'])
    users = []

    def complete(system, user, png):
        users.append(user)
        return next(answers)
    ch = PK.make_chooser("handoff", complete=complete, label="sol")
    o = GoalLoop(w.capture, ch, Hands(w), sleep=lambda s: None, out=lambda s: None, feedback=True,
                 max_steps=20).run("find good italian restaurants near me and put it in a note")
    assert o.status == "done", o.text
    assert w.acted == ["app:Maps", "el:apple_maps-1", "el:apple_maps-1", "route:type", "app:Notes",
                       "route:notes.new_note"]
    assert any("-> clicked into it; the keyboard is in a text field" in h for h in o.history)
    assert "Noted so far: Olive Garden (389 East Shaw Ave)" in users[5]


def test_feedback_mode_lets_a_button_be_pressed_again_when_only_the_picture_changes():
    """Calendar's "next day" twice (owner's Mac 12-18) ended stuck: the control list is the same every day."""
    nxt = Candidate("el:next_day-1", "element", "next day", app="Calendar", detail="button")
    w = World(ctx("c", "Calendar", nxt))
    seq = iter(["el:next_day-1", "el:next_day-1", P.DONE])
    ch = type("C", (), {"choose": lambda self, g, h, s: Choice(next(seq))})()
    o = loop(w, ch, feedback=True).run("go to the day after tomorrow")
    assert o.status == "done" and w.acted == ["el:next_day-1", "el:next_day-1"]
    o = loop(World(ctx("c", "Calendar", nxt)), Scripted({"c": "el:next_day-1"})).run("x")   # Kinglet: as before
    assert o.status == "stuck"
    w = World(ctx("c", "Calendar", nxt))                 # past REPEATS_OK: refused once with a note, then the end
    o = loop(w, Scripted({"c": "el:next_day-1"}), feedback=True).run("x")
    assert o.status == "stuck" and len(w.acted) == 3 + 3
    assert sum(h.startswith("not done: On screen: next day") for h in o.history) == 1


def test_feedback_mode_typing_the_mac_cannot_read_back_gets_one_more_try_only():
    """Owner's Mac 12-18: Gmail compose in Aside, route:type 7 times, 'could not read it back' each time."""
    ty = Candidate("route:type", "route", "Type text", slots=["text"])
    w = World(ctx("g", "Safari", ty))

    class Hands(FakeHands):
        def plan(self, cand, screen, pending="", values=None):
            p = super().plan(cand, screen, pending, values)
            run = p.run
            p.run = lambda: (lambda r: (setattr(r, "post_check", "typed keys, could not read it back"), r)[1])(run())
            return p
    o = GoalLoop(w.capture, Scripted({"g": "route:type"}), Hands(w), max_steps=20, settle_s=0,
                 sleep=lambda s: None, feedback=True).run("write the email")
    assert o.status == "stuck" and len(w.acted) == 2 + 2
    assert sum("could not read the text back" in h for h in o.history) == 1
