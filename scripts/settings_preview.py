"""Build the settings window's browser preview: one self-contained HTML file (page + CSS + JS + a mock host).

    python scripts/settings_preview.py [OUT.html] [--pane models] [--theme light|dark] [--state FILE.json]

The starting state comes from the real fastcu.ui.prefs.Prefs (a throwaway settings file, an in-memory secret
store, made-up permissions), so the preview shows exactly the shape the Mac app sends.
"""
import argparse
import base64
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastcu import keychain as K  # noqa: E402
from fastcu.ui import prefs as P  # noqa: E402

HERE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fastcu", "ui", "settings")


class FakeShell:
    def permissions(self):
        return {"microphone": True, "accessibility": True, "screen": False}


def initial_state(pane: str) -> dict:
    K.set_store(K.MemoryStore())
    d = tempfile.mkdtemp()
    p = P.Prefs(path=os.path.join(d, "settings.toml"), env={"FASTCU_MEMORY": os.path.join(d, "memory.toml")},
                shell=FakeShell(), info={"version": "0.1 (research preview)", "pair": "blind-v1"})
    s = p.state()
    s["pane"] = pane
    s["path"] = "~/.config/fastcu/settings.toml"
    s["speech"]["voice"] = True
    s["speech"]["current"] = "earlybird"
    s["speech"]["parakeet_ready"] = True
    s["goal"] = {"started": False}
    s["actions"]["running"] = {"on": False, "error": "", "ms": None, "calls": 0, "fallbacks": 0, "version": ""}
    s["memory"] = {"path": "~/.config/fastcu/memory.toml", "exists": True, "counts": {"people": 2, "apps": 1, "sites": 0}}
    s["people"] = [   # made up
        {"key": "maya chen", "name": "Maya Chen", "phone": "+15550142233", "phone_shown": "(555) 014-2233", "email": "maya@example.com"},
        {"key": "sam", "name": "Sam", "phone": "+15550198811", "phone_shown": "(555) 019-8811", "email": ""},
        {"key": "theo", "name": "Theo", "phone": "", "phone_shown": "", "email": "theo@example.com"}]
    return s


CONTACTS = [  # made up: what Import from Contacts shows in the preview
    {"id": str(i), "name": n, "phones": [ph] if ph else [], "emails": [em] if em else []}
    for i, (n, ph, em) in enumerate([
        ("Ada Okafor", "(555) 010-4471", "ada@example.com"), ("Ben Ruiz", "(555) 013-0921", ""),
        ("Chloe Martin", "", "chloe@example.org"), ("Dev Patel", "(555) 016-7750", "dev@example.com"),
        ("Elena Novak", "(555) 011-2398", ""), ("Maya Chen", "(555) 014-2233", "maya@example.com"),
        ("Noah Kim", "(555) 017-3304", "noah@example.net"), ("Priya Shah", "(555) 012-8846", ""),
        ("Sam", "(555) 019-8811", ""), ("Zoe Laurent", "(555) 018-6627", "zoe@example.com")])]


def build(pane: str = "models", theme: str = "", state: dict | None = None) -> str:
    read = lambda f: open(os.path.join(HERE, f), encoding="utf-8").read()
    st = state or initial_state(pane)
    cls = {"light": "light", "dark": "dark"}.get(theme, "")
    icons = {px: "data:image/png;base64," + base64.b64encode(open(os.path.join(HERE, f"icon-{px}.png"), "rb").read()).decode()
             for px in (64, 256)}
    return ("<!doctype html>\n<html lang=\"en\"" + (f' class="{cls}"' if cls else "") + ">\n<head>\n<meta charset=\"utf-8\">\n"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n<title>OpenDive Settings</title>\n"
            "<style>\n" + read("settings.css") + "\n</style>\n</head>\n<body>\n<div id=\"app\" class=\"app\" aria-busy=\"true\"></div>\n"
            "<script>window.__initialState = " + json.dumps(st).replace("</", "<\\/") + ";\nwindow.__icons = " + json.dumps(icons) + ";\nwindow.__contacts = " + json.dumps(CONTACTS) + ";</script>\n"
            "<script>\n" + read("preview.js") + "\n</script>\n<script>\n" + read("settings.js") + "\n</script>\n"
            "</body>\n</html>\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", nargs="?", default="settings-preview.html")
    ap.add_argument("--pane", default="models", choices=P.PANES)
    ap.add_argument("--theme", default="")
    a = ap.parse_args()
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(build(a.pane, a.theme))
    print(a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
