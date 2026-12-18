"""Goal mode: what the local picker reads when the person names a goal instead of one step.

One-step commands ("open spotify", "sort by name") are unchanged: the when model and the 2B pick one
candidate from the words heard. A goal ("turn on dark mode", "make a note called groceries with milk and
eggs") needs clicks the person did not say, on screens that only appear after the first click. Goal mode
runs a short loop (fastcu.goal.loop): read the screen, pick the next candidate toward the goal, act, read
the new screen, until the picker says the goal is done (or stuck).

The same 2B reads it, through the same System One choice question as the one-step picker (so training uses
the same Example / loss code, fastcu.posttrain.model), with three things changed:

  * the state is the goal, what has been done so far, and the front app / window line (`state_text`);
  * the question asks for the next thing to do toward the goal (`QUESTION`);
  * the three fixed answers are goal answers (`FIXED`): wait for the screen, stuck, done.

The teacher (fastcu.goal.teacher) and the recorder (fastcu.goal.record) use the same rendering, so what a
practice run records is exactly what the student is trained and evaluated on.

Extra candidates offered on every goal screen (`KEYS`): a few keys and scrolling, which a multi-step task
needs (Return after typing an address, Escape to close a sheet) and which one-step screens do not list.
"""
from __future__ import annotations

from dataclasses import replace

from ..schema import Candidate, Context

WAIT, STUCK, DONE = "@wait", "@stuck", "@done"
FIXED = (WAIT, STUCK, DONE)
FIXED_TEXT = {
    WAIT: "Wait: the screen is still changing or loading",
    STUCK: "Stuck: nothing listed gets closer to the goal",
    DONE: "Done: the goal is complete on the screen",
}
QUESTION = "Which one of the listed options is the next thing to do to reach the person's goal?"

# kind "key": Hands._plan_key presses the combo / scrolls the front window
KEYS = [
    ("key:return", "Return", "return", "change"),
    ("key:escape", "Escape", "esc", "look"),
    ("key:tab", "Tab", "tab", "look"),
    ("key:down", "Down arrow", "down", "look"),
    ("key:up", "Up arrow", "up", "look"),
    ("key:left", "Left arrow", "left", "look"),
    ("key:right", "Right arrow", "right", "look"),
    ("key:nudge_right", "Move the selected shape or object about 100 points right (Shift-Right 10 times)",
     "repeat:10:shift-right", "change"),
    ("key:nudge_left", "Move the selected shape or object about 100 points left", "repeat:10:shift-left", "change"),
    ("key:nudge_down", "Move the selected shape or object about 100 points down", "repeat:10:shift-down", "change"),
    ("key:nudge_up", "Move the selected shape or object about 100 points up", "repeat:10:shift-up", "change"),
    ("key:select_all", "Select all", "cmd-a", "look"),
    ("key:scroll_down", "Scroll down", "scroll:down", "look"),
    ("key:scroll_up", "Scroll up", "scroll:up", "look"),
    ("key:page_down", "Page down", "page_down", "look"),
    ("key:page_up", "Page up", "page_up", "look"),
    ("key:page_down_5", "Page down 5 times (a long page)", "repeat:5:page_down", "look"),
    ("key:to_top", "Command-Up (top of a document; in Finder the enclosing folder)", "cmd-up", "look"),
    ("key:to_bottom", "Command-Down (end of a document; in Finder it OPENS the selected item)", "cmd-down", "look"),
    ("key:space", "Space", "space", "change"),
    ("key:open_last", "Double-click the item just clicked or selected (opens a file, an event, an episode)", "open_last", "change"),
    ("key:window_wider", "Make the front window wider", "win:wider", "change"),
    ("key:window_narrower", "Make the front window narrower", "win:narrower", "change"),
    ("key:window_taller", "Make the front window taller", "win:taller", "change"),
    ("key:window_shorter", "Make the front window shorter", "win:shorter", "change"),
    ("key:window_left", "Move the front window left", "win:left", "change"),
    ("key:window_right", "Move the front window right", "win:right", "change"),
    ("key:window_up", "Move the front window up", "win:up", "change"),
    ("key:window_down", "Move the front window down", "win:down", "change"),
]
# Moving, resizing, minimising and full screen go through the app's own Window menu (macOS 15+: Window > Move &
# Resize > Left / Right / Top / Bottom, Fill, Center, Return to Previous Size; Minimize; Zoom; Enter Full Screen),
# which the screen read already lists as menu candidates. Free steps (wider, narrower, move left, ...) are the
# win:* keys: a quarter of the screen per step, kept on the screen (Hands._window_step).
KEY_COMBO = {cid: combo for cid, _t, combo, _tier in KEYS}

