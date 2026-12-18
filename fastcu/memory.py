"""OpenDive's memory: a small plain file on this Mac, and nothing else.

    ~/.config/fastcu/memory.toml        ($FASTCU_MEMORY names another file)

    [people]                            # a name you say -> the email address
    "siobhan" = "siobhan@example.com"

    [phones]                            # a name you say -> the phone number (for texts in Messages)
    "siobhan" = "+15551234567"

    [apps]                              # what you call it -> the app
    "browser" = "Google Chrome"

    [sites]                             # a name you say -> the address
    "gmail" = "https://mail.google.com/mail/u/1/"

It is filled by saying (or typing) "remember that Siobhan's email is ...", "remember that Siobhan's number is 555 123 4567", "remember my browser is Chrome",
"remember that the dashboard is at vercel dot com slash dashboard"; "forget Siobhan's email" takes an entry
out. It can also be edited by hand. It is read by the rules in fastcu.skills ("open my browser", "go to
gmail", "write a draft to siobhan", "text siobhan that I'm on my way"). Settings' People pane edits the
same tables (and can import chosen people from Contacts when the owner clicks Import). Nothing in it is sent anywhere: the models never see it, and it is not
part of a hand-off to an online model.

    python -m fastcu.memory                      show the file and what is in it
    python -m fastcu.memory remember "siobhan's email is siobhan@example.com"
    python -m fastcu.memory forget "siobhan's email"
"""
from __future__ import annotations

import os
import re
import sys
import tomllib
from dataclasses import dataclass, field

TABLES = ("people", "phones", "apps", "sites", "names")
EMAIL = re.compile(r"^[a-z0-9][a-z0-9._%+-]*@[a-z0-9-]+(\.[a-z0-9-]+)+$")
# names with their own site, so "go to gmail" works on the first day (the file's [sites] wins)
SITES = {
    "gmail": "https://mail.google.com/",
    "google": "https://www.google.com/",
    "google calendar": "https://calendar.google.com/",
    "google drive": "https://drive.google.com/",
    "google docs": "https://docs.google.com/",
    "google sheets": "https://sheets.google.com/",
    "google maps": "https://maps.google.com/",
    "youtube": "https://www.youtube.com/",
    "github": "https://github.com/",
    "hacker news": "https://news.ycombinator.com/",
    "twitter": "https://x.com/",
    "linkedin": "https://www.linkedin.com/",
    "reddit": "https://www.reddit.com/",
    "amazon": "https://www.amazon.com/",
    "netflix": "https://www.netflix.com/",
    "wikipedia": "https://www.wikipedia.org/",
    "arxiv": "https://arxiv.org/",
    "hugging face": "https://huggingface.co/",
}
HELP = "Say “remember that Sam’s email is sam@example.com”"
HELP_PHONE = "Say “remember that Sam’s number is 555 123 4567”"


def default_path(env=None) -> str:
    env = os.environ if env is None else env
    p = env.get("FASTCU_MEMORY")
    if p:
        return os.path.expanduser(p)
    base = env.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "fastcu", "memory.toml")


def key(s: str) -> str:
    """How a name is stored and looked up: lower case, no possessive, no punctuation, single spaces."""
    s = re.sub(r"[’']s\b", "", s.lower().replace("’", "'"))
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", s).split())


TLDS = frozenset(("com", "org", "net", "edu", "gov", "io", "ai", "co", "dev", "app", "me", "us", "uk", "ca", "de", "in"))


def spoken_email(s: str) -> str | None:
    """"sam at example dot com" or "sam@example.com" -> "sam@example.com"; None if it is not an address.
    A recogniser often loses the last "dot" ("sam at example com"): it is put back before a known ending."""
    w = " " + s.strip().lower().rstrip(".,;!?") + " "
    if "@" not in w and " at " in w:
        local, domain = w.rsplit(" at ", 1)
        d = domain.split()
        if len(d) >= 2 and "dot" not in d and "." not in domain and d[-1] in TLDS:
            domain = " ".join(d[:-1]) + " dot " + d[-1]
        w = local + " at " + domain + " "
    for a, b in ((" at ", "@"), (" dot ", "."), (" underscore ", "_"), (" dash ", "-"), (" hyphen ", "-"),
                 (" plus ", "+")):
        w = w.replace(a, b)
    w = w.replace(" ", "")
    return w if EMAIL.match(w) else None


