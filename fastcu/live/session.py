"""The live loop: words in, decisions, actions out, everything traced.

    word -> (fresh capture if a new step starts) -> policy.hear -> for each Decision:
              not terminal: print it, nothing happens
              @none:        say so; the step ends
              @handoff:     the rest of the command goes to the reasoning agent: printed (local, the default) or,
                            in online mode, the online agent at the end of the command (fastcu.agent, docs/handoff.md)
              candidate:    plan (read-only checks) -> allow-list -> screen still the same? ->
                            confirm if final tier / typing into a terminal -> execute (or dry run)
            then the step is over: the next word starts a new step on a FRESH capture; words the
            policy carried over (the connective) are heard again in that step.

Safety defaults (also in docs/live.md): dry run unless execute=True; the confirm question for every
final-tier action and for any typing into a terminal, also when executing; no action when the
front app changed since the capture (capture again, decide again, once); the stop word / Ctrl-C
drop everything pending; the trace stays local.

The stop word ("stop") is held for one word: followed by end of speech (or said twice) it drops the
command; followed by any other word ("stop the music") it is an ordinary word of the command.

Asynchronous 2B (the whenbig policy with `launch`, fastcu.live.policy_whenbig): `run` then reads the
words on a reader thread and the 2B runs on a worker thread (`BigWorker`); both post into ONE event
queue that this thread drains in order, so the policy, the screen and the hands are only ever touched
here. An answer that comes back is applied with the policy's validity rule (stale answers are logged
and dropped). End of speech waits for the answers the open step still needs. A confirmation question
is answered with the next typed / spoken word ("y" / "yes"; anything else is no).

Live text (the whenbig policy with settings.live_text; docs/live.md "Live text"): decisions carry
`typing` = start / update / commit / cancel. START: the route's live form (Hands.live) prepares the field
(allow-list checked; a blocked or untypable route only shows the text, "preview"); after every word the
text so far is put there by diff (fastcu.livetext.typed_text, mode "agree": the words two successive slot
fills agree on, about one word behind speech), only after checking that the front app is still the captured
one (else typing stops, nothing more is typed anywhere, and the step commits nothing); COMMIT: the final
text (fastcu.livetext.committed_text: the slot filler on the step's words, every word from a connective kept
as text on), the usual confirmation for final tier / terminals (the question shows the text), then Enter or
the route's equivalent; a connective whose words turn out to be a new command: those words are removed from
the field (the commit's text is the words before it) and the next step acts on them; CANCEL (another answer, a declined confirmation, the stop
word, Ctrl-C): exactly the typed text is removed. Dry run only prints `[typing] ...` / `[enter]` /
`[cancel]`. Every event is traced ("typing").

Interface (fastcu.ui, docs/ui.md): an optional `observer` gets every trace record as it is logged, each heard
word and the confirmation question before it is asked; without one nothing changes.
"""
from __future__ import annotations

import queue
import re
import threading
import time
from dataclasses import dataclass

from .. import livetext as T
from ..schema import HANDOFF, NONE, NOT_YET
from ..whenbig import END_FLOOR_WHO
from .. import fastpath as FP
from .. import skills as SK
from . import hands as H
from .policy import Decision, Policy
from .policy_whenbig import Word, arrival
from .speech import END, REVISE, STOP, WORD, WordEvent
from .trace import Trace, context_record, decision_record


@dataclass
class BigAnswer:
    moment: object
    row: dict | None
    ms: float
    error: Exception | None = None


class BigWorker:
    """One background thread that runs the 2B calls the policy launches (BigQueue keeps at most one in
    flight) and posts each answer to the session's event queue."""

    def __init__(self, big, events: "queue.Queue"):
        self.big, self.events = big, events
        self.todo: queue.Queue = queue.Queue()
        self.thread = threading.Thread(target=self._run, name="fastcu-2b", daemon=True)
        self.thread.start()

    def __call__(self, m) -> None:          # the policy's `launch`
        self.todo.put(m)

    def _run(self) -> None:
        while True:
            m = self.todo.get()
            if m is None:
                return
            t = time.perf_counter()
            try:
                row, err = self.big.score(m.context, m.pending, m.small.get("shortlist")), None
            except Exception as e:          # reported on the session's thread
                row, err = None, e
            self.events.put(BigAnswer(m, row, (time.perf_counter() - t) * 1000, err))

    def close(self) -> None:
        self.todo.put(None)


_EOF = object()


class _HoldOver:
    """Posted by the hold timer: the words a slot command waited for did not come."""
    def __init__(self, token: int):
        self.token = token


# A command that is only the words before a slot ("type in", "search for") and then a pause: the slot comes in
# the next breath (owner, 12-17: "type in" ... "how's it going" became two commands). The command is held open
# for HOLD_S instead of ending; anything said in that time is its slot. Nothing else waits longer.
SLOT_OPENERS = frozenset(tuple(p.split()) for p in (
    "type", "type in", "type out", "type that", "write", "write in", "write out", "enter",
    "search", "search for", "search the web for", "search google for", "google", "look up", "look for",
    "find", "play", "go to", "text", "message", "send a message to", "send a text to", "tell", "remind me to",
    "new note", "make a note", "note"))
HOLD_S = 3.0
# A command that starts with a connective right after a command that did nothing is the rest of a sentence a pause
# split (owner, 12-18: "fine good italian restaurant sneer" / "and me" / "knee" all @none, then "and put it in a
# note" picked Terminal's Shell > Export Text As...). On its own it may not pick a menu item or a system action.
CONNECTIVES = frozenset(("and", "then", "also", "plus"))
FOLLOW_S = 5.0
# A spoken yes to a confirmation (owner, 12-18: "Can I verbally confirm?"); anything else is no. "confirmed" and
# Earlybird's "conferent" for "confirm" (heard on his Mac) count; "do" / "go" only start "do it" / "go ahead".
YES_WORDS = frozenset(("y", "yes", "yeah", "yep", "yup", "sure", "okay", "ok", "confirm", "confirmed", "conferent",
                       "do", "go"))
YES_PAIRS = frozenset((("do", "it"), ("go", "ahead"), ("yes", "please"), ("okay", "sure")))
GENERIC_KINDS = frozenset(("menu", "system"))
NOISE_LEAD = frozenset(("and", "then", "now", "please", "ok", "okay", "so", "also", "um", "uh", "mm", "hmm", "hm",
                        "ah", "oh", "er", "erm", "eh", "huh", "yeah", "yep", "well"))


