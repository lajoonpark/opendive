"""The practice-run teacher for goal mode: a strong online model choosing from the SAME options as Kinglet.

Used only to make training data (practice runs on a rented, empty Mac: scripts/goal_collect.py), never in the
product. It reads the goal, the steps done, the screen line and the WHOLE candidate list (ids and the text the
picker reads), plus a screenshot of the screen when one is given (a privileged view the student does not get:
it helps the teacher tell what state the screen is in), and answers with one tool call:

    choose(option, text?, reason)      option = a candidate id, or "@wait" / "@stuck" / "@done"

`text` is the slot value for a route that takes free text. The teacher is told to copy it from the goal's
words when the goal says it (so the student's extractive slot filler can learn it) and to answer "@stuck"
when the goal needs composed text (that stays with the online hand-off).

Bedrock Converse, OpenAI GPT-6.x profiles (the ones callable on the account: us.openai.gpt-6.1-sol and
us.openai.gpt-6-luna; docs/handoff.md), reasoning effort low.
"""
from __future__ import annotations

import json
import time

from . import prompt as P
from .loop import Choice

DEFAULT_MODEL = "us.openai.gpt-6.1-sol"
EFFORT = "low"

SYSTEM = """You operate a Mac for a person, one step at a time, to reach the goal they said.
Each turn you see: the goal, the steps already done, the front app and window, and the list of things
that can be done right now (each with an id). Pick exactly ONE option with the `choose` tool.

Rules:
- Pick the single next step that gets closest to the goal. Prefer the most direct way: a menu item or an
  on-screen control of the app in front over opening other apps; an app's own search over a web search.
- To type into a field, first make sure the field has focus (click it: the "On screen" text field), then use
  the "Type text" action with `text`; press Return when the field needs it.
- For an action with free text (shown with <slot> after it), give `text`. Copy it from the goal's own words
  when the goal says it (e.g. goal "make a note called groceries" -> text "groceries"). If the goal needs text
  that you would have to compose (write a letter, summarise, reply in your own words), answer "@stuck".
- The goal was spoken, so it has no capitals: an ordinary-looking word can be a name ("play the acquired
  podcast" = the podcast named Acquired; "the daily" = the show The Daily). When a word could be a name of a
  show, app, file, note or person, treat it as that name and search for it.
- To add a new note, sticky, shape or document, use an empty one already in front, else make a new one
  (File > New ...); never type into one that already holds other text.
- To set a date or time field, focus it and type the whole value in one go ("2:00 pm", "9:00 am",
  "dec 23, 2026"), not one segment at a time. New shapes land on top of each other: move a new shape aside (the "Move
  the selected shape" keys) before adding the next one.
- A long menu (fonts) lists items past the screen edge too: pick the item by its name.
- Answer "@done" as soon as the goal is complete on the screen (check the screen; do not do extra steps).
  Only answer "@done" when the screen shows it (the player shows the requested show, the file is in the
  folder); having pressed a button is not enough.
- Answer "@wait" if the screen is still loading or changing.
- Answer "@stuck" if nothing listed can move toward the goal, or the goal needs an account, a sign-in, a
  purchase, or information that is not on this Mac.
- Do not press the same toggle twice: a Play button in a list keeps its label while the episode or song
  plays, so after one press look for a Pause button (or "Controls > Pause" in the menus): if it is there, it
  is playing; pressing Play again would pause it.
- Never send, delete, buy or sign in unless the goal asks for exactly that.
- `reason`: one short sentence."""

TOOL = {"toolSpec": {"name": "choose", "description": "Choose the next step.", "inputSchema": {"json": {
    "type": "object", "properties": {
        "option": {"type": "string", "description": "a candidate id from the list, or @wait / @stuck / @done"},
        "text": {"type": "string", "description": "free text for an action that takes it (else empty)"},
        "reason": {"type": "string"}},
    "required": ["option", "reason"], "additionalProperties": False}}}}


