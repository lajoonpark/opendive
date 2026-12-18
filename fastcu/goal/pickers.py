"""Step pickers for goal mode besides Kinglet's own 2B (asked 12-16: ship goal mode with Jev or the hand-off
model choosing each step, before Kinglet is post-trained). Settings key goal.picker: auto (follows
actions.model) | kinglet | jev | handoff.

- "kinglet": KingletChooser over the 2B on this Mac (fastcu.goal.loop).
- "jev": the same chooser (bi-encoder shortlist, same goal question, same slot filler), with the question
  answered by TypeSafe's Jev (fastcu.live.jev transport and key). Jev takes the System One request shape the
  2B takes, so only the transport changes. What leaves the Mac per step: the goal, the steps done, the front
  app / window / focus line and the shortlisted action labels. No screenshots.
- "handoff": the hand-off model (handoff.provider / handoff.model, fastcu.agent.client) answers one JSON
  object per step over every runnable option (no shortlist): the same rules as the practice-run teacher.
  Text only unless a screenshot function is given.
"""
from __future__ import annotations

import json
import re
import time

from . import prompt as P
from .loop import Choice, KingletChooser

PICKERS = ("kinglet", "jev", "handoff")
JEV_TIMEOUT_S = 8.0          # a goal step is not mid-sentence: a slower answer is fine, a hang is not


def picker_of(values: dict, handoff_ready: bool = False, jev_key: bool = True) -> str:
    """goal.picker. auto: the hand-off model when the online hand-off is on and ready, else Jev when it picks
    one-step actions (actions.model jev) and has a key, else Kinglet. So with Reasoning off and Kinglet, no step
    leaves the Mac."""
    p = values.get("goal.picker") or "auto"
    if p == "auto":
        if values.get("handoff.mode") == "online" and handoff_ready:
            return "handoff"
        if values.get("actions.model") == "jev" and jev_key:
            return "jev"
        return "kinglet"
    return p


# ------------------------------------------------------------------ Jev

class JevSystemOne:
    """`system_one_batch` over Jev's API, so KingletChooser can use it in place of the 2B."""

    def __init__(self, key_fn=None, model: str | None = None, post=None, timeout: float = JEV_TIMEOUT_S):
        from ..live import jev as J
        if key_fn is None:
            from .. import keychain as K
            key_fn = lambda: K.key(K.TYPESAFE_KEY)[0]          # Keychain, else env TYPESAFE_API_KEY
        self.key_fn, self.model, self.timeout = key_fn, model or J.DEFAULT_MODEL, timeout
        self.post, self.url = post or J._post, J.API
        self.calls = 0

    def system_one_batch(self, items):
        from ..live.jev import JevError
        key = self.key_fn()
        if not key:
            raise JevError("no TypeSafe key")
        outs = []
        for state, questions in items:
            self.calls += 1
            outs.append(self.post(self.url, {"state": state, "model": self.model, "questions": questions},
                                  key, self.timeout))
        return outs


# ------------------------------------------------------------------ the hand-off model

HANDOFF_SYSTEM = None    # built on first use from the teacher's rules


def _system() -> str:
    global HANDOFF_SYSTEM
    if HANDOFF_SYSTEM is None:
        from .teacher import SYSTEM
        compose_old = ("If the goal needs text\n  that you would have to compose (write a letter, summarise, reply "
                       "in your own words), answer \"@stuck\".")
        compose_new = ("If the goal asks for text\n  you have to write (a haiku, a short reply, the weather you read "
                       "on screen), write it yourself: short, plain, in the user's voice; never invent facts.")
        assert compose_old in SYSTEM, "teacher rule text changed"
        HANDOFF_SYSTEM = (SYSTEM.replace("Pick exactly ONE option with the `choose` tool.",
                                         "Pick exactly ONE option.").replace(compose_old, compose_new)
                          + NOTED_RULE
                          + '\n\nAnswer with one JSON object and nothing else: {"option": "<id or @wait / @stuck / '
                            '@done>", "text": "<free text for an action that takes it, else empty>", '
                            '"noted": "<what you read on this screen that later steps need, else empty>", '
                            '"reason": "<one short sentence>"}. Plain text only: no tool call, no XML, no '
                            'code fence.')
    return HANDOFF_SYSTEM


