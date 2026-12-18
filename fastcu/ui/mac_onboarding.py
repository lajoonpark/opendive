"""OpenDive's first-run onboarding window: four short steps in a 600 x 400 window whose content is a WKWebView
showing fastcu/ui/onboarding/. Hold to talk (the hold keys light up while they are down, the words come in
live, and "open Calculator" really runs), the listen shortcut (⌃⌥Space, which turns itself off once the command
is done), Where it lives (the menu-bar bird, Settings), and Add your contacts (Import Contacts: everyone not in
Settings › Memory › People yet, so "text Sam …" works). The capsule stays hidden while it is open.

    win = OnboardingWindow(shell, prefs, keys={"hold": ["⌃", "⌥"], ...})
    win.show()                                    # builds the window the first time; brings it forward
    win.event(e)                                  # main thread: an engine event, or {"type": "keys", "down": b}

Done, Skip-then-Done and Escape all count as seen (settings ui.welcomed): it opens by itself only once.
Main thread only. Nothing here runs on Linux; tests check the pure parts.
"""
from __future__ import annotations

import json
import os

PAGE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "onboarding")
UI_DIR = os.path.dirname(PAGE_DIR)                 # the page reads ../settings/icon-256.png
SIZE = (600, 400)
STYLE = (1 << 0) | (1 << 1) | (1 << 15)            # titled, closable, full-size content view
TITLE_HIDDEN = 1
VIEW_W, VIEW_H, VIEW_MIN_Y = 2, 16, 8
BACKING_BUFFERED = 2
DRAG_H = 40
HANDLER = "onboarding"                             # window.webkit.messageHandlers.onboarding
REFRONT_AFTER_S = 1.2                              # after the try-it command ran: the window comes back in front
FORWARD = ("word", "command", "result", "state")   # the engine events the page follows
LAST = 3                                           # the steps: 0 hold, 1 shortcut, 2 where it lives, 3 people

_CLASSES: dict = {}


def event_js(e: dict) -> str:
    return "window.onboarding && window.onboarding.event(" + json.dumps(e, ensure_ascii=True) + ");"


def update_js(state: dict) -> str:
    return "window.onboarding && window.onboarding.update(" + json.dumps(state, ensure_ascii=True) + ");"


def forwarded(e: dict) -> dict | None:
    """The part of an engine event the page needs, or None for events it doesn't follow."""
    t = e.get("type")
    if t not in FORWARD:
        return None
    keep = {"word": ("i", "text"), "command": ("phase",), "result": ("status", "label"), "state": ("state",)}[t]
    return {"type": t, **{k: e.get(k) for k in keep}}


def contacts_state(added: int | None = None, error: Exception | None = None) -> dict:
    """What the Add your contacts step shows after Import Contacts: {"added": n} or {"error", "denied"}."""
    if error is not None:
        return {"busy": False, "error": str(error) or "Could not read Contacts.",
                "denied": bool(getattr(error, "denied", False))}
    return {"busy": False, "added": int(added or 0)}


def key_names(hold: str) -> tuple[list, list]:
    """"ctrl-opt" -> (["⌃", "⌥"], ["control", "option"]): the keycaps the Try it step draws."""
    sym = {"ctrl": ("⌃", "control"), "control": ("⌃", "control"), "opt": ("⌥", "option"),
           "option": ("⌥", "option"), "alt": ("⌥", "option"), "cmd": ("⌘", "command"),
           "command": ("⌘", "command"), "shift": ("⇧", "shift")}
    parts = [sym[p] for p in (hold or "").lower().replace("+", "-").split("-") if p in sym]
    return [p[0] for p in parts], [p[1] for p in parts]


def shortcut_caps(shortcut: str) -> tuple[list, list]:
    """"ctrl-opt-space" -> (["⌃", "⌥", "Space"], ["control", "option", ""]): the keycaps of the listen shortcut."""
    parts = [p for p in (shortcut or "").lower().replace("+", "-").split("-") if p]
    if not parts:
        return [], []
    caps, names = key_names("-".join(parts[:-1]))
    last = parts[-1]
    return caps + [last.capitalize() if len(last) > 1 else last.upper()], names + [""]