def converse_patient(runtime, waits=(10, 30, 60), **kw):
    """Bedrock converse that rides out short InternalServerException runs (seen 12-16 ~19:00Z for
    a few minutes, also on a plain red PNG): waits and retries, then retries once without images."""
    for w in (*waits, None):
        try:
            return runtime.converse(**kw)
        except Exception as e:
            if "InternalServerException" not in str(e) and "ServiceUnavailable" not in str(e):
                raise
            if w is None:
                break
            time.sleep(w)
    msgs = [{**m, "content": [c for c in m["content"] if "image" not in c]} for m in kw["messages"]]
    try:
        return runtime.converse(**{**kw, "messages": msgs})
    except Exception:
        import os, pickle
        if os.environ.get("FASTCU_DUMP_FAILED"):
            with open(os.environ["FASTCU_DUMP_FAILED"], "wb") as f:
                pickle.dump(kw, f)
        raise


def listing(ctx) -> str:
    lines = [f"{c.id}\t{c.render()}" + (f"\t[{c.tier}]" if c.tier == "final" else "") for c in ctx.candidates]
    lines += [f"{f}\t{P.FIXED_TEXT[f]}" for f in P.FIXED]
    return "\n".join(lines)


def user_text(goal: str, history: list[str], ctx) -> str:
    return (f'Goal: "{goal}"\nDone so far: {P.history_text(history)}\n{ctx.line()}\n\nOptions (id, tab, text):\n'
            + listing(ctx))


class TeacherChooser:
    def __init__(self, runtime, model: str = DEFAULT_MODEL, *, screenshot=None, effort: str = EFFORT,
                 max_tokens: int = 1200, usage=None):
        """runtime: a boto3 bedrock-runtime client (or a fake with .converse). screenshot() -> PNG bytes or None."""
        self.runtime, self.model, self.screenshot, self.effort = runtime, model, screenshot, effort
        self.max_tokens = max_tokens
        self.usage = usage if usage is not None else {"calls": 0, "input_tokens": 0, "output_tokens": 0}
        self.last_shown: list[str] = []
        self.shortlist = None     # (goal, history, ctx) -> ids: show only Kinglet's own shortlist (shorter prompt)

    @classmethod
    def connect(cls, region: str = "us-east-1", model: str = DEFAULT_MODEL, **kw) -> "TeacherChooser":
        import boto3
        from botocore.config import Config
        rt = boto3.client("bedrock-runtime", region_name=region,
                          config=Config(read_timeout=90, retries={"max_attempts": 3, "mode": "standard"}))
        return cls(rt, model, **kw)

    def choose(self, goal: str, history: list[str], screen) -> Choice:
        t = time.perf_counter()
        ctx = screen.context
        if self.shortlist is not None:
            from dataclasses import replace as _replace
            keep = set(self.shortlist(goal, history, ctx))
            ctx = _replace(ctx, candidates=[c for c in ctx.candidates if c.id in keep])
        self.last_shown = [c.id for c in ctx.candidates]
        content = [{"text": user_text(goal, history, ctx)}]
        png = self.screenshot() if self.screenshot else None
        if png:
            content.append({"image": {"format": "png", "source": {"bytes": png}}})
        r = converse_patient(
            self.runtime, modelId=self.model, system=[{"text": SYSTEM}], messages=[{"role": "user", "content": content}],
            toolConfig={"tools": [TOOL], "toolChoice": {"any": {}}},
            inferenceConfig={"maxTokens": self.max_tokens},
            additionalModelRequestFields={"reasoning": {"effort": self.effort}})
        u = r.get("usage") or {}
        self.usage["calls"] += 1
        self.usage["input_tokens"] += int(u.get("inputTokens") or 0) + int(u.get("cacheWriteInputTokens") or 0) + int(u.get("cacheReadInputTokens") or 0)
        self.usage["output_tokens"] += int(u.get("outputTokens") or 0)
        ans = parse(r, {c.id for c in ctx.candidates})
        ans.ms = round((time.perf_counter() - t) * 1000, 1)
        ans.who = f"teacher:{self.model}"
        if ans.values is not None:
            cand = next((c for c in ctx.candidates if c.id == ans.answer), None)
            ans.values = {cand.slots[0]: ans.values["text"]} if cand is not None and cand.slots else None
        return ans