# Only the action lines go from step to step, so what the model reads on one screen (search results, an address,
# the weather) was gone by the time it was in Notes: "find a good italian restaurant and put it in a note" (owner's
# Mac 12-18) searched the web, opened Notes, went back to the browser and waited until the loop gave up.
NOTED_RULE = """
- Information you need later: only your action lines go from step to step, so the next screens will not show this
  one again. When this screen shows something the goal needs (results, names, an address, a number, the weather)
  and it is not under "Noted so far" yet, put it in `noted` (short: names, ratings, addresses), at the latest in the
  answer that leaves the screen, e.g. {"option": "app:Notes", "text": "", "noted": "Lisbon: 52°, mostly clear",
  "reason": "..."}. Notes are shown back to you under "Noted so far": write from them; do not go back to look again.
- "The page in front", "this", "that" in the goal mean what was on screen when the goal began (the first
  screen you see), even after you open another app: use your notes of it, never answer @stuck because a
  different app is in front now. Notes from an EARLIER request (lines starting "earlier request") are only for
  follow-ups that point back ("text that to Sam"); a goal about the page in front is read from that page, not
  from older notes.
- Writing it down: one note per goal. If you already typed into a note in this run, keep adding to that note;
  do not make another one. "Add to my note" means the note you made or opened last.
- Each done step may end with "-> what the Mac saw after it" ("text is in the field", "focused=False", "typed
  keys, could not read it back"). If a field did not take the focus or the text, try another way (click a
  different part of it, press Return, use the app's menu or a web search); do not repeat the same step.
- Search results in a browser: read them from the screenshot; you do not have to open each one. A search page's
  summary or top results are usually enough: as soon as your notes hold what the goal asks for, go on to the next
  part of the goal (open the app, write it down) instead of reading further."""

LONG_RUN = 8          # steps after which the picker is reminded to finish from its notes (a recipe page read
                      # for 20 steps, practice Mac 12-18)

RETRY_NOTE = ('Your last answer could not be read. Reply with only the JSON object, for example '
              '{"option": "@wait", "text": "", "reason": "the page is loading"}, and no tool call or XML.')


# ---- reading the answer. Seen on the owner's Mac (12-18, Sonnet 5.5 via the API): '<invoke name="out">{"option":
# "@wait", ...' and '<invoke name="bash">\n<parameter name="option">@wait</parameter>...' (cut off), each ended a run
# stuck. The OpenAI adapters (agent.openai_responses / openai_bedrock) always offer the agent's own functions (click,
# type, key, scroll, wait, ask_user, done), so a GPT model may call one of those instead of writing the JSON: those
# come back as tool_use blocks, which _text_of writes out as JSON so they can be read here too.

_OPTION_KEYS = ("option", "choice", "answer", "option_id", "selected", "selection", "pick", "selected_option")
_TEXT_KEYS = ("text", "value", "slot", "input_text")
_REASON_KEYS = ("reason", "why", "reasoning", "explanation", "rationale")
_NOTED_KEYS = ("noted", "notes", "note")
_TOOL_NAME_KEYS = ("tool_use", "name", "tool", "function", "tool_name")
_TOOL_ARG_KEYS = ("input", "arguments", "parameters", "args", "params")
_FIXED_WORDS = {f.lstrip("@"): f for f in P.FIXED}            # "wait" -> "@wait" ...
_QUOTES = "\"'`\u201c\u201d\u2018\u2019\u00ab\u00bb"
_NS = r"(?:[\w.-]+:)?"                                        # a namespace prefix on a tag ("antml:", "x:")
_THINK = re.compile(r"<(%s(?:thinking|think|reasoning|reflection|scratchpad))\b[^>]*>.*?(?:</\1\s*>|$)" % _NS,
                    re.S | re.I)
_XML_PARAM = re.compile(r"<%s(?:parameter|param|argument|arg)\s+name\s*=\s*[\"']?([\w.-]+)[\"']?\s*>([^<]*)"
                        r"(</[^>]*>|(?=<)|$)" % _NS, re.I)
_XML_ELEM = re.compile(r"<%s(option|choice|answer|option_id|text|reason|why)\s*>([^<]*)(</[^>]*>|(?=<)|$)" % _NS,
                       re.I)
_XML_CALL = re.compile(r"<%s(?:invoke|tool_call|function_call|function_calls|tool_use)\b" % _NS, re.I)
_LINE = re.compile(r"^[ \t>*#-]*\**[ \t]*(option|choice|answer|final answer|selected option|text|reason)[ \t]*\**"
                   r"[ \t]*[:=][ \t]*\**[ \t]*(.*?)[ \t]*$", re.M | re.I)
_KEY_ALIASES = {"enter": "return", "escape": "esc", "command": "cmd", "\u2318": "cmd", "pagedown": "page_down",
                "page down": "page_down", "page-down": "page_down", "pageup": "page_up", "page up": "page_up",
                "page-up": "page_up", "arrowdown": "down", "down arrow": "down", "arrowup": "up", "up arrow": "up",
                "arrowleft": "left", "left arrow": "left", "arrowright": "right", "right arrow": "right"}


def _lower_keys(d: dict) -> dict:
    return {str(k).strip().lower(): v for k, v in d.items()}