def classes() -> dict:
    if _CLASSES:
        return _CLASSES
    import objc
    from Foundation import NSObject
    from .mac import _guard, to_python
    from .mac_settings import classes as settings_classes

    try:
        _CLASSES.update(Delegate=objc.lookUpClass("OpenDiveOnboardingDelegate"))
    except objc.nosuchclass_error:
        protocols = []
        for p in ("WKScriptMessageHandler", "WKNavigationDelegate", "NSWindowDelegate"):
            try:
                protocols.append(objc.protocolNamed(p))
            except Exception:
                pass

        class OpenDiveOnboardingDelegate(NSObject, protocols=protocols):
            def userContentController_didReceiveScriptMessage_(self, ucc, message):
                if str(message.name()) == HANDLER:
                    _guard(self.win.on_message, to_python(message.body()))

            def webViewWebContentProcessDidTerminate_(self, wv):
                _guard(wv.reload)

            def windowWillClose_(self, note):
                _guard(self.win.closed)

            def refront_(self, obj):
                _guard(self.win.front)

            def imported_(self, obj):
                _guard(self.win.imported)

        _CLASSES.update(Delegate=OpenDiveOnboardingDelegate)
    _CLASSES["Drag"] = settings_classes()["Drag"]  # the same clear strip that moves the window
    return _CLASSES


