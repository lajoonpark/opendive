"""The Settings window on the Mac: a normal titled window (traffic lights, resizable, remembers its place) whose
whole content is a WKWebView showing fastcu/ui/settings/ (the page paints its own flat sidebar and content: the
"App" look, not System Settings' translucent sidebar). The page posts small commands (window.webkit.messageHandlers.opendive); Prefs
(fastcu/ui/prefs.py) applies them and the new state goes back with window.opendive.update(state).

    win = SettingsWindow(shell, prefs)
    win.show("models")                             # builds the window the first time; brings it forward
    win.push(state)                                # from any thread: drawn on the main thread

Main thread only, except push(). Nothing here is run on Linux; tests/test_mac_settings.py checks the pure parts.
"""
from __future__ import annotations

import json
import os
import threading

SETTINGS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings")
SIZE = (780, 560)                                  # points; the page is laid out for 680 x 460 and up
MIN_SIZE = (680, 460)
SIDEBAR_W = 184                                    # settings.css --sidebar-w
DRAG_H = 52                                        # settings.css .drag: the strip at the top that moves the window
AUTOSAVE = "OpenDiveSettings"                      # the window's frame is kept between runs
STYLE = (1 << 0) | (1 << 1) | (1 << 2) | (1 << 3) | (1 << 15)   # titled, closable, miniaturizable, resizable,
                                                                 # full-size content view
TITLE_HIDDEN = 1                                   # NSWindowTitleHidden
VIEW_W, VIEW_H, VIEW_MIN_Y = 2, 16, 8              # NSViewWidthSizable, HeightSizable, MinYMargin
BACKING_BUFFERED = 2
HANDLER = "opendive"                               # window.webkit.messageHandlers.opendive

_CLASSES: dict = {}


def update_js(state: dict) -> str:
    """The script that hands a state to the page. ASCII only (no U+2028 surprises)."""
    return "window.opendive && window.opendive.update(" + json.dumps(state, ensure_ascii=True) + ");"


def page_mtime(page_dir: str) -> float:
    """The newest modification time of the page's files (0 if it can't be read)."""
    try:
        return max((os.path.getmtime(os.path.join(page_dir, f)) for f in os.listdir(page_dir)), default=0.0)
    except OSError:
        return 0.0


def double_click_action(pref: str | None) -> str:
    """What a double click on the title strip does, as System Settings > Desktop & Dock says
    (AppleActionOnDoubleClick): "zoom" (the default, "Fill" / "Maximize"), "minimize" or "none"."""
    p = (pref or "").strip().lower()
    if p == "minimize":
        return "minimize"
    if p in ("none", "no action"):
        return "none"
    return "zoom"


def classes() -> dict:
    """The Objective-C classes, defined once per process (see mac.objc_classes)."""
    if _CLASSES:
        return _CLASSES
    import objc
    import AppKit
    from Foundation import NSObject
    from .mac import _guard, to_python

    try:
        _CLASSES.update(Delegate=objc.lookUpClass("OpenDiveSettingsDelegate"),
                        Drag=objc.lookUpClass("OpenDiveDragView"))
        return _CLASSES
    except objc.nosuchclass_error:
        pass

    protocols = []
    for p in ("WKScriptMessageHandler", "WKNavigationDelegate", "NSWindowDelegate"):
        try:
            protocols.append(objc.protocolNamed(p))
        except Exception:
            pass

    class OpenDiveSettingsDelegate(NSObject, protocols=protocols):
        def userContentController_didReceiveScriptMessage_(self, ucc, message):
            if str(message.name()) == HANDLER:
                _guard(self.win.on_message, to_python(message.body()))

        def webView_didFinishNavigation_(self, wv, nav):
            _guard(self.win.page_loaded)

        def webViewWebContentProcessDidTerminate_(self, wv):
            _guard(wv.reload)

        def windowWillClose_(self, note):
            _guard(self.win.closed)

        def windowDidBecomeKey_(self, note):     # back from System Settings: the permissions may have changed
            _guard(self.win.prefs.push)

        def openSettings_(self, sender):
            _guard(self.win.show)

        def pushState_(self, obj):
            _guard(self.win.flush)

    class OpenDiveDragView(AppKit.NSView):
        """A clear strip over the top of the window: dragging it moves the window, a double click zooms (as a
        title bar does). The traffic lights sit above it and keep their clicks."""

        def isOpaque(self):
            return False

        def acceptsFirstMouse_(self, event):
            return True

        def mouseDown_(self, event):
            w = self.window()
            if w is None:
                return
            if int(event.clickCount()) == 2:
                act = double_click_action(AppKit.NSUserDefaults.standardUserDefaults().stringForKey_(
                    "AppleActionOnDoubleClick"))
                if act == "zoom":
                    w.performZoom_(None)
                elif act == "minimize":
                    w.performMiniaturize_(None)
                return
            w.performWindowDragWithEvent_(event)

    _CLASSES.update(Delegate=OpenDiveSettingsDelegate, Drag=OpenDiveDragView)
    return _CLASSES