def _scalar(v) -> bool:
    return isinstance(v, (str, int, float)) and not isinstance(v, bool) and str(v).strip() != ""


def _as_obj(v):
    """A dict / list value, or a JSON string holding one ({"arguments": "{\"option\": ...}"})."""
    if isinstance(v, str) and v.lstrip()[:1] in "{[":
        v = _loads(v)
    return v if isinstance(v, (dict, list)) else None


def _holder(d: dict, depth: int = 0):
    """The dict that holds the answer's option: d itself or one nested in it ({"input": {...}},
    {"function": {"arguments": "<json>"}}, {"tool_calls": [...]}). "id" counts as the option only on a dict that is
    alone or with a reason: a tool call's envelope has an "id" of its own, and an echoed option listing
    ({"id": "el:3", "text": "Search"}) is not an answer."""
    low = _lower_keys(d)
    if any(k in low and _scalar(low[k]) for k in _OPTION_KEYS):
        return d
    if depth < 4:
        for v in d.values():
            v = _as_obj(v)
            for x in (v if isinstance(v, list) else [v]):
                h = _holder(x, depth + 1) if isinstance(x, dict) else None
                if h is not None:
                    return h
    if "id" in low and _scalar(low["id"]) and set(low) <= {"id", *_REASON_KEYS}:   # {"id": "el:12", "reason": ..}
        return d
    return None


def _fields(d: dict) -> dict:
    low = _lower_keys(d)
    out = {}
    for name, keys in (("option", _OPTION_KEYS + ("id",)), ("text", _TEXT_KEYS), ("reason", _REASON_KEYS),
                       ("noted", _NOTED_KEYS)):
        v = next((low[k] for k in keys if k in low and low[k] is not None and not isinstance(low[k], (dict, list))),
                 None)
        if v is not None:
            out[name] = str(v)
    return out


def _tool_answer(d: dict, depth: int = 0):
    """An agent function call written out as JSON ({"tool_use": "wait", "input": {...}}, {"name": "key",
    "arguments": "..."}): the goal option it means, when there is exactly one. Clicks at x/y and ask_user mean
    none (unreadable: asked again)."""
    low = _lower_keys(d)
    name = next((low[k] for k in _TOOL_NAME_KEYS if isinstance(low.get(k), str)), None)
    args = next((_as_obj(low[k]) for k in _TOOL_ARG_KEYS if k in low), None)
    if name is not None and (args is None or isinstance(args, dict)):
        name, args = name.rsplit(".", 1)[-1].strip().lower(), _lower_keys(args or {})
        why = f"called {name}"
        if name == "wait":
            return {"option": P.WAIT, "reason": why}
        if name == "type" and _scalar(args.get("text")):
            return {"option": "route:type", "text": str(args["text"]), "reason": why}
        if name == "key":
            combo = str(args.get("text") or args.get("combo") or args.get("key") or "").strip().lower()
            combo = _KEY_ALIASES.get(combo, combo).replace("+", "-").replace("command", "cmd")
            cid = next((c for c, k in P.KEY_COMBO.items() if k == combo), None)
            return {"option": cid, "reason": why} if cid else None
        if name == "scroll":
            way = str(args.get("scroll_direction") or args.get("direction") or "").lower()
            return {"option": f"key:scroll_{way}", "reason": why} if way in ("up", "down") else None
        return None
    if depth < 3:
        for v in d.values():
            v = _as_obj(v)
            for x in (v if isinstance(v, list) else [v]):
                a = _tool_answer(x, depth + 1) if isinstance(x, dict) else None
                if a:
                    return a
    return None


def _brace_end(t: str, i: int):
    """Index just past the object that opens at t[i] == "{" (strings in ", “...” or a Python-style '...'
    skipped), or None when it never closes (the reply was cut off)."""
    depth, j, n = 0, i, len(t)
    while j < n:
        c = t[j]
        if c == '"' or c == "\u201c" or (c == "'" and re.search(r"[{\[,:]\s*$", t[max(0, j - 8):j])):
            close = {'"': '"', "\u201c": "\u201d", "'": "'"}[c]
            j += 1
            while j < n and t[j] != close:
                j += 2 if t[j] == "\\" else 1
            if j >= n:
                return None
        elif c in "{[":
            depth += 1
        elif c in "}]":
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    return None


def _loads(s: str):
    """JSON, then the near-JSON models write: trailing commas, smart quotes, a Python dict repr."""
    import ast
    tries = [s, re.sub(r",(\s*[}\]])", r"\1", s)]
    smart = s.translate({0x201c: '"', 0x201d: '"', 0x2018: "'", 0x2019: "'"})
    if smart != s:
        tries += [smart, re.sub(r",(\s*[}\]])", r"\1", smart)]
    for x in tries:
        try:
            return json.loads(x)
        except (ValueError, RecursionError):
            pass
    if len(s) < 4000 and s.count("{") < 50:
        for x in tries:
            try:
                return ast.literal_eval(x)
            except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
                pass
    return None


