"""The macOS permissions OpenDive.app asks for on its first start, and how to check and ask for each.

Accessibility (to click and type) and Screen Recording (to see the screen: owner, 12-17, "this should be in
onboarding") are always needed; the microphone only when OpenDive listens (not with --no-voice or --voice-file).
opendive/permissions_window.py shows the ones that are missing and goes on by itself once they are on.
Automation is not asked for here: macOS asks the first time OpenDive drives an app.
Screen Recording takes effect when OpenDive starts again: macOS offers "Quit & Reopen" right after the switch.

The checks never show a macOS prompt; `request` does (or opens System Settings at the right pane).
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass

GRANTED, ASK, DENIED = "granted", "ask", "denied"
SETTINGS = "x-apple.systempreferences:com.apple.preference.security?"


@dataclass(frozen=True)
class Permission:
    key: str
    name: str
    why: str
    symbol: str          # SF Symbol for the row
    pane: str            # System Settings > Privacy & Security pane

    @property
    def url(self) -> str:
        return SETTINGS + self.pane


ACCESSIBILITY = Permission("accessibility", "Accessibility", "So it can click and type for you.",
                           "accessibility", "Privacy_Accessibility")
MICROPHONE = Permission("microphone", "Microphone", "So it can hear you.",
                        "mic.fill", "Privacy_Microphone")

SCREEN = Permission("screen", "Screen Recording", "So it can see your screen.",
                    "rectangle.dashed", "Privacy_ScreenCapture")


def uses_voice(args: list[str]) -> bool:
    return "--no-voice" not in args and not any(a == "--voice-file" or a.startswith("--voice-file=") for a in args)


def needed(args: list[str]) -> list[Permission]:
    # Screen Recording last: turning it on makes macOS quit and reopen OpenDive, so that happens at the end
    return [ACCESSIBILITY] + ([MICROPHONE] if uses_voice(args) else []) + [SCREEN]


def title(missing: int) -> str:
    return {0: "You're all set", 1: "OpenDive needs one permission", 2: "OpenDive needs two permissions"}.get(
        missing, "OpenDive needs three permissions")


# ------------------------------------------------------------------ macOS

def status(p: Permission) -> str:
    """GRANTED, ASK (macOS has not asked yet: its own prompt can) or DENIED (only System Settings can change it).
    Accessibility has no ASK: it is always switched on in System Settings."""
    try:
        if p is ACCESSIBILITY:
            import ApplicationServices as AS  # noqa: PLC0415
            return GRANTED if AS.AXIsProcessTrusted() else DENIED
        if p is SCREEN:
            import Quartz  # noqa: PLC0415
            return GRANTED if Quartz.CGPreflightScreenCaptureAccess() else DENIED
        if p is MICROPHONE:
            import AVFoundation as AV  # noqa: PLC0415
            s = AV.AVCaptureDevice.authorizationStatusForMediaType_(AV.AVMediaTypeAudio)
            return {AV.AVAuthorizationStatusAuthorized: GRANTED,
                    AV.AVAuthorizationStatusNotDetermined: ASK}.get(s, DENIED)
    except Exception:  # noqa: BLE001  (no PyObjC framework: let OpenDive find out at start, as before)
        return GRANTED
    return GRANTED


_prompted: set[str] = set()


def request(p: Permission, done=lambda granted: None) -> None:
    """Ask for `p` the way macOS allows it now.
    Accessibility: the first time, macOS's own dialog (it also puts OpenDive in the list, so only the
    switch is left to turn on); after that System Settings at the Accessibility pane.
    Microphone: macOS's prompt while it has not asked yet, else System Settings at the Microphone pane.
    Screen Recording: macOS's dialog the first time, then System Settings at the Screen Recording pane."""
    st = status(p)
    if st == GRANTED:
        done(True)
        return
    if p is ACCESSIBILITY and p.key not in _prompted:
        _prompted.add(p.key)
        try:
            import ApplicationServices as AS  # noqa: PLC0415
            AS.AXIsProcessTrustedWithOptions({AS.kAXTrustedCheckOptionPrompt: True})
            return
        except Exception:  # noqa: BLE001
            pass
    if p is SCREEN and p.key not in _prompted:
        _prompted.add(p.key)
        try:
            import Quartz  # noqa: PLC0415
            Quartz.CGRequestScreenCaptureAccess()       # macOS's own dialog the first time (it lists OpenDive)
            return
        except Exception:  # noqa: BLE001
            pass
    if p is MICROPHONE and st == ASK:
        try:
            import AVFoundation as AV  # noqa: PLC0415
            AV.AVCaptureDevice.requestAccessForMediaType_completionHandler_(AV.AVMediaTypeAudio,
                                                                            lambda ok: done(bool(ok)))
            return
        except Exception:  # noqa: BLE001
            pass
    open_settings(p)


def open_settings(p: Permission) -> None:
    subprocess.run(["/usr/bin/open", p.url], check=False)
