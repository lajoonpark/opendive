"""Goal mode in the live session (python -m fastcu.live --goal): a hand-off that stays on the Mac.

When the one-step system hands a command off (the 2B answered "needs planning or several steps") and the
online hand-off is not on, the session gives the rest of the command to GoalMode: the GoalLoop with the
local chooser (the same bi-encoder and 2B as the one-step system, so no extra memory), the session's own
screen reader, hands, confirmations and stop. The actions already taken in this command are its history.
On by default (settings goal.on; --no-goal turns it off). With Reasoning on (handoff.mode online) the hand-off
goes through the same loop with the reasoning model picking each step (online_chooser), instead of the
screenshot agent; with Reasoning off the local picker (Kinglet, or Jev when it picks one-step actions) does.
"""
from __future__ import annotations

import time

from .loop import GoalLoop
from .pickers import make_chooser

CARRY_S = 300.0     # a follow-up request ("now text that to sam") within this long after a hand-off ended sees its
                    # notes and its request and result (the reasoning model's notes, fastcu.goal.pickers.NOTED_RULE)


class GoalMode:
    def __init__(self, small, big, *, filler=None, max_steps: int = 12, max_seconds: float = 90.0, k: int = 24,
                 picker: str = "kinglet", values: dict | None = None, chooser=None, online: bool = True,
                 goal_adapter: str | None = None):
        """picker: fastcu.goal.pickers.PICKERS (kinglet: the 2B on this Mac; jev; handoff: the hand-off model),
        the picker when Reasoning is off. online: hand-offs with Reasoning on also run here (online_chooser)."""
        self.picker, self.online, self.values = picker, online, dict(values or {})
        self.chooser = chooser or make_chooser(picker, small=small, big=big, filler=filler, k=k, values=values)
        self.max_steps, self.max_seconds = max_steps, max_seconds
        self.last = None
        self.notes: list[str] = []          # the reasoning model's notes, carried CARRY_S into a follow-up
        self.notes_t = 0.0                  # monotonic time the last hand-off with notes ended
        self.clock = time.monotonic
        # the goal-mode 2B adapter (a post-training round on multi-step practice runs) for the steps here; the
        # one-step adapter keeps every first action. Loaded next to it on the same base (D1Which.add_adapter).
        self.big, self.goal_adapter = big, None
        if goal_adapter and big is not None and hasattr(big, "add_adapter"):
            big.add_adapter("goal", goal_adapter)
            self.goal_adapter = goal_adapter

    def carried_notes(self) -> list:
        """The notes list for the next hand-off: the last one's, when it ended under CARRY_S ago, else empty."""
        if self.notes and self.clock() - self.notes_t > CARRY_S:
            self.notes.clear()
        del self.notes[:-12]                           # the newest dozen
        return self.notes

    def online_chooser(self, handoff, hands):
        """The reasoning model of the Settings hand-off as picker, with a screenshot each step (the hand-off
        already says the model sees the screen). Built per hand-off, so Settings changes apply at once. Its
        notes are GoalMode's (carried into a follow-up request)."""
        def shot():
            try:
                return hands.ops.screenshot().png
            except Exception:                          # noqa: BLE001 - no Screen Recording: text only
                return None
        return make_chooser("handoff", values=dict(handoff.values), screenshot=shot, notes=self.carried_notes())

    def reasoning_chooser(self, handoff, hands):
        """With Reasoning on: the reasoning model, or Kinglet first with it as the escalation (goal.kinglet_first)."""
        online = self.online_chooser(handoff, hands)
        v = {**self.values, **dict(getattr(handoff, "values", {}) or {})}
        if v.get("goal.kinglet_first"):
            from .pickers import EscalatingChooser
            return EscalatingChooser(self.chooser, online, below=float(v.get("goal.escalate_below", 0.5)))
        return online

    def run(self, text: str, session, chooser=None, where: str | None = None, max_steps: int | None = None,
            max_seconds: float | None = None):
        gate = getattr(session, "stop_gate", None)
        goal = text.strip()
        where = where or ("locally" if self.picker == "kinglet" else f"with {self.picker}")
        session.out(f"  [goal] working on it {where}: {goal!r}")

        def ask(what: str, why: str) -> bool:
            q = f"  confirm: {what} -- {why}?"
            session._note("ask", candidate="goal", what=what, reason=why, text=None, asked=not session.dry_run)
            if session.dry_run:
                session.out(q + "  (dry run: not asked)")
                return False
            return bool(session._ask(q))

        loop = GoalLoop(session.capturer.capture, chooser or self.chooser, session.hands, ask=ask,
                        stop=lambda: bool(gate is not None and gate.closed), out=session.out, log=session.trace.log,
                        dry_run=session.dry_run, max_steps=1 if session.dry_run else (max_steps or self.max_steps),
                        max_seconds=max_seconds or self.max_seconds,
                        feedback=chooser is not None and chooser is not self.chooser)   # the reasoning model
        from ..mac import walk as W
        hands = session.hands
        hands.goal_steps, W.GOAL_READ = True, True    # goal mode's own fallbacks and wider screen read
        before = self.big.use_adapter("goal") if self.goal_adapter else None
        try:
            self.last = loop.run(goal, history=list(session.acted))
        finally:
            hands.goal_steps, W.GOAL_READ = False, False
            if before is not None:
                self.big.use_adapter(before)
        session.out(f"  [goal] {self.last.status}: {self.last.text} ({self.last.actions} actions, {self.last.seconds:.1f} s)")
        if getattr(chooser, "notes", None) is self.notes or getattr(getattr(chooser, "then", None), "notes", None) is self.notes:
            self.notes.append(f"earlier request {goal!r}: {self.last.status}, {self.last.text}"[:400])
            self.notes_t = self.clock()
        return self.last