def _field_scan(chunk: str) -> dict:
    """Fields of an object that is not valid JSON or was cut off: '{"option": "@wait", "reason": "still lo',
    {option: el:12}. A value counts only when it ended (closing quote, or , } or a line end after a bare one):
    a cut-off "el:1" may have been going to be "el:12". The reason may be cut off."""
    out = {}
    for name, keys in (("option", _OPTION_KEYS), ("text", _TEXT_KEYS), ("reason", _REASON_KEYS),
                       ("noted", _NOTED_KEYS)):
        pat = (r"(?:^|[{\s,])[\"'\u201c\u201d]?(%s)[\"'\u201c\u201d]?\s*[:=]\s*(?:\"((?:[^\"\\]|\\.)*)(\")?|'((?:[^'\\]|"
               r"\\.)*)(')?|\u201c([^\u201d]*)(\u201d)?|([^\s\"'\u201c,}][^,}\n]*?)\s*(?=([,}\n])|$))") % "|".join(keys)
        m = re.search(pat, chunk, re.I)
        if not m:
            continue
        g = m.groups()
        val, ended = next(((g[i], g[i + 1] is not None) for i in (1, 3, 5, 7) if g[i] is not None), (None, False))
        if val is None:
            continue
        if g[1] is not None:
            try:
                val = json.loads('"' + val + '"')
            except ValueError:
                pass
        if ended or name == "reason":
            out[name] = val
    return out


def _structured(t: str) -> list[tuple[int, dict]]:
    """(position, fields) of every answer-like object in t, in order: JSON / near-JSON objects (also in fences,
    in prose, in XML wrappers, nested in a tool call, cut off) and XML parameters (<invoke><parameter
    name="option">, antml- or other namespaced tags, <option>@wait</option>, single-quoted attributes)."""
    found, i, n, tries = [], 0, len(t), 0
    while True:
        i = t.find("{", i)
        tries += 1
        if i < 0 or tries > 200:                              # a reply is ~800 tokens: bounded, also for junk
            break
        end = _brace_end(t, i)
        if end is None:                                       # cut off: the fields that did arrive
            d = _field_scan(t[i:])
            if d.get("option"):
                found.append((i, d))
            break
        d = _loads(t[i:end])
        h = _holder(d) if isinstance(d, dict) else None
        if h is not None:
            found.append((i, _fields(h)))
            i = end
            continue
        a = _tool_answer(d) if isinstance(d, dict) else None
        if a and a.get("option"):
            found.append((i, dict(a, _tool=True)))
            i = end
            continue
        if d is None:
            f = _field_scan(t[i:end])
            if f.get("option"):
                found.append((i, f))
                i = end
                continue
        i += 1
    params = []                                               # (pos, key, value, ended)
    for rx in (_XML_PARAM, _XML_ELEM):
        for m in rx.finditer(t):
            params.append((m.start(), m.group(1).lower(), m.group(2), m.group(3) != "" or m.end() < n))
    params.sort()
    calls = [m.start() for m in _XML_CALL.finditer(t)] + [n]
    for pos, key, val, ended in params:
        if key not in _OPTION_KEYS or not ended or not val.strip():
            continue
        lo = max([c for c in calls if c <= pos] or [0])
        hi = min(c for c in calls if c > pos)
        d = {"option": val.strip()}
        for p2, k2, v2, e2 in params:
            if lo <= p2 < hi and k2 not in _OPTION_KEYS:
                name = ("text" if k2 in _TEXT_KEYS else "reason" if k2 in _REASON_KEYS
                        else "noted" if k2 in _NOTED_KEYS else None)
                if name and name not in d and (e2 or name == "reason"):
                    d[name] = v2.strip()
        found.append((pos, d))
    return sorted(found, key=lambda x: x[0])


