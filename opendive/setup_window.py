"""The "Setting up OpenDive" window: OpenDive.app's first start downloads the models (opendive/setup.py) here.

A small native window (AppKit through PyObjC) with the app icon, what is downloading, a progress bar and
"1.4 of 4.2 GB · 3 min left". The downloads run on a worker thread; the window's timer reads the
progress four times a second. On an error the window says what went wrong in plain words and offers
Try Again. Closing the window or Quit ends OpenDive.

`run(items, home)` returns True when everything is in place (the interface starts next), False to quit.
OPENDIVE_SETUP_DEMO=1 shows the window with simulated progress and downloads nothing (for screenshots).
"""
from __future__ import annotations

import os
import threading
import time

import AppKit
import Foundation
import objc

from . import setup as S

W = 520                      # content width; the height follows the text (see _layout)
X = 112                      # text column, right of the icon
TW = W - X - 32              # text width
TITLE = "Setting up OpenDive"
CHECKING = "Checking…"


def _label(text: str, size: float, weight=None, color=None, mono: bool = False, wrap: bool = False):
    f = (AppKit.NSTextField.wrappingLabelWithString_(text) if wrap else AppKit.NSTextField.labelWithString_(text))
    if mono:
        font = AppKit.NSFont.monospacedDigitSystemFontOfSize_weight_(size, AppKit.NSFontWeightRegular)
    else:
        font = AppKit.NSFont.systemFontOfSize_weight_(size, weight if weight is not None else AppKit.NSFontWeightRegular)
    f.setFont_(font)
    if color is not None:
        f.setTextColor_(color)
    f.setSelectable_(False)
    return f


def _app_icon():
    """OpenDive's icon: the app's own inside OpenDive.app; for previews run by a bare Python, the .icns
    found next to the code (the app bundle's Resources, or assets/icon in a checkout)."""
    bundle = AppKit.NSBundle.mainBundle()
    if bundle.objectForInfoDictionaryKey_("CFBundleIconFile"):
        return AppKit.NSApp.applicationIconImage()
    import sys
    from pathlib import Path
    here = Path(__file__).resolve()
    for p in (here.parents[2] / "OpenDive.icns",                        # Contents/Resources/app/opendive
              Path(sys.executable).resolve().parents[2] / "OpenDive.icns",  # Contents/Resources/python/bin
              here.parents[1] / "assets" / "icon" / "OpenDive.icns"):   # a checkout
        if p.is_file():
            img = AppKit.NSImage.alloc().initWithContentsOfFile_(str(p))
            if img is not None:
                return img
    return AppKit.NSApp.applicationIconImage()


class OpenDiveSetupTarget(Foundation.NSObject):
    # Objective-C class names are global in the process: each window needs its own (not "_Target" twice)
    """The Objective-C side: the timer, the buttons and the window delegate call into the Python owner."""

    def initWithOwner_(self, owner):
        self = objc.super(OpenDiveSetupTarget, self).init()
        if self is None:
            return None
        self.owner = owner
        return self

    def tick_(self, _timer):
        self.owner.tick()

    def retry_(self, _sender):
        self.owner.retry()

    def quit_(self, _sender):
        self.owner.finish(False)

    def windowWillClose_(self, _note):
        self.owner.closed()


