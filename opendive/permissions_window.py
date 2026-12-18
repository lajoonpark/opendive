"""The "OpenDive needs two permissions" window, shown at start while a permission is missing.

One row per permission (opendive/permissions.py): what it is for in one line, and Allow… or Open Settings,
which becomes a green check once it is on. The window checks twice a second, comes back to the front when
a permission turns on, and closes by itself once everything is on: there is no Continue to press.
Quit (or closing the window) ends OpenDive.

`run(perms)` returns True when every permission is on, False when the person quit.
"""
from __future__ import annotations

import AppKit
import Foundation
import objc

from . import permissions as P
from .setup_window import X, _app_icon, _label

W = 572                      # wider than the setup window: each reason fits on one line
TW = W - X - 32

ROW_H = 58
BTN_W = 118


def _symbol(name: str, size: float = 20, color=None):
    img = AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, None)
    if img is None:
        return None
    cfg = AppKit.NSImageSymbolConfiguration.configurationWithPointSize_weight_(size, AppKit.NSFontWeightRegular)
    img = img.imageWithSymbolConfiguration_(cfg)
    v = AppKit.NSImageView.imageViewWithImage_(img)
    if color is not None:
        v.setContentTintColor_(color)
    return v


class OpenDivePermissionsTarget(Foundation.NSObject):
    def initWithOwner_(self, owner):
        self = objc.super(OpenDivePermissionsTarget, self).init()
        if self is None:
            return None
        self.owner = owner
        return self

    def tick_(self, _timer):
        self.owner.tick()

    def ask_(self, sender):
        self.owner.ask(int(sender.tag()))

    def quit_(self, _sender):
        self.owner.finish(False)

    def proceed_(self, _timer):
        self.owner.finish(True)

    def windowWillClose_(self, _note):
        self.owner.closed()


class _Row:
    def __init__(self, view, perm: P.Permission, index: int, target):
        self.perm = perm
        self.icon = _symbol(perm.symbol, 20, AppKit.NSColor.secondaryLabelColor())
        self.name = _label(perm.name, 13, AppKit.NSFontWeightSemibold)
        self.why = _label(perm.why, 12, color=AppKit.NSColor.secondaryLabelColor())
        self.why.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
        self.button = AppKit.NSButton.buttonWithTitle_target_action_("Allow…", target, "ask:")
        self.button.setTag_(index)
        self.check = _symbol("checkmark.circle.fill", 18, AppKit.NSColor.systemGreenColor())
        self.on = _label("On", 13, color=AppKit.NSColor.secondaryLabelColor())
        for v in (self.icon, self.name, self.why, self.button, self.check, self.on):
            if v is not None:
                view.addSubview_(v)
        self.state = None

    def place(self, height: float, top: float):
        """Lay the row out with its top `top` points under the window's top edge."""
        def at(v, x, t, w, h):
            if v is not None:
                v.setFrame_(Foundation.NSMakeRect(x, height - t - h, w, h))
        at(self.icon, X, top + 9, 24, 24)
        tx, tw = X + 34, TW - 34 - BTN_W - 10
        at(self.name, tx, top + 4, tw, 18)
        at(self.why, tx, top + 23, tw, 18)
        at(self.button, X + TW - BTN_W, top + 7, BTN_W, 28)
        at(self.check, X + TW - 52, top + 10, 22, 22)
        at(self.on, X + TW - 26, top + 11, 26, 18)

    def show(self, state: str, asked: bool):
        self.state = state
        on = state == P.GRANTED
        self.button.setHidden_(on)
        for v in (self.check, self.on):
            if v is not None:
                v.setHidden_(not on)
        if not on:
            first = state == P.ASK or (self.perm in (P.ACCESSIBILITY, P.SCREEN) and not asked)
            self.button.setTitle_("Allow…" if first else "Open Settings")