def _norm_option(raw: str, ids: set[str] | None):
    """The listed id or fixed answer a written option means, else None. Takes surrounding space, quotes,
    backticks, ** and trailing punctuation off; "Option: el:12"; "wait" / "Done" -> "@wait" / "@done"; the id
    with its label after it ("el:12 (Search field)", "el:12 - Search field"); a different case."""
    s = re.sub(r"^\s*(?:option|choice|answer|id)\s*[:=]\s*", "", str(raw), flags=re.I)
    s = s.strip().strip(_QUOTES + "*").strip()
    ids = ids or set()
    for c in (s, s.rstrip(".,;:!?")):
        c = c.strip().strip(_QUOTES + "*").strip()
        if c in ids or c in P.FIXED:
            return c
        if c.lower().lstrip("@") in _FIXED_WORDS:
            return _FIXED_WORDS[c.lower().lstrip("@")]
    for c in (s, s.rstrip(".,;:!?")):                         # the id followed by its label
        for i in sorted(ids, key=len, reverse=True):
            if c.startswith(i) and (len(c) == len(i) or not re.match(r"[\w:.-]", c[len(i)])):
                return i
    tok = re.match(r"@?[\w][\w.:/-]*", s)
    if tok:
        tok = tok.group(0).rstrip(".:-")
        low = {i.lower(): i for i in ids}
        if tok in ids or tok in P.FIXED:
            return tok
        if tok.lower() in low:
            return low[tok.lower()]
        if tok.lower().lstrip("@") in _FIXED_WORDS and s[len(tok):][:1] in ("", ":", " ", ",", ".", "-", "("):
            return _FIXED_WORDS[tok.lower().lstrip("@")]      # "Wait: the screen is still loading"
    low = {i.lower(): i for i in ids}
    return low.get(s.lower())


def _read(text: str, ids: set[str] | None = None) -> dict:
    """The answer's fields {"option", "text", "reason"} ("option" only when one was found; normalised to a listed
    id or fixed answer when it is one).

    Several answers in one reply: the LAST one whose option is on the list (or a fixed answer) wins, else the last
    one found. Models often draft then finalise ("{...} Actually, the field needs focus first: {...}"), or quote
    the format before answering ({"option": "<id>"} then the real one); a final answer that is not on the list is
    reported as such (only when no answer in the reply is usable). Objects outside <thinking>/<reasoning> blocks
    come first: the reasoning text is read only when nothing outside it is an answer (cut off while thinking).
    A refusal or empty reply has no option (the chooser asks once more, then ends stuck with the why)."""
    text = text or ""
    outside = _THINK.sub(" ", text)
    for t in ((outside, text) if outside != text else (text,)):
        found = _structured(t)
        if not found:                                         # "Option: el:12" lines (prose answers)
            d = {}
            for m in _LINE.finditer(t):                       # the last option line, with the lines after it
                k = m.group(1).lower()
                k = "option" if k not in ("text", "reason") else k
                if k == "option":
                    d = {"option": m.group(2)}
                elif d and k not in d:
                    d[k] = m.group(2)
            if d.get("option"):
                found = [(0, d)]
        if not found:                                         # the whole reply is the id: "@wait", "`el:12`"
            bare = re.sub(r"^```\w*|```$", "", t.strip()).strip()
            if bare and "\n" not in bare and len(bare) <= 80:
                o = _norm_option(bare, ids)
                if o is not None and (o in P.FIXED or o in (ids or set())) and (
                        o not in P.FIXED or len(bare.split()) <= 2):
                    found = [(0, {"option": o})]
        usable = set(P.FIXED) | set(ids or ())
        good = [(p, d) for p, d in found if _norm_option(d.get("option", ""), ids) in usable]
        pick = (good or [(p, d) for p, d in found if str(d.get("option", "")).strip() and not d.get("_tool")])
        if pick:                                              # (an agent function that means no listed option:
            d = dict(pick[-1][1])                             # unreadable, so it is asked again)
            d.pop("_tool", None)
            o = _norm_option(d["option"], ids)
            d["option"] = o if o is not None else str(d["option"]).strip()
            return d
    return {}


def _answer_object(text: str) -> dict:
    """The answer's fields (see _read), without the list of ids."""
    return _read(text)


def _choice(text: str, ids: set[str]) -> tuple[Choice, bool]:
    """(the Choice, whether an option could be read at all)."""
    d = _read(text, ids)
    opt, why = str(d.get("option", "")).strip(), str(d.get("reason", ""))[:300]
    val = str(d.get("text") or "").strip()
    noted = str(d.get("noted") or "").strip()[:600]
    c, ok = _choice_of(text, ids, d, opt, why, val)
    c.noted = noted if ok else ""
    return c, ok


def _choice_of(text, ids, d, opt, why, val) -> tuple[Choice, bool]:
    if not opt:
        snippet = " ".join((text or "").split())[:160]
        return Choice(P.STUCK, None, None, why=(f"the picker's answer could not be read: {snippet!r}" if snippet
                                                else "the picker gave an empty answer")), False
    if opt in P.FIXED:
        return Choice(opt, None, None, why=why), True
    if opt not in ids:
        return Choice(P.STUCK, None, None,
                      why=f"picker chose {opt!r}, not on the list: {why or (text or '')[:120]}"), True
    return Choice(opt, {"text": val} if val else None, None, why=why), True