class SettingsWindow:
    def __init__(self, shell, prefs, page_dir: str = SETTINGS_DIR):
        self.shell, self.prefs, self.page_dir = shell, prefs, page_dir
        self.window = self.web = None
        self.loaded = False
        self.pending = None                            # the newest state not yet drawn
        self.lock = threading.Lock()
        self.front_before = None                       # the app in front when the window was opened
        prefs.push_fn = self.push
        prefs.shell = shell

    # -- building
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
        win.setTitle_("OpenDive Settings")             # Window menu, Mission Control, VoiceOver: not drawn
        win.setTitleVisibility_(TITLE_HIDDEN)
        win.setTitlebarAppearsTransparent_(True)
        win.setMinSize_(AppKit.NSMakeSize(*MIN_SIZE))
        win.setDelegate_(self.delegate)
        try:
            win.setTabbingMode_(2)                     # NSWindowTabbingModeDisallowed: no "Show Tab Bar"
        except Exception:
            pass
        content = win.contentView()
        bounds = content.bounds()

        cfg = WebKit.WKWebViewConfiguration.alloc().init()
        ucc = WebKit.WKUserContentController.alloc().init()
        ucc.addScriptMessageHandler_name_(self.delegate, HANDLER)
        cfg.setUserContentController_(ucc)
        web = objc_classes()["WebView"].alloc().initWithFrame_configuration_(bounds, cfg)
        make_transparent(web, AppKit.NSColor.clearColor())   # no white flash before the page paints
        web.setNavigationDelegate_(self.delegate)
        web.setAutoresizingMask_(VIEW_W | VIEW_H)
        try:
            web.setAllowsMagnification_(False)
        except Exception:
            pass
        content.addSubview_(web)

        drag = C["Drag"].alloc().initWithFrame_(
            AppKit.NSMakeRect(0, bounds.size.height - DRAG_H, bounds.size.width, DRAG_H))
        drag.setAutoresizingMask_(VIEW_W | VIEW_MIN_Y)
        content.addSubview_(drag)

        url = NSURL.fileURLWithPath_(os.path.join(self.page_dir, "index.html"))
        web.loadFileURL_allowingReadAccessToURL_(url, NSURL.fileURLWithPath_isDirectory_(self.page_dir, True))
        self.page_mtime = page_mtime(self.page_dir)
        if not win.setFrameUsingName_(AUTOSAVE):
            win.center()
        win.setFrameAutosaveName_(AUTOSAVE)
        self.window, self.web, self.ucc = win, web, ucc

    # -- showing
    def show(self, pane: str | None = None) -> None:
        AppKit = getattr(self, "AppKit", None)
        if self.window is None:
            self.build()
            AppKit = self.AppKit
        if pane:
            self.prefs.command({"cmd": "pane", "pane": pane})
        if not self.window.isVisible():
            now = page_mtime(self.page_dir)
            if now > getattr(self, "page_mtime", now):  # the page's files changed on disk (an update): show the new page
                self.page_mtime = now
                _guard(self.web.reload)
            try:
                front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
                self.front_before = front if int(front.processIdentifier()) != os.getpid() else None
            except Exception:
                self.front_before = None
        app = AppKit.NSApplication.sharedApplication()
        app.activateIgnoringOtherApps_(True)          # an accessory app: its windows take keys only when active
        self.window.makeKeyAndOrderFront_(None)
        self.prefs.push()

    def is_open(self) -> bool:
        return bool(self.window is not None and self.window.isVisible())

    def close(self) -> None:
        if self.window is not None and self.window.isVisible():
            self.window.performClose_(None)

    def closed(self) -> None:
        """The window went away (its close button, Cmd-W or close()): the app that was in front gets the
        keyboard back, and a shortcut being recorded is let go."""
        _resume = getattr(self.shell, "pause_shortcuts", None)
        if _resume is not None:
            _resume(False)
        prev, self.front_before = self.front_before, None
        if prev is not None and not bool(prev.isTerminated()):
            try:
                prev.activateWithOptions_(0)
            except Exception:
                pass

    # -- the page
    def on_message(self, body) -> None:
        if isinstance(body, dict):
            self.prefs.command(body)

    def page_loaded(self) -> None:
        self.loaded = True
        self.prefs.push()

    def push(self, state: dict) -> None:
        """A new state for the page, from any thread."""
        with self.lock:
            self.pending = state
        if threading.current_thread() is threading.main_thread():
            self.flush()
        elif getattr(self, "delegate", None) is not None:
            self.delegate.performSelectorOnMainThread_withObject_waitUntilDone_("pushState:", None, False)

    def flush(self) -> None:
        with self.lock:
            state, self.pending = self.pending, None
        if state is None or self.web is None or not self.loaded:
            if state is not None:
                with self.lock:                        # drawn once the page has loaded (page_loaded pushes)
                    self.pending = self.pending or state
            return
        self.web.evaluateJavaScript_completionHandler_(update_js(state), None)

    def shutdown(self) -> None:
        if self.web is not None:
            try:
                self.ucc.removeScriptMessageHandlerForName_(HANDLER)
            except Exception:
                pass
        try:
            self.prefs.close()
        except Exception:
            pass