ADDRESS_GOES_ON = frozenset(("dot", "at", "underscore", "dash", "hyphen", "plus"))


def leading_email(s: str) -> str | None:
    """The address the words START with, whatever follows: "test@example.com with subject hello" or "sam at
    example dot com and say hi" -> the address alone (owner's Mac 12-18: the words after it were glued into
    the To field, "test@example.comwithsubjecthello"). The shortest run of words that reads as an address and
    is not followed by a word that goes on with it ("dot", "at", ...)."""
    ws = s.split()
    for k in range(1, len(ws) + 1):
        nxt = ws[k].lower().strip(".,;!?") if k < len(ws) else None
        if nxt in ADDRESS_GOES_ON:
            continue
        e = spoken_email(" ".join(ws[:k]))
        if e is not None:
            return e
    return None


DIGIT_WORDS = {"zero": "0", "oh": "0", "o": "0", "one": "1", "two": "2", "to": "2", "too": "2", "three": "3",
               "four": "4", "for": "4", "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9"}


def spoken_phone(s: str) -> str | None:
    """"555 123 4567", "(555) 123-4567", "five five five one two three ..." or "+44 20 7946 0958" -> a number
    Messages takes ("+15551234567"); None when it does not read as one. Ten digits without a country code are
    read as a US number (+1); anything else keeps the digits as given (with its "+")."""
    w = s.strip().lower().replace("plus ", "+ ")
    out, plus, twice = "", False, 0
    for t in re.findall(r"\+|[a-z]+|\d+", w):
        if t == "+":
            plus = plus or not out
            continue
        if t in ("double", "triple"):
            twice = 2 if t == "double" else 3
            continue
        if t.isdigit():
            d = t
        elif t in DIGIT_WORDS:
            d = DIGIT_WORDS[t]
        elif t in ("dash", "hyphen", "space", "and"):
            continue
        else:
            return None
        out += d * twice if twice and len(d) == 1 else d
        twice = 0
    if not 7 <= len(out) <= 15:
        return None
    if plus:
        return "+" + out
    if len(out) == 10:
        return "+1" + out
    if len(out) == 11 and out[0] == "1":
        return "+" + out
    return out


def show_phone(n: str) -> str:
    """"+15551234567" -> "(555) 123-4567"; other numbers as they are."""
    if re.fullmatch(r"\+1\d{10}", n or ""):
        return f"({n[2:5]}) {n[5:8]}-{n[8:]}"
    return n


def _squash(k: str) -> str:
    """A name as a recogniser may have heard it: no spaces ("test person" = "testperson"), no last "s" (the
    "'s" of "sam's email" comes back as "sams email")."""
    q = k.replace(" ", "")
    return q[:-1] if len(q) > 3 and q.endswith("s") else q


def _near(a: str, b: str) -> bool:
    """At most one letter added, missing or different."""
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    return a[i + 1:] == b[i + 1:] or a[i:] == b[i + 1:] or a[i + 1:] == b[i:]


_SOUND = {"b": "p", "p": "p", "d": "t", "t": "t", "g": "k", "k": "k", "q": "k", "c": "k", "f": "f", "v": "f",
          "s": "s", "z": "s", "x": "s", "j": "j", "m": "m", "n": "n", "l": "l", "r": "r", "h": "h"}


def _sound(k: str) -> str:
    """A rough key of how a name sounds, for names a recogniser spelt its own way ("shiv on" for "siobhan"):
    the consonants in order, like-sounding ones as one letter, doubled ones once; vowels, w and y dropped
    (a leading vowel stays as "a")."""
    q = k.replace(" ", "").replace("ph", "f").replace("ck", "k")
    out = "a" if q[:1] in tuple("aeiou") else ""
    for i, ch in enumerate(q):
        c = "s" if ch == "c" and q[i + 1:i + 2] in ("e", "i", "y") else _SOUND.get(ch, "")
        if c and not out.endswith(c):
            out += c
    return out