def parse_json_choice(text: str, ids: set[str]) -> Choice:
    return _choice(text, ids)[0]


def _tool_json(name, inp) -> str:
    """A tool call as text the reader takes: its input when that is the answer, else {"tool_use": name, ...}."""
    if isinstance(inp, str):
        inp = _loads(inp) if inp.strip() else {}
    if not isinstance(inp, dict):
        inp = {}
    if _holder(inp) is not None:
        return json.dumps(inp, default=str)
    return json.dumps({"tool_use": str(name or ""), "input": inp}, default=str)


def _block_text(b) -> str:
    """One content block as text: text blocks; tool_use blocks (SDK objects or the adapters' dicts) and Bedrock
    toolUse blocks as JSON; thinking / reasoning blocks and the adapters' raw items left out."""
    get = (lambda k: b.get(k)) if isinstance(b, dict) else (lambda k: getattr(b, k, None))
    kind = get("type")
    if kind in ("thinking", "redacted_thinking", "reasoning", "responses_raw", "converse_raw"):
        return ""
    if isinstance(b, dict) and "reasoningContent" in b:
        return ""
    if isinstance(b, dict) and isinstance(b.get("toolUse"), dict):
        tu = b["toolUse"]
        return _tool_json(tu.get("name"), tu.get("input"))
    if kind in ("tool_use", "server_tool_use", "function_call"):
        return _tool_json(get("name"), get("input") if get("input") is not None else get("arguments"))
    t = get("text")
    return t if isinstance(t, str) else ""


def _text_of(r) -> str:
    """Text of an Anthropic SDK message (objects) or of the OpenAI adapters' dicts. Tool calls are written out as
    JSON; a refusal with nothing else says so (for the step's why)."""
    content = r.get("content") if isinstance(r, dict) else getattr(r, "content", None)
    out = []
    for b in content or []:
        t = _block_text(b)
        if t:
            out.append(t if (isinstance(b, dict) and "text" in b) or getattr(b, "type", None) == "text"
                       else "\n" + t + "\n")
    text = "".join(out)
    stop = r.get("stop_reason") if isinstance(r, dict) else getattr(r, "stop_reason", None)
    if stop == "refusal" and not text.strip():
        det = (r.get("stop_details") if isinstance(r, dict) else getattr(r, "stop_details", None)) or {}
        det = det if isinstance(det, dict) else {"explanation": getattr(det, "explanation", "")}
        text = "[the model refused" + (f": {det.get('explanation') or det.get('category')}"
                                       if det.get("explanation") or det.get("category") else "") + "]"
    return text


ANSWER_SCHEMA = {"type": "object", "properties": {
    "option": {"type": "string", "description": "a candidate id from the list, or @wait / @stuck / @done"},
    "text": {"type": "string", "description": "free text for an action that takes it, else empty"},
    "noted": {"type": "string", "description": "what this screen shows that later steps need, else empty"},
    "reason": {"type": "string", "description": "one short sentence"}},
    "required": ["option", "text", "noted", "reason"], "additionalProperties": False}
PICK_EFFORT = "low"          # one step on a known list: low effort is enough, and fast
PICK_MAX_TOKENS = 8000       # room for the thinking current Claude models always do (Sonnet 5.5, Opus 5.5)


def _stop_of(r) -> str:
    return str((r.get("stop_reason") if isinstance(r, dict) else getattr(r, "stop_reason", "")) or "")


def client_complete(client, model: str, max_tokens: int = PICK_MAX_TOKENS, effort: str | None = PICK_EFFORT):
    """complete(system, user, png) over a fastcu.agent.client.make_client(...) client (messages.create).

    Anthropic clients (the API, Bedrock): the answer is constrained to ANSWER_SCHEMA (structured outputs) at low
    effort. Sonnet 5.5 / Opus 5.5 think before every answer (it can't be turned off); with max_tokens 800 and no
    effort the thinking used the budget up, so answers came back cut off or empty, and sometimes as a tool call
    written as text (owner's Mac 12-18). Models that refuse the effort or format field get the plain request.
    The OpenAI adapters (screenshot_each_turn) get a plain request: no agent tools (click / type / done) and no
    agent instructions, which they otherwise add to every call. complete.last: the last call's stop reason."""
    state = {"plain": False}

    def complete(system: str, user: str, png: bytes | None) -> str:
        content = [{"type": "text", "text": user}]
        if png:
            import base64
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                        "data": base64.b64encode(png).decode()}})
        kw = dict(model=model, max_tokens=max_tokens, system=system, messages=[{"role": "user", "content": content}])
        if getattr(client, "screenshot_each_turn", False):          # fastcu's OpenAI adapters
            r = client.messages.create(**kw, plain=True)
        elif state["plain"]:
            r = client.messages.create(**kw)
        else:
            oc = {"format": {"type": "json_schema", "schema": ANSWER_SCHEMA}}
            if effort:
                oc["effort"] = effort
            try:
                r = client.messages.create(**kw, output_config=oc)
            except Exception as e:                                    # noqa: BLE001
                if type(e).__name__ != "BadRequestError" or not any(
                        w in str(e) for w in ("effort", "output_config", "format", "schema")):
                    raise
                state["plain"] = True                                 # an older model: the plain request
                r = client.messages.create(**kw)
        complete.last = {"stop": _stop_of(r)}
        return _text_of(r)
    complete.last = {}
    return complete