def _plain(words) -> list[str]:
    return [w for w in re.sub(r"[^a-z0-9' ]", " ", " ".join(str(x) for x in words).lower()).split()]


# A command cut at a pause after a lone verb or a word that needs more (owner, 12-18: "draft an email to sam"
# became "Nothing does draft" + "Nothing does an email to sam"): held open like a slot opener.
LONE_VERBS = frozenset(("draft", "compose", "email", "send", "open", "launch", "start", "create", "make", "reply",
                        "forward", "call", "show", "switch", "turn", "set", "add", "put", "copy", "move", "close",
                        "quit", "go", "find", "look", "check", "summarize", "book", "schedule", "remind", "write",
                        "text", "message", "tell", "ask", "search", "play", "type", "new"))
DANGLING = frozenset(("to", "for", "a", "an", "the", "my", "your", "into", "with", "about", "called", "named",
                      "saying", "and", "then", "of", "from", "at", "is"))   # never "on", "in", "up", "that": they end commands
HOLDS = 3                                       # at most this many held pauses in one command
# A pause whose end decision is "nothing on this screen does it" (the models' own verdict, not a word list): the
# person may not be done ("draft" ... "an email to sam"). The command stays open this long; words said in that
# time join it and the step is decided again with all of them. Only commands that would do nothing wait, so
# nothing that acts is ever later. Not while the hold keys are down (the release is the end).
NONE_HOLD_S = 2.5


def slot_opener(pending: str) -> bool:
    """The command so far is only a slot command's opening words ("type in", "and search for"), a lone verb
    ("draft", "open"), ends with a word that needs more ("draft an email to", "open the"), or could still become
    a mail / text command (fastcu.skills.holding). Complete commands are never held."""
    ws = _plain([pending])
    while ws and ws[0] in NOISE_LEAD:
        ws = ws[1:]
    if not ws:
        return False
    if tuple(ws) in SLOT_OPENERS or (len(ws) == 1 and ws[0] in LONE_VERBS) or ws[-1] in DANGLING:
        return True
    try:
        return SK.partial(ws)
    except Exception:                            # noqa: BLE001 - a rule's error never holds a command
        return False


def noise(pending: str) -> bool:
    """A whole command that is no command: only fillers, or one or two letters ("m", "mm"; a stray "m" quit
    Messages on the owner's Mac, 12-17)."""
    ws = _plain([pending])
    real = [w for w in ws if w not in NOISE_LEAD]
    return bool(ws) and (not real or (len(real) == 1 and len(real[0]) <= 2 and real[0] not in ("go", "up")))


@dataclass
class _NoneHoldOver:
    token: int


class _Observed:
    """The trace, also handed to an observer (the interface, fastcu.ui.engine): every record as it is
    logged, with the session. Everything else is the trace's own."""

    def __init__(self, trace: Trace, observer, session: "Session"):
        self._trace, self._observer, self._session = trace, observer, session

    def log(self, event: str, **data) -> dict:
        rec = self._trace.log(event, **data)
        self._observer(rec, self._session)
        return rec

    def __getattr__(self, name):
        return getattr(self._trace, name)


# first words of a command that the final reading may not turn into something else ("click" -> "clock")
COMMAND_VERBS = frozenset(
    "open launch start switch go jump bring pull show hide click press tap select choose pick hit play pause "
    "resume stop skip type write draft compose send search find look close quit minimize scroll new create make "
    "save copy paste cut delete undo redo mute unmute turn set focus remember forget reply forward zoom".split())