def _sounds_like(stored: str, said: str) -> bool:
    """`said` sounds like the stored name or its first name: three consonant sounds or more, the same ones."""
    a = _sound(said)
    return len(a) >= 3 and a in (_sound(stored), _sound(stored.split()[0]))


def _shape(k: str) -> str:
    """A looser key than `_sound`, for a name heard with other consonants gone ("shiv" for "siobhan"): the same
    consonant sounds with every run of vowels (w, y and an "h" inside the word count as vowels) as one "V"."""
    q = k.replace(" ", "").replace("ph", "f").replace("ck", "k")
    out = ""
    for i, ch in enumerate(q):
        if ch in "aeiouwy":
            c = "V"
        elif ch == "h":
            c = "h" if i == 0 else ""
        else:
            c = "s" if ch == "c" and q[i + 1:i + 2] in ("e", "i", "y") else _SOUND.get(ch, "")
        if c and not out.endswith(c):
            out += c
    return out


def _shaped_like(stored: str, said: str) -> bool:
    """`said` has the shape of the stored name or its first name: two consonant sounds or more around a vowel."""
    a = _shape(said)
    return len(a) >= 3 and len(a.replace("V", "")) >= 2 and a in (_shape(stored), _shape(stored.split()[0]))


LETTER_WORDS = {"ay": "a", "bee": "b", "be": "b", "see": "c", "sea": "c", "dee": "d", "ee": "e", "ef": "f",
                "eff": "f", "gee": "g", "aitch": "h", "age": "h", "eye": "i", "jay": "j", "kay": "k", "el": "l",
                "ell": "l", "em": "m", "en": "n", "oh": "o", "pee": "p", "pea": "p", "cue": "q", "queue": "q",
                "are": "r", "ar": "r", "es": "s", "ess": "s", "tee": "t", "tea": "t", "you": "u", "vee": "v",
                "ex": "x", "why": "y", "zee": "z", "zed": "z"}


def spoken_letters(text: str) -> str | None:
    """"s i o b h a n", "es you aitch double a es", "S-I-O-B-H-A-N" or the name typed out -> "siobhan"; None when it
    does not read as letters. A piece of up to three letters that is not a letter's name counts as it is written
    (a recogniser glues letters: "s u h a as"), and one long piece alone is the name typed out."""
    toks = re.findall(r"[a-z]+", text.lower().replace("-", " ").replace(".", " "))
    if not toks:
        return None
    if len(toks) == 1:
        return toks[0] if len(toks[0]) >= 2 else None
    out, twice, i = "", False, 0
    while i < len(toks):
        t = toks[i]
        if t == "double" and i + 1 < len(toks):
            if toks[i + 1] in ("you", "u") and (i + 2 == len(toks) or toks[i + 2] != "you"):
                out, i = out + "w", i + 2             # "double you"
                continue
            twice, i = True, i + 1
            continue
        if t in ("capital", "letter", "then", "and"):
            i += 1
            continue
        c = t if len(t) == 1 else LETTER_WORDS.get(t) or (t if len(t) <= 3 else None)
        if c is None:
            return None
        out += c * 2 if twice and len(c) == 1 else c
        twice, i = False, i + 1
    return out if len(out) >= 2 else None


def spoken_site(s: str) -> str | None:
    """"vercel dot com slash dashboard" or "https://x.dev/a" -> an https address; None if it is not one."""
    w = " " + s.strip().lower().rstrip(",;!?") + " "
    for a, b in ((" dot ", "."), (" slash ", "/"), (" colon ", ":"), (" dash ", "-")):
        w = w.replace(a, b)
    u = w.replace(" ", "").rstrip(".")
    host = u.split("://", 1)[-1].split("/", 1)[0]
    if "@" in u or not re.match(r"^[a-z0-9-]+(\.[a-z0-9-]+)+(:\d+)?$", host):
        return None
    return u if "://" in u else "https://" + u


SHOWN = {"youtube": "YouTube", "github": "GitHub", "linkedin": "LinkedIn", "arxiv": "arXiv"}


def show_name(k: str) -> str:
    return SHOWN.get(k) or " ".join(w[:1].upper() + w[1:] for w in k.split())