def parse(r: dict, ids: set[str]) -> Choice:
    """The teacher's tool call -> Choice. An id that is not on the list becomes @stuck (with the reason)."""
    msg = (r.get("output") or {}).get("message") or {}
    for b in msg.get("content") or []:
        tu = b.get("toolUse")
        if tu and tu.get("name") == "choose":
            inp = tu.get("input") or {}
            if isinstance(inp, str):
                inp = json.loads(inp)
            opt = str(inp.get("option", "")).strip()
            why = str(inp.get("reason", ""))[:300]
            text = str(inp.get("text") or "").strip()
            if opt in P.FIXED:
                return Choice(opt, None, None, why=why)
            if opt not in ids:
                return Choice(P.STUCK, None, None, why=f"teacher chose {opt!r}, not on the list: {why}")
            return Choice(opt, {"text": text} if text else None, None, why=why)
    return Choice(P.STUCK, None, None, why="teacher gave no choice")


JUDGE_SYSTEM = """You check whether a computer task was completed. You get the goal the person said, what a
checker should see when it is done, the steps that were taken, the final screen's list of on-screen items,
and a screenshot of the final screen. Answer with the `verdict` tool: ok = true only if the goal is clearly
complete (nothing missing, nothing extra that the person did not ask for). The goal was SPOKEN: it has no
punctuation or capitals, so text typed from it without them is right (do not ask for a colon or a capital the
person could not have said). A system notification banner or an unrelated dialog left on screen does not make
a task incomplete; judge the app the task is about. The steps taken, where they report a result, count as
evidence together with the screen."""

VERDICT = {"toolSpec": {"name": "verdict", "description": "The verdict.", "inputSchema": {"json": {
    "type": "object", "properties": {"ok": {"type": "boolean"}, "why": {"type": "string"}},
    "required": ["ok", "why"], "additionalProperties": False}}}}


def judge(runtime, goal: str, check: str, history: list[str], ctx, png: bytes | None, model: str = DEFAULT_MODEL,
          usage: dict | None = None) -> dict:
    items = "\n".join(c.render() for c in ctx.candidates if c.kind == "element")
    text = (f'Goal: "{goal}"\nWhat should be visible when done: {check}\nSteps taken: {P.history_text(history)}\n'
            f"{ctx.line()}\nOn-screen items:\n{items or '(none)'}")
    content = [{"text": text}] + ([{"image": {"format": "png", "source": {"bytes": png}}}] if png else [])
    r = converse_patient(runtime, modelId=model, system=[{"text": JUDGE_SYSTEM}], messages=[{"role": "user", "content": content}],
                         toolConfig={"tools": [VERDICT], "toolChoice": {"tool": {"name": "verdict"}}},
                         inferenceConfig={"maxTokens": 800}, additionalModelRequestFields={"reasoning": {"effort": "low"}})
    if usage is not None:
        u = r.get("usage") or {}
        usage["calls"] = usage.get("calls", 0) + 1
        usage["input_tokens"] = usage.get("input_tokens", 0) + int(u.get("inputTokens") or 0) + int(u.get("cacheWriteInputTokens") or 0) + int(u.get("cacheReadInputTokens") or 0)
        usage["output_tokens"] = usage.get("output_tokens", 0) + int(u.get("outputTokens") or 0)
    for b in ((r.get("output") or {}).get("message") or {}).get("content") or []:
        tu = b.get("toolUse")
        if tu and tu.get("name") == "verdict":
            inp = tu.get("input") or {}
            if isinstance(inp, str):
                inp = json.loads(inp)
            return {"ok": bool(inp.get("ok")), "why": str(inp.get("why", ""))[:400]}
    return {"ok": False, "why": "no verdict"}