def _covered(done: list[str], new: list[str]) -> int:
    """How many of the `new` words say what the `done` words said: the prefix of `new` whose letters are the
    fewest edits from the letters of `done` (by letters, not words: "spot if i" is "spotify"; ties: the
    length closest to it)."""
    a = "".join(w.lower() for w in done)
    if not a:
        return 0
    b, ends = "", [0]
    for w in new:
        b += w.lower()
        ends.append(len(b))
    row = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        prev, row = row, [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            row[j] = min(prev[j] + 1, row[j - 1] + 1, prev[j - 1] + (a[i - 1] != b[j - 1]))
    return min(range(len(ends)), key=lambda j: (row[ends[j]], abs(ends[j] - len(a))))


class Session:
    def __init__(self, policy: Policy, capturer, hands: H.Hands, *, trace: Trace | None = None, out=print,
                 ask=None, dry_run: bool = True, stop_words=("stop",), settle_s: float = 0.3, small=None,
                 events: "queue.Queue | None" = None, observer=None, handoff=None):
        """observer(record, session): optional (the interface); gets every trace record and the confirmation
        question before it is asked. Without one nothing changes.
        handoff: optional fastcu.agent.Handoff (docs/handoff.md). None, or its mode "local": a hand-off is the
        one line it always was; "online": the online agent runs at the end of the command."""
        self.policy, self.capturer, self.hands = policy, capturer, hands
        self.observer = observer
        self.trace = trace or Trace(None)
        if observer is not None:
            self.trace = _Observed(self.trace, observer, self)
        self.out = out
        self.ask = ask or (lambda q: False)
        self.dry_run = dry_run
        self.stop_words = {w.lower() for w in stop_words}
        self.settle_s = settle_s
        self.small = small                     # optional: has warm(context) -> ms (screen encode)
        self.screen = None
        self.handoff: list[str] | None = None
        self.stop_held = False
        self.words: list[str] = []
        self.events = events                     # async mode: words and 2B answers, in arrival order
        self.deferred: list = []                 # events held back while a command's end is pending
        self.ending = False                      # async: end of speech heard, answers still to come
        self.eof = False                         # async: the word source is exhausted
        self.live: H.LiveText | None = None      # live text: the step's typing run
        self._values: dict = {}                  # live text: slot values of the run, by (words, kept)
        self.handoff_ctl = handoff                  # fastcu.agent.Handoff or None (local: nothing is sent)
        self.stop_gate = None                    # the interface's StopGate (fastcu.ui.engine.Engine sets it)
        self.lead = True                         # no real word of this command yet (fillers before it are dropped)
        self.heard: list[str] = []               # the command's words as they came (each once)
        self.done_n = 0                          # how many of them belong to steps that are finished
        self.memo: tuple[str, list] | None = None   # "remember ..." / "forget ...": (which, the command's words)
        self.dot: str | None = None              # a known site just opened at its name: "dot com" after it is dropped
        self.goal_ctl = None                     # fastcu.goal.live.GoalMode or None: local goal mode for hand-offs
        self.acted: list[str] = []               # this command's actions, as goal mode's history reads them
        self.steps: list[str] = []               # this command's step answers (a connective starts a step)
        self.missed: list[str] = []              # steps that ended "nothing on this screen does ..."
        self.hold_used = False                   # this command is held open at a pause now (slot_opener)
        self.holds = 0                           # held pauses in this command so far (at most HOLDS)
        self.none_held: Decision | None = None   # an end decision of "nothing does it", held open (NONE_HOLD_S)
        self.rejoined = False                    # this command's first cut at a connective was undone
        self.held_listen = False                 # the hold keys are down: only their release ends the command
        self.hold_token = 0
        self.carried = 0                         # words heard before the pause it was held open at
        self.prev_nothing_t: float | None = None # when the last command ended, if it did nothing at all

    @property
    def asynchronous(self) -> bool:
        return bool(getattr(self.policy, "asynchronous", False))

    # -- events
    def run(self, source) -> None:
        if self.asynchronous:
            return self.run_async(source)
        for ev in source.events():
            self.on_event(ev)

    def run_async(self, source) -> None:
        """Words from a reader thread and 2B answers from the worker, handled here in arrival order.
        The policy's `launch` must post BigAnswer events into self.events (see `BigWorker`)."""
        if self.events is None:
            raise RuntimeError("async session: create it with events=queue.Queue() shared with the BigWorker")
        self.eof = False

        def read():
            try:
                for ev in source.events():
                    self.events.put(ev)
            finally:
                self.events.put(_EOF)
        threading.Thread(target=read, name="fastcu-words", daemon=True).start()
        while True:
            if self.deferred and not self.ending:
                ev = self.deferred.pop(0)
            elif self.eof and not self.ending and not self._waiting():
                break
            else:
                ev = self.events.get()
            if ev is _EOF:
                self.eof = True
                continue
            self.dispatch(ev)

    def dispatch(self, ev) -> None:
        """One event of the async loop (also usable step by step in tests)."""
        if isinstance(ev, BigAnswer):
            self.on_big(ev)
        elif isinstance(ev, _HoldOver):
            if not self.ending:
                self._hold_over(ev)
        elif isinstance(ev, _NoneHoldOver):
            if not self.ending:
                self._none_hold_over(ev)
        elif self.ending:
            self.deferred.append(ev)             # the next command starts once this one is over
        else:
            self.on_event(ev)

    def _waiting(self) -> bool:
        return self.asynchronous and self.policy.waiting()

    def on_big(self, ans: BigAnswer) -> None:
        if ans.error is not None:
            self.trace.log("error", where="2b", error=repr(ans.error))
            raise ans.error
        ds = self.policy.on_big(ans.moment, ans.row, ans.ms)
        for d in ds:
            if d.stale:
                self.trace.log("stale_answer", step=d.step, word_index=d.word_index, big_ms=round(ans.ms, 1))
                self.out(f"  [2B answer for '{d.pending}' came back too late: dropped]")
        self._handle([d for d in ds if not d.stale])
        if self.ending:
            self._continue_end()

    def on_event(self, ev: WordEvent) -> None:
        if ev.kind == STOP:
            self.drop("ctrl-c")
        elif ev.kind == END:
            self.end()
        elif ev.kind == WORD:
            self.word(ev.text, ev.t)
        elif ev.kind == REVISE:
            self.revise(ev.text)

    def revise(self, text: str) -> None:
        """Voice, right before the end of a command: its words as the recogniser finally read them. Words are
        passed on as they are emitted, and the final reading of the whole utterance is often better ("and play
        yeah play kind of by davis davis" was finally read "and play a kind of blue by miles davis": owner's
        Mac, 2026-12-15). What was acted on stays; the step that is not finished starts again with the final
        words. Nothing is acted on later than before: early actions are untouched."""
        new, old = text.split(), list(self.heard)
        k = min(self.done_n, len(old))
        c = min(self.carried, len(old))
        if c > k:                                # held open: the final reading is of this breath's words only
            if self.handoff is not None:
                return
            tail = self._keep_emitted(old[c:], new)
            if [w.lower() for w in tail] == [w.lower() for w in old[c:]]:
                return
            tail = old[k:c] + tail               # the words before the pause are said again with it
        else:
            tail = self._keep_emitted(old[k:], new[_covered(old[:k], new):])
        if [w.lower() for w in tail] == [w.lower() for w in old[k:]]:
            return
        self.trace.log("revise", heard=" ".join(old), final=" ".join(new), kept=k)
        self.out(f"  [final reading] {' '.join(old[k:])!r} -> {' '.join(tail)!r}")
        self._note("revise", keep=k)
        if self.handoff is not None:             # the rest goes to the agent as text: only the text changes
            self.handoff = list(tail)
            self.heard = old[:k] + tail
            for w in tail:
                self._note("heard", word=w)
            self._note("revise_done")
            return
        self._live_cancel("the final reading differs")
        self.policy.reset()
        self.screen, self.stop_held, self.memo, self.dot = None, False, None, None
        self.heard, self.words, self.lead = old[:k], list(old[:k]), k == 0
        for w in tail:
            self.word(w)
        self._note("revise_done")

    def _keep_emitted(self, emitted: list, final: list) -> list:
        """The final reading is not always the better one (owner's Mac, 2026-12-15: "click compose" was emitted,
        finally read "clock compose", and nothing happened). Word for word, when both have as many words: an
        emitted first word that is a command verb stays when the final one is not; elsewhere an emitted word
        that is on the screen (in a candidate's name) stays when the final one is not."""
        if len(emitted) != len(final):
            return final
        seen = set()
        if self.screen is not None:
            for c in self.screen.context.candidates:
                seen.update(re.findall(r"[a-z0-9]+", (c.text or "").lower()))
        out, first = [], True
        for e, f in zip(emitted, final):
            el, fl = e.lower().strip(".,!?"), f.lower().strip(".,!?")
            lead = first and (el in FP.LEAD_WORDS or SK.filler(e))
            keep = el != fl and ((first and not lead and el in COMMAND_VERBS and fl not in COMMAND_VERBS)
                                 or (not first and el in seen and fl not in seen))
            out.append(e if keep else f)
            first = first and lead
        return out

    def word(self, w: str, t: float | None = None) -> None:
        self._note("heard", word=str(w))
        self.heard.append(str(w))
        if self.none_held is not None:           # the person was not done: decide again with every word
            self._resume_held()
        if self.dot is not None:                 # "go to gmail" opened Gmail at "gmail"; "dot com" says no more
            dot, self.dot = self.dot, None
            if dot == "tld" or str(w).lower().strip(".,!?") == "dot":
                self.dot = "tld" if dot == "site" else None
                self.words.append(w)
                self.trace.log("word", word=w, dropped="the address was already opened by its name")
                return
        if self.lead and SK.filler(w):           # "ah great can you open my browser": said, shown, not part of it
            self.trace.log("word", word=w, dropped="a filler before the command")
            return
        self.lead = False
        if self.memo is None and self.handoff is None and not self.stop_held:
            which = SK.memory_command([*self.words, w])
            if which is not None:                # the command starts with "remember" / "forget": no model, no
                self.memo = (which, [])          # screen; the whole command goes to the memory at its end
                if which == "spell":             # "shiv on spelled ...": the name came before the word
                    self.memo = ("remember", [str(x) for x in self.words])
                self._live_cancel("a memory command")
                self.policy.reset()              # lead words ("please") had started a step
                self.screen = None
        if self.memo is not None:
            self.memo[1].append(str(w))
            self.words.append(w)
            self.trace.log("word", word=w, memory=True)
            return
        if self.handoff is not None:
            self.handoff.append(w)
            self.words.append(w)
            self.trace.log("word", word=w, handoff=True)
            return
        if w.lower().strip(".,!?") in self.stop_words:
            if self.stop_held:                   # "stop stop"
                self.drop("stop word")
                return
            self.stop_held = True
            return
        if self.stop_held:                       # "stop" was an ordinary word
            self.stop_held = False
            self._hear(self._stop_word_text())
        self._hear(w if isinstance(w, Word) else Word(w, t))

    def _stop_word_text(self) -> str:
        return sorted(self.stop_words)[0]

    def _hear(self, w: str) -> None:
        t = time.perf_counter()
        w = w if isinstance(w, Word) else Word(w)
        self.words.append(w)
        self._ensure_step()
        ds = self.policy.hear(w)
        ms = round((time.perf_counter() - t) * 1000, 1)
        self.trace.log("word", word=w, ms=ms)
        self._handle(ds)

    def end(self) -> None:
        if self.memo is not None:
            self._memo_end()
            return
        if self.stop_held:
            self.drop("stop word")
            return
        if self.handoff is None and not self._waiting() and SK.only_lead(self.policy.pending):
            self.trace.log("end", utterance=" ".join(self.words), ignored="only lead words")
            self._reset()                        # "... and" before a pause: no command, and nothing is said about it
            return
        if self.handoff is None and not self.acted and not self.policy.committed and noise(self.policy.pending):
            self.out(f"  [ignored] {self.policy.pending!r} is not a command")
            self.trace.log("end", utterance=" ".join(self.words), ignored="noise")
            self._reset()
            return
        if self._hold_open():
            return
        if self.asynchronous:
            self.ending = True
            self._continue_end()
            return
        if self.handoff is not None:
            text = " ".join(self.handoff)
            self._handed_off(text)
        else:
            for _ in range(5):                   # carried words after the end start one more step
                if self.handoff is not None or self.policy.context is None or self.policy.committed \
                        or not self.policy.pending:
                    break
                self._handle(self.policy.end_of_speech())
            self._missed_to_handoff()
            if self.handoff is not None:
                text = " ".join(self.handoff)
                self._handed_off(text)
        self.trace.log("end", utterance=" ".join(self.words))
        self._reset()

    def _missed_to_handoff(self) -> None:
        """A command of several steps ("X and Y", "X, then Y") where a step found nothing to do on the screen
        is a multi-step task for the reasoning agent: the whole sentence goes to it, with what the steps
        before already did as its history (session.acted). Seen on the owner's Mac 12-18: "search youtube
        for ... and open the latest episode", "copy the title ... and paste it into my note", "turn on dark
        mode, then turn it back off" each split at the connective and ended with a step that did nothing."""
        if self.handoff is not None or self.memo is not None:
            return
        if len(self.steps) < 2:                  # one step that holds a connective (a rejoined "X and Y")
            if not (self.rejoined and self.missed
                    and any(w in CONNECTIVES for w in _plain(self.missed[-1].split())[1:])):
                return
            self.handoff = [str(w) for w in self.heard]
            self.out(f"  [hand-off] '{self.missed[-1]}' found nothing to do: the whole command goes to the agent")
            self.trace.log("handoff_missed", missed=list(self.missed), steps=list(self.steps), acted=list(self.acted))
            return
        # only a step the person began with a connective ("and ...", "then ..."): a leftover piece after an
        # action that fired on its own ("lower the volume" acted, "a bit" found nothing) is not a task
        if not any(_plain(m.split()[:1]) and _plain(m.split()[:1])[0] in CONNECTIVES for m in self.missed):
            return
        self.handoff = [str(w) for w in self.heard]   # each word once (carried connectives are heard again)
        self.out(f"  [hand-off] a step of this command found nothing to do ({self.missed[0]!r}): "
                 "the whole command goes to the agent")
        self.trace.log("handoff_missed", missed=list(self.missed), steps=list(self.steps), acted=list(self.acted))

    def _hold_open(self) -> bool:
        """At the pause after a slot command's opening words: keep the command open for HOLD_S (async runs)."""
        if (self.events is None or self.held_listen or self.holds >= HOLDS or self.handoff is not None
                or self.memo is not None
                or self.policy.committed or not slot_opener(self.policy.pending)
                or (self.hold_used and len(self.heard) <= self.carried)):   # the hold ran out: no new words
            return False
        self.hold_used = True
        self.holds += 1
        self.hold_token += 1
        self.carried = len(self.heard)
        tok, q = self.hold_token, self.events
        t = threading.Timer(HOLD_S, lambda: q.put(_HoldOver(tok)))
        t.daemon = True
        t.start()
        self.out(f"  [waiting] {self.policy.pending!r}: the next words go with it ({HOLD_S:.0f} s)")
        self.trace.log("hold", pending=self.policy.pending, seconds=HOLD_S)
        return True

    def _hold_over(self, ev: _HoldOver) -> None:
        if ev.token != self.hold_token or not self.hold_used or len(self.heard) > self.carried:
            return                               # words came (the command goes on), or it ended already
        self.end()

    def _memo_end(self) -> None:
        """The end of a "remember ..." / "forget ..." command: the owner's memory file (fastcu.memory) takes
        it. Show me: it is read and answered, nothing is saved."""
        import copy
        which, words = self.memo
        mem = SK.active()
        if self.dry_run:
            mem = copy.deepcopy(mem)
            mem.path, mem.problem = None, ""
        text = " ".join(words)
        note = mem.forget(text) if which == "forget" else mem.remember(text)
        sub = note.sub
        if self.dry_run and note.ok:
            sub = "Show me: not saved"
        self.out(f"  [memory] {note.text}" + (f": {sub}" if sub else ""))
        self.trace.log("memory", what=which, ok=note.ok, text=note.text, sub=sub)
        if note.ok and not self.dry_run:
            SK.changed()                               # the recogniser re-reads the names it leans to
        self.trace.log("end", utterance=" ".join(self.words))
        self._reset()

    def _handed_off(self, text: str) -> None:
        """The end of a command that was handed off: local (one line, nothing sent) or the online agent."""
        ho = self.handoff_ctl
        goal = self.goal_ctl
        if ho is not None and ho.mode == "online":
            if goal is not None and getattr(goal, "online", False):
                # Reasoning on: goal mode's step harness, the reasoning model picking each step
                if not ho.confirm(text, self):
                    return
                try:
                    chooser = (goal.reasoning_chooser(ho, self.hands) if hasattr(goal, "reasoning_chooser")
                               else goal.online_chooser(ho, self.hands))
                except Exception as e:                # noqa: BLE001 - no client: the screenshot agent tries
                    self.out(f"  [goal] the reasoning model can't pick steps ({type(e).__name__}: {e}); "
                             "the online agent takes it")
                    ho.run(text, self, confirmed=True)
                    return
                goal.run(text, self, chooser=chooser, where=f"with {ho.label}",
                         max_steps=int(ho.values.get("handoff.max_steps", 20)),
                         max_seconds=float(ho.values.get("handoff.max_seconds", 180.0)))
                return
            ho.run(text, self)
            return
        if goal is not None:                          # local goal mode (fastcu.goal): nothing leaves the Mac
            goal.run(text, self)                      # (Jev's cloud steps only when actions.model is jev)
            return
        if ho is None:
            self.out(f"  [hand-off] the reasoning agent would get: {text!r} (not integrated yet)")
        else:
            self.out(f"  [hand-off] needs the online agent; local only is on, nothing was sent: {text!r}")
        self.trace.log("handoff", text=text)

    def _continue_end(self) -> None:
        """Async end of speech: decide what is pending as answers come back; finish the command once
        nothing is waiting for the 2B."""
        for _ in range(8):
            if self.handoff is not None or self._waiting():
                break
            if self.policy.context is None or self.policy.committed or not self.policy.pending:
                break
            ds = self.policy.end_of_speech()
            self._handle(ds)
            if not ds or self.none_held is not None:
                break
        if self.none_held is not None:           # "nothing does it" held open: the next words may join it
            self.ending = False
            return
        if self.handoff is None and self._waiting():
            return
        self._missed_to_handoff()
        if self.handoff is not None:
            text = " ".join(self.handoff)
            self._handed_off(text)
        self.trace.log("end", utterance=" ".join(self.words))
        self.ending = False
        self._reset()

    def drop(self, why: str) -> None:
        self._live_cancel(why)
        self.out(f"  [stopped: {why}] nothing pending will be done")
        self.trace.log("stop", why=why, pending=self.policy.pending)
        self.trace.log("end", utterance=" ".join(self.words), stopped=True)
        self._reset()

    def _reset(self) -> None:
        did_nothing = bool(self.words) and not self.acted and self.handoff is None and self.memo is None
        self.prev_nothing_t = time.monotonic() if did_nothing else None
        if self.live is not None:                # never left behind (the end decision normally ends it)
            self._live_cancel("the command ended without a commit")
        self.policy.reset()
        self.screen, self.handoff, self.stop_held, self.words = None, None, False, []
        self.ending = False
        self.memo = self.dot = None
        self.lead = True
        self.heard, self.done_n = [], 0
        self.acted = []
        self.steps, self.missed = [], []
        self.hold_used, self.carried, self.holds = False, 0, 0
        self.none_held, self.rejoined = None, False
        self.hold_token += 1                     # a timer still running finds nothing to end

    # -- steps
    def _ensure_step(self) -> None:
        if self.screen is not None and not self.policy.committed and self.policy.context is not None:
            return
        self.screen = self.capturer.capture()
        SK.front(self.screen.front.get("name"))
        tm = dict(self.screen.timings_ms)
        if self.small is not None and hasattr(self.small, "warm"):
            tm["encode"] = round(self.small.warm(self.screen.context), 1)
        self.trace.log("capture", context=context_record(self.screen.context), front=self.screen.front,
                       timings_ms=tm)
        self.out(f"  [screen] {self.screen.front.get('name')}: {len(self.screen.context.candidates)} candidates "
                 f"(capture {tm.get('capture_total', 0):.0f} ms" +
                 (f", encode {tm['encode']:.0f} ms)" if "encode" in tm else ")"))
        self.policy.begin(self.screen.context)

    def _handle(self, ds: list[Decision]) -> None:
        ends = any(d.terminal for d in ds)       # live text: the step ends in this batch, the commit sets the text
        for d in ds:
            rejoin = d.terminal and self._may_rejoin(d)
            hold = not rejoin and d.terminal and self._may_hold_none(d)
            self.trace.log("decision", **decision_record(d), **({"held": True} if hold or rejoin else {}))
            self.out(self._line(d))
            if rejoin:
                self._rejoin(d)
                return                           # the rest of this batch belonged to the split: decided again
            if hold:
                self._hold_none(d)
                continue
            if d.typing == "start" and self.live is None:
                self._live_start(d)
            elif d.typing == "update" and self.live is not None and not ends:
                self._live_update()
            if d.terminal:
                self._finish(d)

    def _may_rejoin(self, d: Decision) -> bool:
        """A step cut at a connective that does nothing on its own ("draft" | "and email to sam": Earlybird's
        live "and" for "an", owner's Mac 12-18; the 2B said not-yet at 0.99 there): the cut was wrong."""
        return (d.answer == NONE and d.who != END_FLOOR_WHO and d.late == "connective" and bool(d.carry)
                and not self.rejoined and not self.steps and not self.acted and self.handoff is None
                and self.memo is None and self.screen is not None and not noise(d.pending))

    def _rejoin(self, d: Decision) -> None:
        """The step starts again with every word so far and no connective cut, on the same screen."""
        self.rejoined = True
        words, self.words = list(self.words), []
        self.out(f"  [rejoined] {d.pending!r} does nothing on its own: '{' '.join(map(str, words))}' is one step")
        self.trace.log("rejoined", pending=d.pending, words=[str(w) for w in words])
        self.policy.reset()
        self.policy.begin(self.screen.context)
        self.policy.connectives = ()
        for w in words:
            self._hear(w)

    def _may_hold_none(self, d: Decision) -> bool:
        # the end floor's "not a command" too: "duplicate" | "this note" or "turn my reading" | "notes into
        # flashcards" was floored at the pause (12-18 pause replay: 273 -> 284 of 356 blind-v1 commands right)
        return (d.answer == NONE and d.late == "end_of_speech" and not d.carry
                and self.asynchronous and self.events is not None and not self.held_listen
                and not self.steps and not self.acted
                and self.handoff is None and self.memo is None and self.none_held is None
                and self.holds < HOLDS and not noise(d.pending))

    def _hold_none(self, d: Decision) -> None:
        self.none_held = d
        self.holds += 1
        self.hold_token += 1
        self.carried = len(self.heard)
        tok, q = self.hold_token, self.events
        t = threading.Timer(NONE_HOLD_S, lambda: q.put(_NoneHoldOver(tok)))
        t.daemon = True
        t.start()
        self.out(f"  [waiting] nothing does {d.pending!r} yet: the next words go with it ({NONE_HOLD_S:.1f} s)")
        self.trace.log("hold", pending=d.pending, seconds=NONE_HOLD_S, why="none")

    def _none_hold_over(self, ev: _NoneHoldOver) -> None:
        d = self.none_held
        if d is None or ev.token != self.hold_token:
            return                               # words came (the command goes on), or it ended already
        self.none_held = None
        self.trace.log("decision", **decision_record(d))   # now it is the answer ("Nothing here does ...")
        self._finish(d)
        self.ending = True
        self._continue_end()

    def _resume_held(self) -> None:
        """Words after a held "nothing does it": the step starts again with every word of the command."""
        self.none_held = None
        self.hold_token += 1
        words, self.words = list(self.words), []
        self.policy.reset()
        self.screen = None
        self.trace.log("hold_resumed", words=[str(w) for w in words])
        for w in words:
            self._hear(w)

    def _line(self, d: Decision) -> str:
        ans = "wait" if d.answer == NOT_YET else d.answer
        if d.answer not in (NOT_YET,) and not d.terminal:
            ans += " (not acted: end of step not known yet)"
        tm = "  ".join(f"{k} {v:.0f} ms" for k, v in d.ms.items() if v)
        late = f" [{d.late}, for '{d.pending}']" if d.late else ""
        line = f"  {d.word_index:>2} {d.pending.split()[-1] if d.pending else '':<14} -> {ans}  ({d.who}){late}"
        if d.gate is not None:                   # the whenbig policy: say what happened at this word
            parts = ["gate open" if d.gate else "gate closed"]
            if d.asked:
                parts.append("2B asked (answer pending)")
            elif d.big_called and d.big is not None:
                b = d.big
                best = "wait" if (b.get("fixed") or {}).get(NOT_YET, 0) >= (b.get("best_cand_score") or 0) else b.get("best_cand")
                parts.append(f"2B: {best}")
            if d.acts:
                parts.append("ACTED ON ITS OWN" if d.own else f"acted at the end signal ({d.late})")
            elif d.terminal:
                parts.append(f"{d.answer} at the end signal ({d.late})")
            line += "  [" + ", ".join(parts) + "]"
        return line + (f"  {tm}" if tm else "")

    def _finish(self, d: Decision) -> None:
        carry = list(d.carry)
        self.done_n = max(0, len(self.heard) - len(carry)
                          - (len(d.pending.split()) if d.answer == HANDOFF else 0))
        if self.live is not None and d.typing != "commit":
            self._live_cancel(f"the step ended with {d.answer}")
        self.steps.append(d.answer)
        if d.answer == HANDOFF:
            self.handoff = d.pending.split() + carry
            self.out("  [hand-off] needs reasoning: the rest of the command goes to the agent")
            return
        if d.answer == NONE and d.who == END_FLOOR_WHO:
            self.out(f"  [ignored] '{d.pending}' is not a command")
        elif d.answer == NONE:
            self.out(f"  [none] nothing on this screen does '{d.pending}'")
            self.missed.append(d.pending)
        elif self.live is not None and self.live.mode != H.PREVIEW:
            self._live_commit(d)
        elif self.live is None and self._live_only(d):
            self._live_start(d, d.answer)        # live text on, typing never started: the live form in one go
            if self.live is not None and self.live.mode != H.PREVIEW:
                self._live_commit(d)
            else:
                self.live = None
                self._act(d)
        else:
            if self.live is not None:            # preview: the one-shot route, as without live text
                self._live_update(d)             # show the final text
                self._live_log("commit", d, H.Result(H.DONE, d.answer, "route", "one-shot route at commit"))
                self.live = None
            self._act(d)
        self.screen = None                       # the next word starts a new step on a fresh capture
        for w in carry:
            self._hear(w)

    # -- acting
    def _fire_record(self, d: Decision) -> None:
        """Per action: the deciding word, own fire or end signal, deciding word -> action start."""
        t = d.t_word
        if t is None and d.step == self.policy.step and 0 < d.word_index <= len(self.policy.words):
            t = arrival(self.policy.words[d.word_index - 1])
        now = time.monotonic()
        rec = {"candidate": d.answer, "who": d.who, "deciding_word": d.word_index, "own": d.late is None,
               "end_signal": d.late, "words_after": len(d.carry),
               "word_to_action_ms": None if t is None else round((now - t) * 1000, 1)}
        self.trace.log("fire", **rec)

    def split_rest(self) -> bool:
        """This command starts with a connective and the one before it ended moments ago having done nothing."""
        first = _plain(self.words[:1])
        return (bool(first) and first[0] in CONNECTIVES and self.prev_nothing_t is not None
                and time.monotonic() - self.prev_nothing_t <= FOLLOW_S)

    def _act(self, d: Decision, retried: bool = False) -> None:
        screen = self.screen
        cand = screen.candidate(d.answer)
        if getattr(cand, "kind", None) in GENERIC_KINDS and not self.acted and self.split_rest():
            self.out(f"  [ignored] {d.pending!r} is the rest of a sentence, not a command on its own")
            self.trace.log("result", status="ignored", kind=cand.kind, candidate=d.answer, ms=0.0,
                           reason="a connective after a command that did nothing")
            return
        if not retried:
            self._fire_record(d)
        plan = self.hands.plan(cand, screen, d.pending)
        self.trace.log("plan", candidate=d.answer, kind=plan.kind, what=plan.what, problem=plan.problem,
                       confirm_reason=plan.confirm_reason, slots=plan.slots, slots_source=plan.slots_source,
                       slots_ms=plan.slots_ms, label=list(plan.label) if plan.label else None)
        if plan.slots:
            self.out(f"  [slots] {plan.slots} ({plan.slots_source})")
        if not plan.problem and self.hands.allowed(plan) and self.hands.front_changed(screen):
            self.trace.log("stale", candidate=d.answer)
            self.out("  [screen changed] the front app is not the captured one: capturing again and deciding again")
            self.screen = None
            self._ensure_step_for_rescreen()
            d2 = self.policy.rescreen(self.screen.context)
            if d2 is not None:
                self.trace.log("decision", **decision_record(d2), rescreen=True)
                self.out(self._line(d2) + "  (on the new screen)")
            if d2 is None or not d2.acts or retried:
                self.out("  [screen changed] nothing done")
                return
            return self._act(d2, retried=True)
        reason = "irreversible (final tier)" if d.confirm else plan.confirm_reason
        if reason and not plan.problem and self.hands.allowed(plan):
            q = f"  confirm: {plan.what} -- {reason}?"
            self._note("ask", candidate=d.answer, what=plan.what, reason=reason, text=None, asked=not self.dry_run)
            if self.dry_run:
                self.out(q + "  (dry run: not asked)")
            else:
                yes = self._ask(q)
                self.trace.log("confirm", candidate=d.answer, reason=reason, answer=yes)
                if not yes:
                    self.out("  [declined] nothing done")
                    self.trace.log("result", status="declined", kind=plan.kind, candidate=d.answer, ms=0.0)
                    return
        r = self.hands.execute(plan, dry_run=self.dry_run)
        self.dot = "site" if plan.skill == "site" and r.ok and d.late is None else None
        self.trace.log("result", status=r.status, kind=r.kind, candidate=r.candidate_id, what=r.what, reason=r.reason,
                       fallback=r.fallback, post_check=r.post_check, ms=r.ms)
        extra = f": {r.reason}" if r.reason else ""
        extra += f" [fallback: {r.fallback}]" if r.fallback else ""
        extra += f" [{r.post_check}]" if r.post_check else ""
        self.out(f"  [{r.status}] {r.what}{extra}  ({r.ms:.0f} ms)")
        if r.ok:
            from ..goal.prompt import step_text
            self.acted.append(step_text(cand, plan.slots))
        if r.status == H.DONE and self.settle_s > 0:
            time.sleep(self.settle_s)            # let the app redraw before the next capture

    def _note(self, event: str, **data) -> None:
        """Tell the observer something the trace does not record (the confirmation question, before it is asked)."""
        if self.observer is not None:
            self.observer({"event": event, **data}, self)

    def _ask(self, q: str) -> bool:
        """The confirmation question. Async: answered by the next word heard ("y" / "yes"; the end of
        speech after it is swallowed); end of speech, a stop or the end of input first means no."""
        if not self.asynchronous or self.events is None:
            return bool(self.ask(q))
        self.out(q + "  [answer: yes / yeah / sure / okay / confirm / do it / go ahead; anything else is no]")
        held: list = []
        ev = self._next_input(held)
        yes = False
        if ev is not None and ev.kind == WORD:
            w = ev.text.lower().strip(".,!?")
            yes = w in YES_WORDS and w not in ("do", "go")
            nxt = self._next_input(held)        # swallow the Enter / end of speech after the answer
            if nxt is not None and nxt.kind == WORD and (w, nxt.text.lower().strip(".,!?")) in YES_PAIRS:
                yes = True                      # "do it", "go ahead" (never "do not"): the second word is part of it
                nxt = self._next_input(held)
            if nxt is not None and nxt.kind != END:
                self.deferred.insert(0, nxt)
        elif ev is not None:
            self.deferred.insert(0, ev)         # end of speech / stop: "no", and it still counts
        for a in held:                           # 2B answers that came back meanwhile: handled next
            self.events.put(a)
        return yes

    def _next_input(self, held: list):
        """Async: the next word / end / stop event (words held back first), or None at the end of
        input. 2B answers that arrive meanwhile go to `held`."""
        while True:
            if self.deferred:
                return self.deferred.pop(0)
            if self.eof:
                return None
            ev = self.events.get()
            if ev is _EOF:
                self.eof = True
            elif isinstance(ev, BigAnswer):
                held.append(ev)
            elif getattr(ev, "kind", None) != REVISE:    # a final reading is no answer to a question
                return ev

    # -- live text
    def _live_value(self, words: list, kept) -> str:
        """The slot value for these words of the step (fastcu.livetext.committed_text), cached per run."""
        from . import slots as SL
        key = (tuple(words), tuple(kept))
        if key not in self._values:
            cand = self.screen.candidate(self.live.candidate_id)

            def fill(ws):
                values, _ = SL.fill_route(cand, " ".join(ws), self.hands.slots)
                return next(iter(values.values()), "") if len(values) == 1 else ""
            self._values[key] = T.committed_text(fill, list(words), kept)
        return self._values[key]

    def _live_text(self, final: Decision | None = None) -> str:
        """The text to show now (`final` None: the running text, livetext.typed_text) or to commit (the final
        decision's words, without carried ones)."""
        if final is not None:
            return self._live_value(final.pending.split(), final.kept)
        words, kept = list(self.policy.words), self.policy.text_connectives()
        mode = getattr(self.policy.settings, "text_mode", lambda: T.DEFAULT_TYPING_MODE)()
        if mode == "pointer":
            start_of = self._start_of(words)
            if start_of is not None:
                return T.pointer_text(words, start_of, getattr(self.policy, "typing_at", 0))
            mode = T.DEFAULT_TYPING_MODE                 # no learned filler (word rule): no start scores
        prev = self._live_value(words[:-1], kept) if len(words) > 1 else ""
        return T.typed_text(self._live_value(words, kept), prev, mode)

    def _start_of(self, words: list):
        """Typing mode "pointer": k -> the learned filler's best start word on the step's first k words (cached),
        or None without a learned filler."""
        from . import slots as SL
        filler = self.hands.slots
        if isinstance(filler, str):
            filler = SL.load_learned(filler)
        cand = self.screen.candidate(self.live.candidate_id)
        if filler is None or not hasattr(filler, "word_scores") or cand is None or len(cand.slots) != 1:
            return None

        def start_of(k: int) -> int:
            key = ("start", tuple(words[:k]), cand.id)
            if key not in self._values:
                st, _ = filler.word_scores(cand, " ".join(words[:k]), cand.slots[0])
                at = max(range(len(st)), key=lambda i: st[i]) if st else 0
                self._values[key] = SL.keep_article(words[:k], at) if SL.dictation(cand) else at
            return self._values[key]
        return start_of

    def _live_log(self, phase: str, d: Decision | None, r: H.Result, **extra) -> None:
        lt = self.live
        words = self.policy.words
        t = arrival(words[-1]) if words else None
        self.trace.log("typing", phase=phase, candidate=lt.candidate_id if lt else None, mode=lt.mode if lt else None,
                       step=d.step if d else self.policy.step, word_index=d.word_index if d else len(words),
                       text=lt.typed if lt else "", chars=len(lt.typed) if lt else 0, status=r.status,
                       reason=r.reason or (lt.reason if lt else ""), ms=r.ms,
                       word_to_typing_ms=None if t is None else round((time.monotonic() - t) * 1000, 1), **extra)

    def _live_only(self, d: Decision) -> bool:
        """A free-text route that only has a live form (no one-shot executor), with live text on."""
        if not getattr(getattr(self.policy, "settings", None), "live_text", False):
            return False
        base = d.answer if d.answer in H.LIVE_FORMS else d.answer.rsplit("-", 1)[0]
        form = H.LIVE_FORMS.get(base)
        return form is not None and form.mode == H.TYPE and base not in H.ROUTES

    def _live_start(self, d: Decision, cid: str | None = None) -> None:
        cid = cid or d.typing_for
        cand = self.screen.candidate(cid) if self.screen is not None else None
        if cand is None:
            return
        lt = self.live = self.hands.live(cand, self.screen, dry_run=self.dry_run)
        self._values = {}
        r = self.hands.live_begin(lt, dry_run=self.dry_run)
        if r.status == H.FAILED:
            lt.mode, lt.reason = H.PREVIEW, r.reason
        how = lt.what if lt.mode != H.PREVIEW else \
            f"preview only: {lt.reason or 'no field to type into; the action runs at the end'} ({lt.what})"
        self.out(f"  [typing] start: {how}" + (" (dry run)" if self.dry_run and lt.mode != H.PREVIEW else ""))
        self._live_log("start", d, r)
        self._live_update()

    def _front_moved(self) -> bool:
        """Typing mode: the front app is not the captured one. Typing stops: nothing more is typed (also
        not backspaces: they would land in the other app); the step will commit nothing."""
        lt = self.live
        # only keystrokes go to the front app: a reissued route (a Spotify search) brings its own app forward
        if lt is None or lt.mode != H.TYPE or not self.hands.front_changed(self.screen):
            return False
        lt.mode, lt.reason = H.STOPPED, "the front app changed"
        self.out(f"  [typing stopped] the front app changed: {len(lt.typed)} characters typed into "
                 f"{self.screen.front.get('name')} are left there; this step will not be committed")
        self._live_log("stop", None, H.Result(H.FAILED, lt.candidate_id, "route", "stop", reason=lt.reason))
        return True

    def _live_update(self, final: Decision | None = None) -> None:
        lt = self.live
        if lt is None or lt.mode == H.STOPPED:
            return
        text = H.clean_text(self._live_text(final))
        if text == lt.typed or self._front_moved():
            return
        r = self.hands.live_update(lt, text, dry_run=self.dry_run)
        self.out(f"  {r.what}" + (f"  [{r.status}: {r.reason}]" if r.status == H.FAILED else ""))
        self._live_log("update", None, r)
        if r.status == H.FAILED:
            lt.mode, lt.reason = H.STOPPED, r.reason
            self.out(f"  [typing stopped] {r.reason}; this step will not be committed")

    def _live_commit(self, d: Decision) -> None:
        lt = self.live
        self._live_update(d)                             # the final text: the step's words, without carried ones
        self._fire_record(d)
        if lt.mode == H.STOPPED or self._front_moved():
            self.out(f"  [not committed] typing was stopped ({lt.reason})")
            self._live_log("commit", d, H.Result(H.FAILED, lt.candidate_id, "route", "commit", reason=lt.reason))
            self.live = None
            return
        reason = "irreversible (final tier)" if d.confirm else lt.confirm_reason
        if reason:
            q = f"  confirm: {lt.what} {lt.typed!r} -- {reason}?"
            self._note("ask", candidate=d.answer, what=lt.what, reason=reason, text=lt.typed, asked=not self.dry_run)
            if self.dry_run:
                self.out(q + "  (dry run: not asked)")
            else:
                yes = self._ask(q)
                self.trace.log("confirm", candidate=d.answer, reason=reason, answer=yes)
                if not yes:
                    self.out("  [declined] the typed text is removed")
                    self.trace.log("result", status="declined", kind="route", candidate=d.answer, ms=0.0)
                    self._live_cancel("declined")
                    return
        r = self.hands.live_commit(lt, dry_run=self.dry_run)
        self.out(f"  {r.what} {lt.typed!r}" + (f"  [{r.status}: {r.reason}]" if r.status == H.FAILED else "")
                 + (f"  [{r.post_check}]" if r.post_check else ""))
        self._live_log("commit", d, r)
        self.trace.log("result", status=r.status, kind="route", candidate=d.answer, what=f"live text: {lt.what}",
                       reason=r.reason, fallback=None, post_check=r.post_check, ms=r.ms)
        self.live = None

    def _live_cancel(self, why: str) -> None:
        lt = self.live
        if lt is None:
            return
        if lt.typing and self._front_moved():
            self.live = None
            return
        r = self.hands.live_cancel(lt, dry_run=self.dry_run) if lt.typing else \
            H.Result(H.DONE, lt.candidate_id, "route", "[cancel]")
        if lt.mode != H.STOPPED:
            self.out(f"  {r.what} ({why})" + (f"  [{r.status}: {r.reason}]" if r.status == H.FAILED else ""))
        self._live_log("cancel", None, r, why=why)
        self.live = None

    def _ensure_step_for_rescreen(self) -> None:
        self.screen = self.capturer.capture()
        self.trace.log("capture", context=context_record(self.screen.context), front=self.screen.front,
                       timings_ms=self.screen.timings_ms, rescreen=True)