class SetupWindow:
    def __init__(self, items, home):
        self.target = OpenDiveSetupTarget.alloc().initWithOwner_(self)
        self.timer = None
        self.items, self.home = items, home
        self.demo = bool(os.environ.get("OPENDIVE_SETUP_DEMO"))
        self.progress = None
        self.error = None
        self.done = False
        self.result = False
        self.sizing = True
        self._build()

    # ------------------------------------------------------------------ window

    def _build(self):
        style = (AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskClosable
                 | AppKit.NSWindowStyleMaskFullSizeContentView)
        win = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            Foundation.NSMakeRect(0, 0, W, 200), style, AppKit.NSBackingStoreBuffered, False)
        win.setTitle_("OpenDive")
        win.setTitlebarAppearsTransparent_(True)
        win.setTitleVisibility_(AppKit.NSWindowTitleHidden)
        win.setMovableByWindowBackground_(True)
        win.setReleasedWhenClosed_(False)
        win.setDelegate_(self.target)
        for b in (AppKit.NSWindowMiniaturizeButton, AppKit.NSWindowZoomButton):
            btn = win.standardWindowButton_(b)
            if btn is not None:
                btn.setHidden_(True)
        view = win.contentView()
        self.window = win

        self.icon = AppKit.NSImageView.alloc().initWithFrame_(Foundation.NSMakeRect(28, 0, 64, 64))
        self.icon.setImage_(_app_icon())
        self.icon.setImageScaling_(AppKit.NSImageScaleProportionallyUpOrDown)
        self.title = _label(TITLE, 17, AppKit.NSFontWeightSemibold)
        self.body = _label("", 13, color=AppKit.NSColor.secondaryLabelColor(), wrap=True)   # errors only
        self.body.setHidden_(True)
        self.body.setMaximumNumberOfLines_(8)
        self.body.cell().setTruncatesLastVisibleLine_(True)   # wraps; only a 9th line would be cut
        self.bar = AppKit.NSProgressIndicator.alloc().initWithFrame_(Foundation.NSMakeRect(X, 0, TW, 12))
        self.bar.setStyle_(AppKit.NSProgressIndicatorStyleBar)
        self.bar.setIndeterminate_(True)
        self.bar.setMinValue_(0.0)
        self.bar.setMaxValue_(1.0)
        self.bar.startAnimation_(None)
        # what is downloading, just above the bar (owner 12-18); "1.4 of 4.2 GB · 3 min left" under it, on the right
        self.detail = _label(CHECKING, 13, color=AppKit.NSColor.labelColor())
        self.detail.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
        self.amount = _label("", 12, color=AppKit.NSColor.secondaryLabelColor(), mono=True)
        self.amount.setAlignment_(AppKit.NSTextAlignmentRight)

        self.quit_button = AppKit.NSButton.buttonWithTitle_target_action_("Quit", self.target, "quit:")
        self.retry_button = AppKit.NSButton.buttonWithTitle_target_action_("Try Again", self.target, "retry:")
        self.retry_button.setKeyEquivalent_("\r")
        self.retry_button.setHidden_(True)
        for v in (self.icon, self.title, self.body, self.bar, self.detail, self.amount,
                  self.quit_button, self.retry_button):
            view.addSubview_(v)
        self._height = None
        self._layout()
        win.center()

    def _layout(self):
        """Place everything from the top down, the body as tall as its text, and fit the window to it
        (the body is shown only for an error)."""
        top = 38                                         # under the transparent title bar
        rows = [(self.title, X, top, TW, 24)]
        y = top + 24
        if not self.body.isHidden():
            body_h = self.body.cell().cellSizeForBounds_(Foundation.NSMakeRect(0, 0, TW, 10_000)).height
            y += 6
            rows.append((self.body, X, y, TW, body_h))
            y += body_h
        if not self.bar.isHidden():
            y += 10
            rows.append((self.detail, X, y, TW, 18))
            y += 18 + 4
            rows.append((self.bar, X, y, TW, 12))
            y += 12 + 4
            rows.append((self.amount, X, y, TW, 18))
            y += 18
        y = max(y, 36 + 64)                              # never shorter than the icon
        height = round(y + 20 + 28 + 18)                 # gap, buttons, bottom margin
        for v, x, t, w, h in rows:
            v.setFrame_(Foundation.NSMakeRect(x, height - t - h, w, h))
        self.icon.setFrame_(Foundation.NSMakeRect(28, height - 36 - 64, 64, 64))
        self.quit_button.setFrame_(Foundation.NSMakeRect(W - 32 - 84, 18, 84, 28))
        self.retry_button.setFrame_(Foundation.NSMakeRect(W - 32 - 84 - 12 - 100, 18, 100, 28))
        if height != self._height:
            self._height = height
            win = self.window
            old = win.frame()
            new = win.frameRectForContentRect_(Foundation.NSMakeRect(0, 0, W, height))
            new.origin.x = old.origin.x
            new.origin.y = old.origin.y + old.size.height - new.size.height   # keep the top edge where it is
            win.setFrame_display_animate_(new, True, win.isVisible())

    def show(self):
        AppKit.NSApp.activateIgnoringOtherApps_(True)
        self.window.makeKeyAndOrderFront_(None)
        self.timer = Foundation.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            0.25, self.target, "tick:", None, True)
        self._start_worker()

    # ------------------------------------------------------------------ work

    def _start_worker(self):
        self.error, self.sizing, self.progress = None, True, None
        threading.Thread(target=self._work, daemon=True, name="opendive-setup").start()

    def _work(self):
        current = None
        try:
            if self.demo:
                self.progress = S.Progress(4_200_000_000)
                self.sizing = False
                for label, n in (("Computer-use model 1/3", 60e6), ("Computer-use model 2/3", 4.0e9),
                                 ("Computer-use model 3/3", 92e6), ("Speech model", 18e6)):
                    self.progress.begin(label, int(n))
                    for _ in range(40):
                        time.sleep(0.15)
                        self.progress.add(int(n / 40))
                    self.progress.finish_item()
                self.done = True
                return
            total = 0
            for item in self.items:
                current = item
                total += S.size(item)
            current = None
            self.progress = S.Progress(total)
            self.sizing = False
            S.fetch(self.items, self.progress)
            S.mark_ready(self.home, self.items)
            self.done = True
        except Exception as e:  # noqa: BLE001  (shown in the window in plain words; the log has the rest)
            import traceback
            traceback.print_exc()
            label = self.progress.label if self.progress else ""
            item = current or next((i for i in self.items if i.label == label), None)
            self.error = S.friendly_error(e, item)

    def tick(self):
        if self.error:
            self.title.setStringValue_("Setup didn't finish")
            self.body.setStringValue_(self.error)
            self.body.setHidden_(False)
            self.bar.setHidden_(True)
            self.detail.setStringValue_("")
            self.amount.setStringValue_("")
            self.retry_button.setHidden_(False)
            self._layout()
            return
        if self.done:
            self.bar.setIndeterminate_(False)
            self.bar.setDoubleValue_(1.0)
            self.title.setStringValue_("Ready")
            self.detail.setStringValue_("")
            self.amount.setStringValue_("")
            self._layout()
            self.finish(True)
            return
        if self.sizing or self.progress is None:
            return
        done, total = self.progress.snapshot()
        if total:
            self.bar.setIndeterminate_(False)
            self.bar.setDoubleValue_(done / total)
            self.title.setStringValue_(TITLE)                                # the title stays put
            self.detail.setStringValue_(S.installing(self.progress.label))  # above the bar; the amount under it
            self.amount.setStringValue_(S.eta_text(done, total, time.monotonic() - self.progress.started))
        self._layout()

    def retry(self):
        self.retry_button.setHidden_(True)
        self.bar.setHidden_(False)
        self.bar.setIndeterminate_(True)
        self.bar.startAnimation_(None)
        self.title.setStringValue_(TITLE)
        self.body.setStringValue_("")
        self.body.setHidden_(True)
        self.detail.setStringValue_(CHECKING)
        self.amount.setStringValue_("")
        self._layout()
        self._start_worker()

    def closed(self):
        if not self.done:
            self.finish(False, close=False)

    def finish(self, ok: bool, close: bool = True):
        if self.timer is not None:
            self.timer.invalidate()
            self.timer = None
        self.result = ok
        if close:
            self.window.orderOut_(None)
        app = AppKit.NSApp
        app.stop_(None)
        # stop: takes effect after the next event: post one so run() returns now
        ev = AppKit.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
            AppKit.NSEventTypeApplicationDefined, Foundation.NSMakePoint(0, 0), 0, 0, 0, None, 0, 0, 0)
        app.postEvent_atStart_(ev, True)