MAX_HISTORY = 8          # steps shown in the state (the oldest are summarised as "and N earlier")


def runnable(c: Candidate) -> bool:
    """False for system actions and routes the hands can't run (the goal loop never offers them)."""
    from fastcu.live import hands as H
    if c.app == "OpenDive" or (c.kind == "app" and c.text == "OpenDive"):
        return False            # its own app and menus: a picker read "OpenDive test note" as the app (12-18)
    if c.kind == "system" and c.id.startswith("sys:"):
        slug = c.id.split(":", 1)[1].rsplit("-", 1)[0]
        return slug in H.SYSTEM and slug not in H.UNSUPPORTED_SYSTEM
    if c.kind == "route" and c.id.startswith("route:"):
        base = c.id if c.id in H.ROUTES or c.id in H.UNSUPPORTED_ROUTES else c.id.rsplit("-", 1)[0]
        return base in H.ROUTES and base not in H.UNSUPPORTED_ROUTES
    return True


def with_keys(ctx: Context) -> Context:
    """The goal overlay: the screen's runnable candidates, then the KEYS (ids not already there)."""
    own = [c for c in ctx.candidates if runnable(c)]
    have = {c.id for c in own}
    extra = [Candidate(id=cid, kind="key", text=text, tier=tier) for cid, text, _c, tier in KEYS if cid not in have]
    return replace(ctx, candidates=own + extra)


def step_text(cand: Candidate | None, values: dict | None = None, fallback: str = "") -> str:
    """One line for the history: the candidate as the picker read it, plus the slot values used."""
    if cand is None:
        return fallback
    s = cand.render()
    if values:
        s += " = " + "; ".join(f"{k}: {v!r}" for k, v in values.items() if v)
    return s


def history_text(history: list[str]) -> str:
    if not history:
        return "nothing yet"
    shown = history[-MAX_HISTORY:]
    first = len(history) - len(shown)
    lines = [f"{first + i + 1}. {h}" for i, h in enumerate(shown)]
    if first:
        lines.insert(0, f"({first} earlier steps)")
    return " | ".join(lines)


def state_text(goal: str, history: list[str], ctx: Context) -> str:
    """What the picker reads: the goal, the steps done, and the screen's front app / window / focus."""
    return f'Goal: "{goal.strip()}" | Done so far: {history_text(history)} | {ctx.line()}'


VALUE_READ = "The exact words from the person's request to type into the focused field now"
THOUGHT_ASK = "In one short sentence: what is done so far, and what is the next step toward the goal?"
THOUGHT_MAX_WORDS = 30


def thought_prompt(state: str, option_texts: list[str], max_options: int = 40) -> str:
    """What the 2B reads, left to right, before it writes a thought (rounds with goal.thought): the state and the
    options it will pick from, then the ask. The pick then reads with_thought(state, thought)."""
    opts = "\n".join(f"- {t}" for t in option_texts[:max_options])
    return f"{state}\nOptions:\n{opts}\n{THOUGHT_ASK}\nThought:"


def clean_thought(text: str) -> str:
    words = " ".join(str(text or "").split()).split(" ")
    return " ".join(words[:THOUGHT_MAX_WORDS]).strip().strip('"')


def with_thought(state: str, thought: str) -> str:
    t = clean_thought(thought)
    return f'{state} | Thought: "{t}"' if t else state


def option_lists(ctx: Context) -> tuple[list[tuple[str, str]], list[str], list[str]]:
    """(option id, text) for every option, the distinct candidate texts in list order, the fixed texts:
    the goal counterpart of fastcu.models._d1.D1Picker.option_lists."""
    opts = [(c.id, c.render()) for c in ctx.candidates] + [(f, FIXED_TEXT[f]) for f in FIXED]
    cand = list(dict.fromkeys(t for _, t in opts[:-len(FIXED)]))
    return opts, cand, [FIXED_TEXT[f] for f in FIXED]


def question(texts: list[str]) -> dict:
    return {"type": "choice", "instructions": QUESTION, "criteria": {t: "" for t in texts}}


def request(goal: str, history: list[str], ctx: Context) -> tuple[str, dict, list[tuple[str, str]]]:
    """(state, question, options) of one goal decision on this (already shortlisted) screen."""
    opts, cand, fixed = option_lists(ctx)
    return state_text(goal, history, ctx), question(cand + fixed), opts


def scores_from(probabilities: dict, opts: list[tuple[str, str]]) -> dict[str, float]:
    """System One probabilities by option text -> probability per option id (shared texts share it)."""
    return {oid: float(probabilities.get(text, 0.0)) for oid, text in opts}