@dataclass
class Note:
    """What the capsule says after a "remember" or "forget"."""
    ok: bool
    text: str
    sub: str = ""


@dataclass
class Memory:
    path: str | None = None                 # None: kept in this process only (tests)
    people: dict = field(default_factory=dict)
    phones: dict = field(default_factory=dict)   # a name you say -> the phone number (texts in Messages)
    apps: dict = field(default_factory=dict)
    sites: dict = field(default_factory=dict)
    names: dict = field(default_factory=dict)   # how a name is written -> what the recogniser hears ("a | b")
    problem: str = ""                       # the file could not be read: nothing is written over it

    # -- the file
    @classmethod
    def load(cls, path: str | None = None, env=None) -> "Memory":
        path = os.path.expanduser(path) if path else default_path(env)
        m = cls(path)
        if not os.path.exists(path):
            return m
        try:
            with open(path, "rb") as f:
                raw = tomllib.load(f)
        except (OSError, tomllib.TOMLDecodeError) as e:
            m.problem = f"{path}: could not be read ({e})"
            return m
        for t in TABLES:
            got = raw.get(t)
            if isinstance(got, dict):
                getattr(m, t).update({key(str(k)): str(v) for k, v in got.items() if isinstance(v, str) and key(str(k))})
        return m

    def dumps(self) -> str:
        def q(s):
            return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
        out = ["# OpenDive's memory (fastcu.memory). It stays on this Mac. Edit it freely.",
               "# Say \"remember that Sam's email is sam@example.com\" or \"forget Sam's email\"."]
        for t, about in (("people", "a name you say -> the email address"),
                         ("phones", "a name you say -> the phone number"), ("apps", "what you call it -> the app"),
                         ("sites", "a name you say -> the address"),
                         ("names", "how a name is written -> what is heard for it (\"a | b\"); say \"shiv on "
                                   "spelled S I O B H A N\"")):
            out += ["", f"[{t}]    # {about}"] + [f"{q(k)} = {q(v)}" for k, v in sorted(getattr(self, t).items())]
        return "\n".join(out) + "\n"

    def save(self) -> None:
        if self.path is None:
            return
        if self.problem:
            raise OSError(self.problem)
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)      # addresses: the owner only
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(self.dumps())
        os.replace(tmp, self.path)

    # -- lookups
    def person(self, name: str, loose: bool = True) -> tuple[str, str] | None:
        """(stored name, email) for a name as said or heard: the whole stored name; a first name only one person
        has; then, because names come through a speech recogniser, the same letters with the spaces and a last
        "s" ignored ("test person" / "testpersons"); then one letter off, for names of five letters or more
        ("tesperson"); then the same consonant sounds ("shiv on" for "siobhan"); last the same shape of
        consonants and vowels ("shiv"; not with `loose` off, which the draft rule passes while other words
        follow the name). Each step counts only when exactly one stored person fits."""
        k = self._match(name, self.people, loose)
        return (k, self.people[k]) if k is not None else None

    def contact(self, name: str, loose: bool = True) -> tuple[str, str] | None:
        """(stored name, where a text goes) for a name as said or heard, matched as `person` does over everyone
        with a phone number or an email: the phone number when there is one, else the email (iMessage)."""
        pool = {**self.people, **self.phones}
        k = self._match(name, pool, loose)
        if k is None:
            return None
        return k, self.phones.get(k) or self.people[k]

    def everyone(self) -> list[str]:
        """Every stored person's name (with an email, a phone number or both)."""
        return sorted(set(self.people) | set(self.phones))

    @staticmethod
    def _match(name: str, pool, loose: bool = True) -> str | None:
        k = key(name)
        if not k:
            return None
        if k in pool:
            return k
        sq = _squash(k)
        for fits in (lambda p: p.split()[:1] == [k],
                     lambda p: _squash(p) == sq or _squash(p.split()[0]) == sq,
                     lambda p: len(sq) >= 5 and (_near(_squash(p), sq) or _near(_squash(p.split()[0]), sq)),
                     lambda p: _sounds_like(p, k),
                     lambda p: loose and _shaped_like(p, k)):
            hits = [p for p in pool if fits(p)]
            if len(hits) == 1:
                return hits[0]
            if hits:
                return None                          # two people fit: not enough to choose
        return None

    def longer_person(self, name: str) -> bool:
        """Another stored name starts with this one ("sam" and "sam lee"): wait for the end before deciding."""
        k = key(name)
        return any(p.startswith(k + " ") for p in self.everyone())

    def site(self, name: str) -> str | None:
        k = key(name)
        return self.sites.get(k) or SITES.get(k)

    def site_names(self) -> set[str]:
        return set(self.sites) | set(SITES)

    def heard_as(self) -> dict:
        """What the recogniser hears (a tuple of words) -> how the name is written, from [names]."""
        out = {}
        for written, heard in self.names.items():
            for h in heard.split("|"):
                k = tuple(key(h).split())
                if k and " ".join(k) != written:
                    out[k] = written
        return out

    def name_like(self, said: str) -> str | None:
        """A stored person's name or first name that `said` is a recogniser's spelling of: the same letters
        (spaces and a last "s" aside), one letter off (five letters or more), or the same consonant sounds
        (three or more). None when `said` is a stored name as it is, or when not exactly one name fits."""
        k = key(said)
        forms = {}
        for p in self.everyone():
            forms.setdefault(p, p)
            forms.setdefault(p.split()[0], p.split()[0])
        if not k or k in forms:
            return None
        sq = _squash(k)
        for fits in (lambda f: _squash(f) == sq,
                     lambda f: len(sq) >= 5 and _near(_squash(f), sq),
                     lambda f: len(_sound(k)) >= 3 and _sound(f) == _sound(k)):
            hits = [f for f in forms if fits(f)]
            if len(hits) == 1:
                return hits[0]
            if hits:
                return None
        return None

    # -- remember / forget
    def _spelled(self, heard: str, letters: str) -> Note:
        written = spoken_letters(letters)
        said = key(re.sub(r"\s+is$", "", heard.strip()))
        if written is None:
            return Note(False, "I did not catch the spelling", "say the letters one by one, or type the name")
        if not said:
            return Note(False, "I did not catch which name that is", HELP)
        old = [h.strip() for h in self.names.get(written, "").split("|") if h.strip()]
        if said != written and said not in old:
            old.append(said)
        sub = f"when I hear “{said}”" if said != written else "as it is written"
        return self._put("names", written, " | ".join(old), f"I’ll write {show_name(written)}", sub)

    def remember(self, text: str) -> Note:
        """One sentence, with or without the word "remember" in front. Saves the file when it understood."""
        s = " ".join(text.replace("’", "'").split())
        s = re.sub(r"^(?:please\s+)?(?:remember|note|save)\s+(?:that\s+)?", "", s, flags=re.I).strip()
        low = s.lower()
        m = re.match(r"^(?P<h>.+?)\s+(?:spelled|spelt)\s+(?P<l>.+)$", low)
        if m:                                    # "shiv on (is) spelled S I O B H A N"
            return self._spelled(m.group("h"), m.group("l"))
        m = (re.match(r"^(?:the\s+)?e-?\s?mail(?:\s+address)?\s+(?:of|for)\s+(?P<n>.+?)\s+is\s+(?P<v>.+)$", low)
             or re.match(r"^(?P<n>.+?)(?:'s|s')?\s+e-?\s?mail(?:\s+address)?\s+is\s+(?P<v>.+)$", low))
        if m:
            name, email = key(m.group("n")), spoken_email(m.group("v"))
            name = "me" if name in ("my", "i", "me", "mine") else name
            if not name:
                return Note(False, "I did not catch whose email that is", HELP)
            if email is None:
                return Note(False, "That does not read as an email address", m.group("v").strip()[:60])
            whose = "your" if name == "me" else show_name(name) + ("’" if name.endswith("s") else "’s")
            return self._put("people", name, email, f"I’ll remember {whose} email", email)
        phone = r"(?:phone(?:\s+number)?|number|cell(?:\s+(?:phone|number))?|mobile(?:\s+number)?)"
        m = (re.match(r"^(?:the\s+)?" + phone + r"\s+(?:of|for)\s+(?P<n>.+?)\s+is\s+(?P<v>.+)$", low)
             or re.match(r"^(?P<n>.+?)(?:'s|s')?\s+" + phone + r"\s+is\s+(?P<v>.+)$", low))
        if m:
            name, num = key(m.group("n")), spoken_phone(m.group("v"))
            name = "me" if name in ("my", "i", "me", "mine") else name
            if not name:
                return Note(False, "I did not catch whose number that is", HELP_PHONE)
            if num is None:
                return Note(False, "That does not read as a phone number", m.group("v").strip()[:60])
            whose = "your" if name == "me" else show_name(name) + ("’" if name.endswith("s") else "’s")
            return self._put("phones", name, num, f"I’ll remember {whose} number", show_phone(num))
        m = re.match(r"^(?:that\s+)?my\s+(?P<n>.+?)\s+is\s+(?:at\s+)?(?P<v>.+)$", low) \
            or re.match(r"^(?:the\s+)?(?P<n>.+?)\s+is\s+(?:at\s+)?(?P<v>.+)$", low)
        if m:
            name, raw = key(m.group("n")), s[m.start("v"):].strip().rstrip(".!?")
            url = spoken_site(raw)
            if not name:
                return Note(False, "I did not catch what to call it", HELP)
            if url is not None:
                return self._put("sites", name, url, f"I’ll remember {show_name(name)}", url.split("://", 1)[1])
            if low.startswith("my ") or low.startswith("that my "):
                app = re.sub(r"^(?:the\s+)?(.*?)(?:\s+app)?$", r"\1", raw, flags=re.I).strip()
                if app:
                    return self._put("apps", name, app, f"I’ll use {show_name(app) if app.islower() else app} "
                                     f"as your {name}", "")
        return Note(False, "I can remember emails, numbers, apps and sites", HELP)

    def forget(self, text: str) -> Note:
        s = re.sub(r"^(?:please\s+)?forget\s+(?:about\s+)?(?:that\s+)?", "", " ".join(text.split()), flags=re.I)
        only = ("phones",) if re.search(r"\b(?:phone|number|cell|mobile)\b", s, re.I) else \
            ("people",) if re.search(r"\be-?\s?mail\b", s, re.I) else TABLES
        k = key(re.sub(r"\b(?:e-?\s?mail(?:\s+address)?|phone(?:\s+number)?|number|cell|mobile|my|the)\b", " ", s,
                       flags=re.I))
        hit = [(t, k) for t in only if k and k in getattr(self, t)]
        if not hit and k:
            p = self.contact(k)
            hit = [(t, p[0]) for t in ("people", "phones") if p and t in only and p[0] in getattr(self, t)]
        if not hit:
            return Note(False, f"Nothing saved for {show_name(k)}" if k else "I did not catch what to forget")
        for t, name in hit:
            del getattr(self, t)[name]
        try:
            self.save()
        except OSError as e:
            return Note(False, "Could not write the memory file", str(e)[:80])
        return Note(True, f"Forgot {show_name(hit[0][1])}")

    def _put(self, table: str, name: str, value: str, text: str, sub: str) -> Note:
        old = getattr(self, table).get(name)
        getattr(self, table)[name] = value
        try:
            self.save()
        except OSError as e:
            if old is None:
                del getattr(self, table)[name]
            else:
                getattr(self, table)[name] = old
            return Note(False, "Could not write the memory file", str(e)[:80])
        return Note(True, text, sub)

    def describe(self) -> list[str]:
        out = [f"memory file: {self.path or '(none, this run only)'}" + (f"  [{self.problem}]" if self.problem else "")]
        for t in TABLES:
            for k, v in sorted(getattr(self, t).items()):
                out.append(f"  {t}: {k} = {v}")
        if len(out) == 1:
            out.append("  (empty)")
        return out


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    m = Memory.load()
    if argv[:1] in (["remember"], ["forget"]) and len(argv) > 1:
        n = getattr(m, argv[0])(" ".join(argv[1:]))
        print(n.text + (f": {n.sub}" if n.sub else ""))
        return 0 if n.ok else 1
    if argv and argv != ["show"]:
        print(__doc__)
        return 2
    print("\n".join(m.describe()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
