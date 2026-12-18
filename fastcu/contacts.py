"""Read people from macOS Contacts, ONLY when the owner clicks Import in Settings › Memory ("People
list + import button"). Nothing here runs by itself, nothing read is kept: the window shows the list, the owner
ticks the people to add, and only those go to the memory file (fastcu.memory [phones] / [people]).

The read goes through the Contacts app's scripting (JavaScript for Automation, one bulk read of names, phones and
emails): macOS asks once whether OpenDive may control Contacts. Contacts is quit again if it was not running.
"""
from __future__ import annotations

import json
import subprocess
import sys

READ_S = 60.0
JXA = r"""
const C = Application("Contacts");
const was = C.running();
const names = C.people.name(), phones = C.people.phones.value(), emails = C.people.emails.value();
const ids = C.people.id();
if (!was) { try { C.quit(); } catch (e) {} }
JSON.stringify(names.map((n, i) => ({id: ids[i], name: n || "", phones: phones[i] || [], emails: emails[i] || []})));
"""


class ContactsError(Exception):
    def __init__(self, msg: str = "", denied: bool = False):
        super().__init__(msg)
        self.denied = denied                         # macOS said no (Privacy & Security › Automation)


PRIVACY_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_Automation"


def nameless(name: str) -> bool:
    """A contact with no name: Contacts shows its email or number in the name's place ("sam4@gmail.com",
    "(603) 555-0142"). Nobody says those, so they are left out (owner 12-18)."""
    return "@" in name or not any(c.isalpha() for c in name)


def parse(raw: str) -> list[dict]:
    """The reader's JSON -> [{"id", "name", "phones", "emails"}], named people with a phone or an email only,
    sorted by name; numbers and addresses as they are in Contacts (the memory normalises what is saved)."""
    try:
        rows = json.loads(raw or "[]")
    except json.JSONDecodeError as e:
        raise ContactsError(f"could not read the Contacts list ({e})") from e
    out = []
    for r in rows if isinstance(rows, list) else []:
        name = " ".join(str(r.get("name") or "").split())
        phones = [str(p).strip() for p in r.get("phones") or [] if str(p).strip()]
        emails = [str(e).strip() for e in r.get("emails") or [] if str(e).strip()]
        if name and (phones or emails) and not nameless(name):
            out.append({"id": str(r.get("id") or name), "name": name, "phones": phones, "emails": emails})
    return sorted(out, key=lambda r: r["name"].casefold())


def read(run=subprocess.run) -> list[dict]:
    """Everyone in Contacts with a phone number or an email (macOS asks for permission the first time)."""
    if sys.platform != "darwin" and run is subprocess.run:
        raise ContactsError("Contacts can only be read on a Mac")
    try:
        r = run(["/usr/bin/osascript", "-l", "JavaScript", "-e", JXA], capture_output=True, text=True, timeout=READ_S)
    except subprocess.TimeoutExpired as e:
        raise ContactsError("Contacts took too long to answer") from e
    if r.returncode != 0:
        err = (r.stderr or "").strip()
        if "-1743" in err or "not allowed" in err.lower() or "not authorized" in err.lower():
            raise ContactsError("OpenDive isn't allowed to read Contacts. Turn it on in System Settings › "
                                "Privacy & Security › Automation, then try again.", denied=True)
        raise ContactsError(f"could not read Contacts ({err[:160] or 'no answer'})")
    return parse(r.stdout)


def add_new(m, rows: list[dict]) -> int:
    """Everyone read (parse()'s rows) who is not in the memory yet goes to its [phones] / [people] tables, with
    the first phone number and email that work, as Settings › Memory › Import adds them. People already there
    are left as they are. The number added; the caller saves m."""
    from . import memory as MEM
    have, added = set(m.everyone()), 0
    for r in rows:
        name = MEM.key(r.get("name") or "")
        if not name or name in have:
            continue
        phone = next((p for p in map(MEM.spoken_phone, r.get("phones") or []) if p), None)
        email = next((e for e in map(MEM.spoken_email, r.get("emails") or []) if e), None)
        if not (phone or email):
            continue
        if phone:
            m.phones[name] = phone
        if email:
            m.people[name] = email
        have.add(name)
        added += 1
    return added