class OnboardingWindow:
    def __init__(self, shell, prefs, keys: dict | None = None, page_dir: str = PAGE_DIR):
        self.shell, self.prefs, self.page_dir = shell, prefs, page_dir
        self.keys = keys or {}
        self.window = self.web = self.delegate = None
        self.loaded = False
        self.step = 0
        self.seen = False                              # ui.welcomed written
        self.first_run = False
        self.contacts: dict | None = None              # the Import Contacts result the page shows
        try:                                           # the first run resumes where it was left: macOS quits and
            v = prefs.settings().values                # reopens OpenDive for Screen Recording (owner, 12-18)
            self.first_run = not v["ui.welcomed"]
            if self.first_run:
                self.step = max(0, min(LAST, int(v.get("ui.onboarding_step") or 0)))
        except Exception:
            pass

    def build(self) -> None:
        import AppKit
        import WebKit
        from Foundation import NSURL
        from .mac import make_transparent, objc_classes
        C = classes()
        self.AppKit = AppKit
        self.delegate = C["Delegate"].alloc().init()
        self.delegate.win = self
        w, h = SIZE
        win = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            AppKit.NSMakeRect(0, 0, w, h), STYLE, BACKING_BUFFERED, False)
        win.setReleasedWhenClosed_(False)
        win.setTitle_("Welcome to OpenDive")
        win.setTitleVisibility_(TITLE_HIDDEN)
        win.setTitlebarAppearsTransparent_(True)
        win.setDelegate_(self.delegate)
        try:
            win.setTabbingMode_(2)
        except Exception:
            pass
        content = win.contentView()
        bounds = content.bounds()
        cfg = WebKit.WKWebViewConfiguration.alloc().init()
        ucc = WebKit.WKUserContentController.alloc().init()
        ucc.addScriptMessageHandler_name_(self.delegate, HANDLER)
        cfg.setUserContentController_(ucc)
        web = objc_classes()["WebView"].alloc().initWithFrame_configuration_(bounds, cfg)
        make_transparent(web, AppKit.NSColor.clearColor())
        web.setAutoresizingMask_(VIEW_W | VIEW_H)
        content.addSubview_(web)
        drag = C["Drag"].alloc().initWithFrame_(
            AppKit.NSMakeRect(0, bounds.size.height - DRAG_H, bounds.size.width, DRAG_H))
        drag.setAutoresizingMask_(VIEW_W | VIEW_MIN_Y)
        content.addSubview_(drag)
        root = os.path.dirname(os.path.dirname(UI_DIR))      # fastcu/.. : the page also reads assets/icon
        read = root if os.path.isdir(os.path.join(root, "assets")) else UI_DIR
        url = NSURL.fileURLWithPath_(os.path.join(self.page_dir, "index.html"))
        web.loadFileURL_allowingReadAccessToURL_(url, NSURL.fileURLWithPath_isDirectory_(read, True))
        win.center()
        self.window, self.web, self.ucc = win, web, ucc

    def show(self) -> None:
        if self.window is None:
            self.build()
        self.front()

    def front(self) -> None:
        if self.window is None:
            return
        app = self.AppKit.NSApplication.sharedApplication()
        app.activateIgnoringOtherApps_(True)
        self.window.makeKeyAndOrderFront_(None)

    def is_open(self) -> bool:
        return bool(self.window is not None and self.window.isVisible())

    def close(self) -> None:
        if self.window is not None and self.window.isVisible():
            self.window.performClose_(None)

    def closed(self) -> None:
        self.mark_seen()                               # the close button counts too: never by itself again
        try:                                           # a Dock app stays active with no window: the person's
            import AppKit                              # app gets the keyboard back (unless Settings is open)
            app = AppKit.NSApp
            others = [w for w in app.windows() if w is not self.window and w.isVisible() and w.canBecomeMainWindow()]
            if not others:
                app.hide_(None)
        except Exception:
            pass

    def mark_seen(self) -> None:
        if self.seen:
            return
        self.seen = True
        try:
            self.prefs.command({"cmd": "welcomed", "close": False})
        except Exception:
            pass

    def _save_step(self) -> None:
        from .. import settings as ST
        try:
            ST.set_values({"ui.onboarding_step": self.step}, self.prefs.path, self.prefs.env)
        except Exception:
            pass

    # -- the page
    def on_message(self, body) -> None:
        if not isinstance(body, dict):
            return
        cmd = body.get("cmd")
        if cmd == "ready":
            self.loaded = True
            self._js(update_js({"step": self.step, "contacts": self.contacts, **self.keys}))
        elif cmd == "step":
            self.step = int(body.get("step") or 0)
            if self.first_run and not self.seen:
                self._save_step()
        elif cmd == "done":
            self.mark_seen()
            self.close()
        elif cmd == "contacts":
            self.import_contacts()
        elif cmd == "privacy":
            from .. import contacts as CT
            import AppKit
            from Foundation import NSURL
            AppKit.NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(CT.PRIVACY_URL))
        elif cmd == "settings":
            self.mark_seen()
            self.close()
            self.shell.open_settings()

    def import_contacts(self, run_async=None) -> None:
        """Import Contacts: read them on a worker (macOS may ask first), add everyone new to People, then show
        how many on the main thread."""
        if self.contacts and self.contacts.get("busy"):
            return
        self.contacts = {"busy": True}

        def run():
            try:
                self.contacts = contacts_state(added=self.prefs.import_contacts())
            except Exception as e:                     # noqa: BLE001 - the step says what went wrong
                self.contacts = contacts_state(error=e)
            if self.delegate is not None:
                self.delegate.performSelectorOnMainThread_withObject_waitUntilDone_("imported:", None, False)
            else:
                self.imported()
        if run_async is None:
            import threading
            threading.Thread(target=run, daemon=True).start()
        else:
            run_async(run)

    def imported(self) -> None:
        self._js(update_js({"contacts": self.contacts}))

    def event(self, e: dict) -> None:
        """An engine event (filtered) or {"type": "keys", "down": bool}, while the window is open."""
        if not self.loaded or not self.is_open():
            return
        f = e if e.get("type") == "keys" else forwarded(e)
        if f is None:
            return
        self._js(event_js(f))
        if self.step in (0, 1) and f["type"] == "result" and f.get("status") == "done":
            if self.step == 1:                         # the ⌃⌥Space try: listening turns itself off when it's done
                from . import events as E
                self.shell.engine.command(E.command("listen", on=False))
            self.delegate.performSelector_withObject_afterDelay_("refront:", None, REFRONT_AFTER_S)

    def _js(self, src: str) -> None:
        if self.web is not None:
            self.web.evaluateJavaScript_completionHandler_(src, None)

    def shutdown(self) -> None:
        if self.web is not None:
            try:
                self.ucc.removeScriptMessageHandlerForName_(HANDLER)
            except Exception:
                pass