def run(items, home) -> bool:
    """Show the window until the models are in place (True) or the person quits (False)."""
    app = AppKit.NSApplication.sharedApplication()
    w = SetupWindow(items, home)
    w.show()
    app.run()
    return bool(w.result)


def snapshot(path: str, dark: bool = False, state: str = "progress") -> None:
    """Draw the window's content into a PNG without putting anything on screen (for previews and checks).
    state: "progress" (1.4 of 4.2 GB), "checking" or "error"."""
    AppKit.NSApplication.sharedApplication()
    w = SetupWindow([], os.path.expanduser("~"))
    name = AppKit.NSAppearanceNameDarkAqua if dark else AppKit.NSAppearanceNameAqua
    w.window.setAppearance_(AppKit.NSAppearance.appearanceNamed_(name))
    if state == "progress":
        w.sizing = False
        w.progress = S.Progress(4_200_000_000)
        w.progress.started = time.monotonic() - 90
        w.progress.begin("Computer-use model 2/3", 4_000_000_000)
        w.progress.add(1_340_000_000)
        w.progress._done_items = 60_000_000
    elif state == "error":
        w.error = S.friendly_error(OSError("Connection reset by peer"),
                                   S.Item("b", "Computer-use model 2/3", "o/b"))
    w.tick()
    view = w.window.contentView()
    # an off-screen window draws no background of its own: put the window colour behind the content
    bg = AppKit.NSBox.alloc().initWithFrame_(view.bounds())
    bg.setBoxType_(AppKit.NSBoxCustom)
    bg.setBorderWidth_(0)
    bg.setFillColor_(AppKit.NSColor.windowBackgroundColor())
    view.addSubview_positioned_relativeTo_(bg, AppKit.NSWindowBelow, None)
    view.layoutSubtreeIfNeeded()
    rep = view.bitmapImageRepForCachingDisplayInRect_(view.bounds())

    def draw():
        view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), rep)
    appearance = AppKit.NSAppearance.appearanceNamed_(name)
    if hasattr(appearance, "performAsCurrentDrawingAppearance_"):
        appearance.performAsCurrentDrawingAppearance_(draw)   # dynamic colours resolve for this appearance
    else:
        AppKit.NSAppearance.setCurrentAppearance_(appearance)
        draw()
    data = rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {})
    data.writeToFile_atomically_(path, True)


if __name__ == "__main__":          # python -m opendive.setup_window out-dir   (previews, nothing on screen)
    import sys
    out = sys.argv[1] if len(sys.argv) > 1 else "."
    os.makedirs(out, exist_ok=True)
    for st in ("progress", "error"):
        for dark in (False, True):
            snapshot(os.path.join(out, f"setup-{st}-{'dark' if dark else 'light'}.png"), dark, st)
    print("wrote", out)