class PermissionsWindow:
    def __init__(self, perms: list[P.Permission], check=P.status, request=P.request):
        self.perms, self.check, self.request = perms, check, request
        self.target = OpenDivePermissionsTarget.alloc().initWithOwner_(self)
        self.timer = None
        self.asked: set[str] = set()
        self.result = False
        self.done = False
        self._build()
        self.tick()

    def _build(self):
        style = (AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskClosable
                 | AppKit.NSWindowStyleMaskFullSizeContentView)
        top, rows_h = 38, ROW_H * len(self.perms)
        self.height = round(top + 24 + 12 + rows_h + 16 + 28 + 18)
        win = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            Foundation.NSMakeRect(0, 0, W, self.height), style, AppKit.NSBackingStoreBuffered, False)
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
        h = self.height

        icon = AppKit.NSImageView.alloc().initWithFrame_(Foundation.NSMakeRect(28, h - 36 - 64, 64, 64))
        icon.setImage_(_app_icon())
        icon.setImageScaling_(AppKit.NSImageScaleProportionallyUpOrDown)
        view.addSubview_(icon)
        self.title = _label(P.title(len(self.perms)), 17, AppKit.NSFontWeightSemibold)
        self.title.setFrame_(Foundation.NSMakeRect(X, h - top - 24, TW, 24))
        view.addSubview_(self.title)

        y = top + 24 + 12
        self.rows = []
        for i, p in enumerate(self.perms):
            if i:                                         # a hairline between rows
                line = AppKit.NSBox.alloc().initWithFrame_(Foundation.NSMakeRect(X, h - y - 1, TW, 1))
                line.setBoxType_(AppKit.NSBoxSeparator)
                view.addSubview_(line)
            r = _Row(view, p, i, self.target)
            r.place(h, y + 8)
            self.rows.append(r)
            y += ROW_H
        self.quit_button = AppKit.NSButton.buttonWithTitle_target_action_("Quit", self.target, "quit:")
        self.quit_button.setFrame_(Foundation.NSMakeRect(W - 32 - 84, 18, 84, 28))
        view.addSubview_(self.quit_button)
        win.center()

    def show(self):
        AppKit.NSApp.activateIgnoringOtherApps_(True)
        self.window.makeKeyAndOrderFront_(None)
        self.timer = Foundation.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            0.5, self.target, "tick:", None, True)

    def tick(self):
        if self.done:
            return
        before = [r.state for r in self.rows]
        for r in self.rows:
            r.show(self.check(r.perm), r.perm.key in self.asked)
        missing = sum(r.state != P.GRANTED for r in self.rows)
        self.title.setStringValue_(P.title(missing))
        newly_on = any(b is not None and b != P.GRANTED and r.state == P.GRANTED for b, r in zip(before, self.rows))
        if newly_on and self.timer is not None:           # back from System Settings: show the check
            AppKit.NSApp.activateIgnoringOtherApps_(True)
            self.window.makeKeyAndOrderFront_(None)
        if missing == 0 and self.timer is not None:
            self.done = True
            # a moment to see every row checked, then on
            Foundation.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                0.8, self.target, "proceed:", None, False)

    def ask(self, index: int):
        p = self.rows[index].perm
        self.asked.add(p.key)
        self.request(p)
        self.tick()

    def closed(self):
        if not self.done:
            self.finish(False, close=False)

    def finish(self, ok: bool, close: bool = True):
        if self.timer is not None:
            self.timer.invalidate()
            self.timer = None
        self.result = ok
        self.done = True
        if close:
            self.window.orderOut_(None)
        app = AppKit.NSApp
        app.stop_(None)
        ev = AppKit.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
            AppKit.NSEventTypeApplicationDefined, Foundation.NSMakePoint(0, 0), 0, 0, 0, None, 0, 0, 0)
        app.postEvent_atStart_(ev, True)


def missing(perms: list[P.Permission], check=P.status) -> list[P.Permission]:
    return [p for p in perms if check(p) != P.GRANTED]


def run(perms: list[P.Permission]) -> bool:
    """Show the window while a permission in `perms` is missing. True once all are on, False on Quit."""
    if not missing(perms):
        return True
    app = AppKit.NSApplication.sharedApplication()
    w = PermissionsWindow(perms)
    w.show()
    app.run()
    return bool(w.result)


def snapshot(path: str, dark: bool = False, states=(P.DENIED, P.ASK)) -> None:
    """Draw the window into a PNG without putting anything on screen (previews), with made-up states."""
    AppKit.NSApplication.sharedApplication()
    perms = [P.ACCESSIBILITY, P.MICROPHONE][:len(states)]
    table = dict(zip((p.key for p in perms), states))
    w = PermissionsWindow(perms, check=lambda p: table[p.key], request=lambda p: None)
    name = AppKit.NSAppearanceNameDarkAqua if dark else AppKit.NSAppearanceNameAqua
    appearance = AppKit.NSAppearance.appearanceNamed_(name)
    w.window.setAppearance_(appearance)
    view = w.window.contentView()
    bg = AppKit.NSBox.alloc().initWithFrame_(view.bounds())
    bg.setBoxType_(AppKit.NSBoxCustom)
    bg.setBorderWidth_(0)
    bg.setFillColor_(AppKit.NSColor.windowBackgroundColor())
    view.addSubview_positioned_relativeTo_(bg, AppKit.NSWindowBelow, None)
    view.layoutSubtreeIfNeeded()
    rep = view.bitmapImageRepForCachingDisplayInRect_(view.bounds())

    def draw():
        view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), rep)
    if hasattr(appearance, "performAsCurrentDrawingAppearance_"):
        appearance.performAsCurrentDrawingAppearance_(draw)
    else:
        AppKit.NSAppearance.setCurrentAppearance_(appearance)
        draw()
    rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {}).writeToFile_atomically_(path, True)


if __name__ == "__main__":          # python -m opendive.permissions_window out-dir   (previews, nothing on screen)
    import os
    import sys
    out = sys.argv[1] if len(sys.argv) > 1 else "."
    os.makedirs(out, exist_ok=True)
    for tag, st in (("start", (P.DENIED, P.ASK)), ("half", (P.GRANTED, P.ASK)), ("done", (P.GRANTED, P.GRANTED))):
        for dark in (False, True):
            snapshot(os.path.join(out, f"permissions-{tag}-{'dark' if dark else 'light'}.png"), dark, st)
    print("wrote", out)