def bedrock_complete(runtime, model: str, max_tokens: int = 800, effort: str | None = "low", usage: dict | None = None):
    """complete(system, user, png) over Bedrock Converse (the practice runs)."""
    from .teacher import converse_patient

    def complete(system: str, user: str, png: bytes | None) -> str:
        content = [{"text": user}] + ([{"image": {"format": "png", "source": {"bytes": png}}}] if png else [])
        kw = dict(modelId=model, system=[{"text": system}], messages=[{"role": "user", "content": content}],
                  inferenceConfig={"maxTokens": max_tokens})
        if effort and ".openai." in model:
            kw["additionalModelRequestFields"] = {"reasoning": {"effort": effort}}
        r = converse_patient(runtime, **kw)
        if usage is not None:
            u = r.get("usage") or {}
            usage["calls"] = usage.get("calls", 0) + 1
            usage["input_tokens"] = usage.get("input_tokens", 0) + int(u.get("inputTokens") or 0) + int(u.get("cacheWriteInputTokens") or 0) + int(u.get("cacheReadInputTokens") or 0)
            usage["output_tokens"] = usage.get("output_tokens", 0) + int(u.get("outputTokens") or 0)
        blocks = ((r.get("output") or {}).get("message") or {}).get("content") or []
        text = "".join(_block_text(b) if "text" in b else "\n" + _block_text(b) + "\n" for b in blocks
                       if _block_text(b))        # text and toolUse; reasoningContent left out
        if not text.strip() and r.get("stopReason") in ("content_filtered", "guardrail_intervened"):
            text = f"[the model refused: {r.get('stopReason')}]"
        return text
    return complete


class HandoffChooser:
    """The hand-off model as goal-mode picker: every runnable option, one JSON answer per step."""

    def __init__(self, complete, label: str, *, screenshot=None, notes: list | None = None):
        """notes: a list kept by the caller (GoalMode: carried into a follow-up request for a few minutes); when
        given it is used as is and never cleared here. Else the chooser keeps its own, per goal."""
        self.complete, self.label, self.screenshot = complete, label, screenshot
        self.last_shown: list[str] = []
        self.calls = 0
        self.carried = notes is not None
        self.notes: list[str] = notes if notes is not None else []   # noted on earlier screens (NOTED_RULE)
        self._goal, self._seen = None, 0

    def choose(self, goal: str, history: list[str], screen) -> Choice:
        from .teacher import user_text
        t = time.perf_counter()
        ctx = screen.context
        if not self.carried and (goal != self._goal or len(history) < self._seen):   # a new run (practice runs
            self._goal = goal                                                         # reuse one chooser)
            self.notes.clear()
        self._seen = len(history)
        self.last_shown = [c.id for c in ctx.candidates]
        png = self.screenshot() if self.screenshot else None
        self.calls += 1
        ids, user = {c.id for c in ctx.candidates}, user_text(goal, history, ctx)
        if self.notes:
            user = user.replace("\n\nOptions (id, tab, text):", "\nNoted so far: " + " | ".join(self.notes)
                                + "\n\nOptions (id, tab, text):", 1)
        if len(history) >= LONG_RUN:
            user += (f"\n\n({len(history)} steps taken. If your notes already hold enough for the goal, finish it "
                     "now with what you have.)")
        if png is None and self.screenshot is not None:
            user += "\n\n(No screenshot this step: Screen Recording is off or failed; go by the list.)"
        raw = self.complete(_system(), user, png)
        ans, readable = _choice(raw, ids)
        if not readable:                              # unreadable (or a refusal), not a real @stuck: asked once
            self.calls += 1                           # more, plainly; never more than once a step
            raw = self.complete(_system(), user + "\n\n" + RETRY_NOTE, png)
            ans, readable = _choice(raw, ids)
            if not readable:
                stop = (getattr(self.complete, "last", None) or {}).get("stop")
                ans.why = "asked twice" + (f" (stop: {stop})" if stop else "") + "; " + ans.why
        noted = ans.noted
        if noted and noted not in self.notes:
            self.notes.append(noted)
            ans.why = (ans.why + f" [noted: {noted[:200]}]").strip()
        if png is None and self.screenshot is not None:
            ans.why += " [no screenshot]"
        ans.ms, ans.who = round((time.perf_counter() - t) * 1000, 1), f"handoff:{self.label}"
        if ans.values is not None:
            cand = next((c for c in ctx.candidates if c.id == ans.answer), None)
            ans.values = {cand.slots[0]: ans.values["text"]} if cand is not None and cand.slots else None
        return ans


