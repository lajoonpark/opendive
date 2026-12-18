"""Goal mode's loop: read the screen, pick the next step toward the goal, act, repeat (fastcu.goal.prompt).

    loop = GoalLoop(capture, chooser, hands, ask=..., stop=..., out=print, log=trace.log)
    outcome = loop.run("turn on dark mode", history=["Open app: System Settings"])

The chooser is either the local picker (`KingletChooser`: the bi-encoder shortlist + the 2B goal question,
nothing leaves the Mac) or, for practice runs only, the teacher (fastcu.goal.teacher.TeacherChooser). The
loop, its gates and its limits are the same code for both, so a practice run records exactly the actions the
student can take.

Gates and limits (the hand-off agent's manners, docs/handoff.md):
  * final-tier candidates (send, delete, quit, ...) and Terminal commands ask first (`ask`); a no ends the run;
  * `stop()` is checked before every capture and every action (the HUD's stop, Escape twice, own input);
  * at most `max_steps` actions and `max_seconds` of wall clock; at most `max_waits` waits in a row;
  * the same action on a screen that did not change since that action (same candidate texts) ends the run as
    stuck (no loops);
  * the hands' own checks (allowed apps, problems, front app moved) are kept: a failed action is put in the
    history ("failed: ...") and the picker gets one more look; two failures in a row end the run.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field, replace

from . import prompt as P

REPEATS_OK = 2       # feedback mode: the same action on an unchanged list this many times in a row is allowed
UNREAD_REPEATS_OK = 1  # ... but typing the Mac could not read back: one more try only (Gmail compose, 7 types)
DONE_STATUS, STUCK_STATUS, STOPPED, DECLINED, LIMIT, FAILED = "done", "stuck", "stopped", "declined", "limit", "failed"


@dataclass
class Choice:
    answer: str                       # candidate id, or P.WAIT / P.STUCK / P.DONE
    values: dict | None = None        # slot values for a route (None: the hands fill them from the goal)
    p: float | None = None            # the chooser's probability of its answer
    ms: float = 0.0
    who: str = ""                     # "kinglet" | "teacher:<model>"
    why: str = ""                     # the teacher's one-line reason (practice runs)
    scores: dict | None = None        # per option (kinglet), for the record
    label: dict | None = None         # practice runs (DaggerChooser): the teacher's answer on this screen
    noted: str = ""                   # the hand-off model's note of what this screen showed (pickers.NOTED_RULE)


@dataclass
class Step:
    index: int
    context: object                   # the Context the choice was made on (with the goal overlay)
    shown: list[str]                  # candidate ids the chooser was shown (shortlist), screen order
    history: list[str]                # history BEFORE this step (what the chooser read)
    choice: Choice
    status: str = ""                  # the hands' result status, or the fixed answer
    reason: str = ""
    ms: dict = field(default_factory=dict)


@dataclass
class GoalOutcome:
    goal: str
    status: str
    steps: list[Step]
    history: list[str]
    seconds: float
    text: str = ""

    @property
    def actions(self) -> int:
        return sum(1 for s in self.steps if not s.choice.answer.startswith("@"))


def _signature(ctx) -> tuple:
    return tuple(c.render() for c in ctx.candidates if c.kind in ("element", "menu"))


class GoalLoop:
    def __init__(self, capture, chooser, hands, *, ask=lambda what, why: False, stop=lambda: False, out=print,
                 log=lambda event, **d: None, dry_run: bool = False, max_steps: int = 12, max_seconds: float = 90.0,
                 max_waits: int = 3, settle_s: float = 0.6, sleep=time.sleep, clock=time.monotonic,
                 feedback: bool = False):
        """feedback (the reasoning-model picker): each action's line in the history says what the hands saw after
        it ("text is in the field", "focused=False"), and a repeat on an unchanged screen is refused once with a
        note before it ends the run. Off for Kinglet (its adapters were trained on the bare lines)."""
        self.capture, self.chooser, self.hands = capture, chooser, hands
        self.ask, self.stop, self.out, self.log = ask, stop, out, log
        self.dry_run = dry_run
        self.max_steps, self.max_seconds, self.max_waits = max_steps, max_seconds, max_waits
        self.settle_s, self.sleep, self.clock = settle_s, sleep, clock
        self.feedback = feedback

    def run(self, goal: str, history: list[str] | None = None) -> GoalOutcome:
        t0 = self.clock()
        history = list(history or [])
        steps: list[Step] = []
        waits = fails = 0
        last_sig = last_action = None
        warned = False
        repeats = 0
        last_post = ""
        self.log("goal", phase="start", goal=goal, history=list(history), dry_run=self.dry_run)

        def end(status: str, text: str = "") -> GoalOutcome:
            o = GoalOutcome(goal, status, steps, history, round(self.clock() - t0, 3), text)
            self.log("goal", phase="end", status=status, text=text, actions=o.actions, seconds=o.seconds)
            return o

        while True:
            if self.stop():
                return end(STOPPED, "stopped")
            if sum(1 for s in steps if not s.choice.answer.startswith("@")) >= self.max_steps:
                return end(LIMIT, f"{self.max_steps} steps")
            if self.clock() - t0 > self.max_seconds:
                return end(LIMIT, f"{self.max_seconds:.0f} s")
            tc = time.perf_counter()
            screen = self.capture()
            ctx = P.with_keys(screen.context)
            screen.context = ctx                         # (in place: a remote screen keeps its id)
            cap_ms = round((time.perf_counter() - tc) * 1000, 1)
            if self.stop():
                return end(STOPPED, "stopped")
            ch = self.chooser.choose(goal, history, screen)
            shown = getattr(self.chooser, "last_shown", None) or [c.id for c in ctx.candidates]
            st = Step(len(steps), ctx, list(shown), list(history), ch, ms={"capture": cap_ms, "choose": ch.ms})
            steps.append(st)
            self.log("goal", phase="choice", step=st.index, answer=ch.answer, p=ch.p, who=ch.who, why=ch.why,
                     values=ch.values, ms=st.ms)
            if ch.answer == P.DONE:
                st.status = DONE_STATUS
                return end(DONE_STATUS, ch.why or "done")
            if ch.answer == P.STUCK:
                st.status = STUCK_STATUS
                return end(STUCK_STATUS, ch.why or "nothing here gets closer to the goal")
            if ch.answer == P.WAIT:
                st.status = "wait"
                waits += 1
                if waits > self.max_waits:
                    return end(STUCK_STATUS, "the screen kept changing")
                self.sleep(self.settle_s)
                continue
            waits = 0
            cand = screen.candidate(ch.answer) if hasattr(screen, "candidate") else None
            if cand is None:
                cand = next((c for c in ctx.candidates if c.id == ch.answer), None)
            if cand is None:
                st.status, st.reason = FAILED, f"unknown candidate {ch.answer!r}"
                return end(FAILED, st.reason)
            sig = _signature(ctx)
            same = last_action == ch.answer and last_sig == sig
            repeats = repeats + 1 if same else 0
            # The reasoning model sees a screenshot: a press that changes only what the list does not show
            # (Calendar's next day, a stepper) may be repeated (owner's Mac 12-18: "next day" twice ended stuck).
            # Past REPEATS_OK it is refused once with a note, then the run ends. Kinglet: the first repeat ends it.
            limit = UNREAD_REPEATS_OK if "could not read" in last_post else REPEATS_OK
            if same and (not self.feedback or repeats > limit):
                if self.feedback and not warned:          # once: say so and let the picker try another way
                    warned = True                         # (owner's Mac 12-18: Maps' search field clicked again
                    st.status = "refused"                 # and again; the typed text never showed)
                    history.append(f"not done: {cand.render()} again (pressed {repeats} times in a row and the "
                                   "list of controls did not change; try another way)" if "could not read" not in
                                   last_post else f"not done: {cand.render()} again (done {repeats} times in a row; "
                                   "the Mac could not read the text back and the screen did not change; try "
                                   "another way, e.g. click into the field first, or finish with what you have)")
                    last_action = last_sig = None
                    repeats = 0
                    continue
                st.status = STUCK_STATUS
                return end(STUCK_STATUS, f"repeated {cand.render()!r} on an unchanged screen")
            plan = self.hands.plan(cand, screen, pending=goal, values=ch.values)
            line = P.step_text(cand, getattr(plan, "slots", None) or ch.values)
            if cand.tier == "final" or getattr(plan, "confirm_reason", ""):
                why = getattr(plan, "confirm_reason", "") or "it cannot be undone"
                if not self.ask(plan.what, why):
                    st.status = DECLINED
                    return end(DECLINED, f"not confirmed: {plan.what}")
            if self.stop():
                return end(STOPPED, "stopped")
            self.out(f"  [goal {st.index + 1}] {line}")
            r = self.hands.execute(plan, dry_run=self.dry_run)
            st.status, st.reason = r.status, getattr(r, "reason", "")
            st.ms["act"] = getattr(r, "ms", 0.0)
            self.log("goal", phase="act", step=st.index, answer=ch.answer, status=r.status,
                     kind=getattr(r, "kind", ""), what=getattr(r, "what", ""), reason=st.reason,
                     fallback=getattr(r, "fallback", None), post=getattr(r, "post_check", None))
            if self.feedback:
                tail = getattr(r, "post_check", None) or getattr(r, "reason", "") or ""
                self.out(f"  [goal {st.index + 1}] {r.status}" + (f": {tail}" if tail else ""))
            ok = r.ok if isinstance(getattr(r, "ok", None), bool) else st.status in ("ok", "dry_run")
            if ok:
                fails = 0
                post = str(getattr(r, "post_check", "") or "").strip()
                history.append(f"{line} -> {post[:120]}" if self.feedback and post else line)
                last_action, last_sig, last_post = ch.answer, sig, post
            else:                                        # one more look (a retry is allowed once)
                fails += 1
                last_post = ""
                history.append(f"failed: {line} ({st.reason})")
                if fails >= 2:
                    return end(FAILED, st.reason)
                last_action = last_sig = None
            self.sleep(self.settle_s)


# ---------------------------------------------------------------- the local chooser

def adapter_thinks(path: str | None) -> bool:
    """A goal adapter trained with goal.thought (its saved config.yaml says so)."""
    import os
    if not path or not os.path.exists(os.path.join(path, "config.yaml")):
        return False
    import yaml
    cfg = yaml.safe_load(open(os.path.join(path, "config.yaml"))) or {}
    return bool((cfg.get("goal") or {}).get("thought"))


def write_thought(model, prompt: str, max_new: int = 32) -> str:
    """The 2B read left to right (HF generate, greedy) after a thought prompt: one line, cleaned."""
    if hasattr(model, "write"):                      # fakes in tests
        return P.clean_thought(model.write(prompt))
    import torch
    tok = model.engine.tokenizer
    ids = tok(prompt, return_tensors="pt", add_special_tokens=False).input_ids[:, -1536:].to(model.device)
    nl = tok.encode("\n", add_special_tokens=False)
    with torch.no_grad():
        g = model.generate(input_ids=ids, attention_mask=torch.ones_like(ids), max_new_tokens=max_new,
                           do_sample=False, eos_token_id=[nl[-1]] + ([tok.eos_token_id] if tok.eos_token_id is not None else []))
    return P.clean_thought(tok.decode(g[0, ids.shape[1]:], skip_special_tokens=True).split("\n")[0])


def _model(which):
    """The object with system_one_batch behind a D1Which (loaded), an ObservedBig around one, or a fake."""
    for w in (which, getattr(which, "_big", None), getattr(which, "local", None)):   # local: inside a JevWhich
        if w is None:
            continue
        if hasattr(w, "system_one_batch"):
            return w
        pk = getattr(w, "picker", None)
        if pk is None and hasattr(w, "load"):
            w.load()
            pk = getattr(w, "picker", None)
        if pk is not None:
            return pk.model
    raise TypeError(f"no System One model behind {type(which).__name__}")


class KingletChooser:
    """The local picker in goal mode. Shown: every on-screen element of the front app and the keys (a goal's
    next click is usually one of them, and they are few), then the bi-encoder's top `k` of the rest for the
    goal's words; screen order kept. The 2B answers the goal question (fastcu.goal.prompt) over them.

    small: fastcu.live.brain.BiencWhen (or None: everything is shown); which: an object whose `.picker.model`
    has `system_one_batch` (fastcu.live.brain.D1Which after load(), or a fake); filler: the slot filler."""

    def __init__(self, small, which, *, k: int = 24, max_shown: int = 64, filler=None, think: bool = False):
        self.small, self.which, self.k, self.max_shown, self.filler = small, which, k, max_shown, filler
        self.read_values = False      # the 2B's own text read for typed words (System One "text"), not the filler
        self.think = think            # round-3 adapters: write a one-line thought before each pick after the first
        self.last_thought = ""
        self.last_thought_ms = 0.0
        self.last_shown: list[str] = []
        self.who = "kinglet"                   # "jev" when the question goes to Jev (fastcu.goal.pickers)

    def shortlist(self, goal: str, history: list[str], ctx) -> list[str]:
        # every app stays too: the bi-encoder was trained on one-step commands and ranks a goal's app poorly
        # ("what do i have next tuesday" lost app:Calendar, Jev run 12-16)
        shown = [c.id for c in ctx.candidates if c.kind in ("element", "key")]
        always = shown[:self.max_shown] + [c.id for c in ctx.candidates if c.kind == "app"]
        # past max_shown (a long open menu: ~280 fonts) elements are ranked with the rest, so "comic sans" finds
        # Comic Sans MS
        rest_ids = shown[self.max_shown:] + [c.id for c in ctx.candidates if c.kind not in ("element", "key", "app")]
        if self.small is None:
            picked = set(rest_ids)
        else:
            rest = replace(ctx, candidates=[c for c in ctx.candidates if c.id in set(rest_ids)])
            row = self.small.score(rest, goal)
            picked = set(row.get("shortlist", [])[:self.k])
        keep = set(always) | picked
        return [c.id for c in ctx.candidates if c.id in keep]

    def choose(self, goal: str, history: list[str], screen) -> Choice:
        t = time.perf_counter()
        ctx = screen.context
        shown = self.shortlist(goal, history, ctx)
        self.last_shown = shown
        keep = set(shown)
        sub = replace(ctx, candidates=[c for c in ctx.candidates if c.id in keep])
        state, q, opts = P.request(goal, history, sub)
        model = _model(self.which)
        self.last_thought, self.last_thought_ms = "", 0.0
        if self.think and history:
            t0 = time.perf_counter()
            self.last_thought = write_thought(model, P.thought_prompt(state, list(q["criteria"])))
            self.last_thought_ms = round((time.perf_counter() - t0) * 1000, 1)
            state = P.with_thought(state, self.last_thought)
        qs = {"pick": q}
        if self.read_values and any(list(c.slots) == ["text"] for c in sub.candidates if c.kind == "route"):
            qs["value"] = {"type": "text", "instructions": P.VALUE_READ}     # same pass: the 2B points at the words
        out = model.system_one_batch([(state, qs)])[0]
        scores = P.scores_from(out["answers"]["pick"]["probabilities"], opts)
        best = max(scores, key=lambda k: scores[k])
        values = None
        cand = next((c for c in sub.candidates if c.id == best), None)
        read = (out["answers"].get("value") or {}) if "value" in qs else {}
        if cand is not None and list(cand.slots) == ["text"] and read.get("text") and (read.get("found") or 0) >= 0.5:
            values = {"text": str(read["text"]).strip()}
        elif cand is not None and cand.slots:
            from ..live import slots as SL
            values, _src = SL.fill_route(cand, SL.goal_text(goal), self.filler)
        return Choice(best, values, scores[best], round((time.perf_counter() - t) * 1000, 1), self.who,
                      scores=scores, why=(f"thought ({self.last_thought_ms:.0f} ms): {self.last_thought}"
                                          if self.last_thought else ""))