class EscalatingChooser:
    """Kinglet first, the reasoning model when Kinglet can't (off by default: settings
    goal.kinglet_first). Each step goes to `first` (local, fast) until it answers @stuck or is less sure than
    `below`; from then on, for the rest of this task, every step goes to `then` (the reasoning model).
    `escalated_at` (step index or None) and `escalate_ms` (the local time spent before it) are kept for the record."""

    def __init__(self, first, then, below: float = 0.5):
        self.first, self.then, self.below = first, then, below
        self.escalated_at: int | None = None
        self.escalate_ms = 0.0
        self.steps = 0
        self.last_shown: list[str] = []

    @property
    def who(self) -> str:
        return getattr(self.then if self.escalated_at is not None else self.first, "who", "")

    def choose(self, goal: str, history: list[str], screen) -> Choice:
        self.steps += 1
        if self.escalated_at is None:
            c = self.first.choose(goal, history, screen)
            self.last_shown = list(getattr(self.first, "last_shown", []) or [])
            unsure = c.p is not None and c.p < self.below and c.answer != P.WAIT
            if c.answer != P.STUCK and not unsure:
                return c
            self.escalated_at, self.escalate_ms = self.steps, self.escalate_ms + (c.ms or 0.0)
        c = self.then.choose(goal, history, screen)
        self.last_shown = list(getattr(self.then, "last_shown", []) or [])
        return c


class DaggerChooser:
    """Practice runs that correct the student (DAgger): on every screen the student (Kinglet) and the teacher
    both answer; the teacher's answer is kept as the step's label. The student's answer is acted on, except
    with probability `beta` and whenever the student would end the run (@done / @stuck) while the teacher
    does not agree: then the teacher's answer is acted on, so the run goes on past the student's mistakes."""

    def __init__(self, student, teacher, beta: float = 0.3, seed: int = 0):
        import random
        self.student, self.teacher, self.beta = student, teacher, beta
        self.rng = random.Random(seed)
        self.last_shown: list[str] = []
        self.who = "dagger"
        self.took = {"student": 0, "teacher": 0, "overrode_end": 0}

    def choose(self, goal: str, history: list[str], screen) -> Choice:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(2) as ex:                 # both answer the same screen at once
            fs = ex.submit(self.student.choose, goal, history, screen)
            ft = ex.submit(self.teacher.choose, goal, history, screen)
            s, t = fs.result(), ft.result()
        self.last_shown = list(getattr(self.student, "last_shown", []) or [])
        label = {"answer": t.answer, "values": t.values, "why": t.why, "student": s.answer,
                 "student_p": s.p, "agree": s.answer == t.answer}
        ends = s.answer in (P.DONE, P.STUCK) and t.answer != s.answer
        if ends or self.rng.random() < self.beta:
            self.took["overrode_end" if ends else "teacher"] += 1
            act = t
        else:
            self.took["student"] += 1
            act = s
        from dataclasses import replace as _replace
        return _replace(act, label=label, ms=(s.ms or 0.0) + (t.ms or 0.0),
                        why=(act.why or "") + (" [teacher]" if act is t else " [student]"))


def make_chooser(picker: str, *, small=None, big=None, filler=None, k: int = 24, values: dict | None = None,
                 jev: JevSystemOne | None = None, complete=None, label: str = "", screenshot=None,
                 notes: list | None = None):
    """The goal-mode chooser for a picker name (PICKERS). handoff: `complete` given (tests, Bedrock practice
    runs), else the Settings hand-off client (fastcu.agent.client; raises AgentUnavailable)."""
    if picker == "kinglet":
        return KingletChooser(small, big, k=k, filler=filler)
    if picker == "jev":
        model = (values or {}).get("actions.jev_model") or None
        ch = KingletChooser(small, jev or JevSystemOne(model=model), k=k, filler=filler)
        ch.who = "jev"
        return ch
    if picker == "handoff":
        if complete is None:
            from ..agent import client as AC
            values = values or {}
            complete, label = client_complete(AC.make_client(values), AC.model_id(values)), AC.label(values)
        return HandoffChooser(complete, label or "model", screenshot=screenshot, notes=notes)
    raise ValueError(f"unknown goal picker {picker!r} (one of {', '.join(PICKERS)})")
