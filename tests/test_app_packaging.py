"""OpenDive.app (packaging/macos): the app entry point, where it keeps its files, and the bundle's settings."""
import os
import plistlib
import re
import tomllib

import pytest

import opendive
from opendive import app as A
from fastcu.live import pairs as PR
from fastcu.live import weights as W
from fastcu.mac import permissions as P

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAC = os.path.join(REPO, "packaging", "macos")


def _config() -> dict[str, str]:
    """The defaults in packaging/macos/config.sh (`: "${NAME:=value}"` lines)."""
    with open(os.path.join(MAC, "config.sh")) as f:
        return dict(re.findall(r':\s*"\$\{(\w+):=([^}]*)\}"', f.read()))


def test_the_version_is_the_same_in_the_package_and_pyproject():
    with open(os.path.join(REPO, "pyproject.toml"), "rb") as f:
        assert tomllib.load(f)["project"]["version"] == opendive.__version__


def test_info_plist_is_valid_and_asks_for_what_opendive_uses():
    cfg = _config()
    with open(os.path.join(MAC, "Info.plist.in")) as f:
        text = f.read()
    assert set(re.findall(r"@(\w+)@", text)) == {"BUNDLE_ID", "VERSION", "BUILD", "MIN_MACOS"}   # what build.sh fills
    filled = (text.replace("@BUNDLE_ID@", cfg["OPENDIVE_BUNDLE_ID"]).replace("@VERSION@", opendive.__version__)
              .replace("@BUILD@", "7").replace("@MIN_MACOS@", cfg["OPENDIVE_MIN_MACOS"]))
    p = plistlib.loads(filled.encode())
    assert p["CFBundleExecutable"] == "OpenDive" and p["CFBundleIconFile"] == "OpenDive"   # MacOS/OpenDive, OpenDive.icns
    assert p["CFBundleIdentifier"] == "com.sahilmahendrakar.opendive"
    assert p["LSUIElement"] is True                    # a menu-bar app, like the interface's accessory policy
    assert p["NSMicrophoneUsageDescription"] and p["NSAppleEventsUsageDescription"]
    assert p["LSMinimumSystemVersion"] == "14.0"       # PyTorch's macOS wheels need macOS 14


def test_entitlements_allow_the_microphone_and_apple_events_and_no_sandbox():
    with open(os.path.join(MAC, "entitlements.plist"), "rb") as f:
        e = plistlib.load(f)
    assert e["com.apple.security.device.audio-input"] and e["com.apple.security.automation.apple-events"]
    assert "com.apple.security.app-sandbox" not in e   # Accessibility control of other apps needs no sandbox


def test_the_app_pins_every_requirement_and_leaves_the_test_tools_out():
    def names(path):
        with open(path) as f:
            return {re.split(r"[<>=!~\[ ;]", line.strip())[0].lower().replace("_", "-")
                    for line in f if line.strip() and not line.startswith(("#", "-"))}
    with open(os.path.join(MAC, "requirements-app.txt")) as f:
        pinned = {m.group(1).lower(): m.group(2) for m in re.finditer(r"^([\w.-]+)==(\S+)", f.read(), re.M)}
    wanted = names(os.path.join(REPO, "requirements.txt")) - {"pytest"}
    assert wanted <= set(pinned), wanted - set(pinned)
    assert "pytest" not in pinned and "anthropic" in pinned


def test_the_bundled_python_is_pinned_by_sha256():
    cfg = _config()
    assert re.fullmatch(r"[0-9a-f]{64}", cfg["PBS_SHA256"]) and re.fullmatch(r"3\.\d+\.\d+", cfg["PBS_PYTHON"])


def test_the_data_folder_and_log_default_to_the_mac_places_and_follow_the_environment(tmp_path):
    home = os.path.expanduser("~")
    assert A.data_dir({}) == os.path.join(home, "Library", "Application Support", "OpenDive")
    assert A.log_path({}) == os.path.join(home, "Library", "Logs", "OpenDive", "opendive.log")
    assert A.data_dir({"FASTCU_HOME": str(tmp_path)}) == str(tmp_path)
    assert A.log_path({"OPENDIVE_LOG": str(tmp_path / "x.log")}) == str(tmp_path / "x.log")


def test_prepare_points_the_weights_and_the_working_folder_at_the_data_folder(tmp_path, monkeypatch):
    monkeypatch.chdir(REPO)
    env = {"FASTCU_HOME": str(tmp_path / "data")}
    assert A.prepare(env) == str(tmp_path / "data")
    assert os.getcwd() == str(tmp_path / "data") and env["OPENDIVE_APP"] == "1"
    assert PR.data_root(env) == str(tmp_path / "data")


def test_weights_go_to_fastcu_home_when_it_is_set(tmp_path, monkeypatch):
    monkeypatch.delenv("FASTCU_HOME", raising=False)
    assert PR.data_root() == PR.ROOT                  # a clone of the repository: unchanged
    monkeypatch.setenv("FASTCU_HOME", str(tmp_path))
    rel = "runs/toy/best/model.pt"
    monkeypatch.setitem(PR.PAIRS, "toy", {"weights": {rel: "0" * 64}})
    assert W.status("toy") == {rel: "missing"}
    (tmp_path / "runs/toy/best").mkdir(parents=True)
    (tmp_path / rel).write_bytes(b"x")
    assert W.status("toy") == {rel: "different"}       # read from FASTCU_HOME, not from the repository


def test_the_log_keeps_its_last_lines_and_rotates(tmp_path):
    path = str(tmp_path / "logs" / "opendive.log")
    log = A.TailLog(path, keep=3)
    log.write("one\ntwo\n")
    log.write("three\nfour\nfi")
    assert log.tail() == ["two", "three", "four", "fi"]      # 3 whole lines + the unfinished one
    log.write("ve\n")
    assert log.tail() == ["three", "four", "five"]
    log.flush()
    assert open(path).read() == "one\ntwo\nthree\nfour\nfive\n"
    A.TailLog(path, max_bytes=10)                       # over the limit: the old log moves aside
    assert os.path.exists(path + ".1") and os.path.getsize(path) == 0


def test_why_not_started_names_the_known_causes():
    assert "hf auth login" in A.why_not_started(["weights: fetching x", "cannot fetch the models: 401"])
    assert "load the models" in A.why_not_started(["cannot load the models: boom"])
    assert "Accessibility" in A.why_not_started(["Accessibility permission is missing, so nothing was captured."])
    assert "microphone" in A.why_not_started(["voice: no input device"])
    wall = ["Traceback (most recent call last):", '  File "x.py", line 1', "FileNotFoundError: results/x.json"]
    assert A.why_not_started(wall) == A.why_not_started([]) == "Something went wrong while starting. Try opening it again."


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    monkeypatch.chdir(REPO)
    monkeypatch.setenv("FASTCU_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDIVE_LOG", str(tmp_path / "opendive.log"))
    monkeypatch.delenv("OPENDIVE_NO_DIALOGS", raising=False)
    alerts, starts = [], []
    monkeypatch.setattr(A, "alert", lambda title, text, critical=False, buttons=("OK",):
                        alerts.append((title, text, critical)) and 0)
    monkeypatch.setattr(A, "first_start", lambda home: starts.append(home) or True)
    monkeypatch.setattr(A, "permissions_ok", lambda args: True)
    return tmp_path, alerts, starts


def test_main_runs_opendive_with_the_arguments_and_says_why_it_stopped(app_env, monkeypatch):
    tmp_path, alerts, starts = app_env
    import opendive.__main__ as M
    seen = []

    def run(args):
        seen.append(args)
        print("cannot fetch the models: no sign-in", file=sys.stderr)
        return 2
    monkeypatch.setattr(M, "run", run)
    import sys
    monkeypatch.setattr(sys, "stdout", sys.stdout)                   # main() replaces both: put them back after
    monkeypatch.setattr(sys, "stderr", open(os.devnull, "w"))        # not a terminal: output goes to the log
    assert A.main(["-psn_0_42", "--no-voice"]) == 2
    assert seen == [["--no-voice"]]
    assert starts == [str(tmp_path / "data")]                        # the models are checked before the interface
    assert alerts[-1][0] == "OpenDive couldn't start" and "hf auth login" in alerts[-1][1] and alerts[-1][2]
    assert "cannot fetch the models" in open(tmp_path / "opendive.log").read()
    alerts.clear()
    monkeypatch.setattr(M, "run", lambda args: 0)
    assert A.main([]) == 0 and alerts == []                          # it started: no dialog
    monkeypatch.setattr(A, "first_start", lambda home: False)
    monkeypatch.setattr(M, "run", lambda args: pytest.fail("quit in the setup window: OpenDive must not start"))
    assert A.main([]) == 0
    monkeypatch.setattr(M, "run", lambda args: 3)
    monkeypatch.setenv("OPENDIVE_NO_DIALOGS", "1")
    assert A.main([]) == 3 and alerts == []                          # scripted check: no dialog, no setup window


def test_main_waits_for_permissions_and_starts_again_when_accessibility_is_off(app_env, monkeypatch):
    tmp_path, alerts, starts = app_env
    import sys
    import opendive.__main__ as M
    monkeypatch.setattr(sys, "stdout", sys.stdout)
    monkeypatch.setattr(sys, "stderr", open(os.devnull, "w"))
    asked = []
    monkeypatch.setattr(A, "permissions_ok", lambda args: asked.append(args) or False)
    monkeypatch.setattr(M, "run", lambda args: pytest.fail("quit in the permissions window: OpenDive must not start"))
    assert A.main([]) == 0 and starts == []                          # permissions come before the downloads
    runs = []

    def run(args):
        runs.append(args)
        if len(runs) == 1:                                           # switched off between the window and the start
            print("Accessibility permission is missing, so nothing was captured.", file=sys.stderr)
            return 2
        return 0
    monkeypatch.setattr(A, "permissions_ok", lambda args: True)
    monkeypatch.setattr(M, "run", run)
    assert A.main([]) == 0 and len(runs) == 2 and alerts == []       # the window again, then a second start


def test_permissions_asked_for_follow_the_voice_flags():
    from opendive import permissions as PP
    assert PP.needed([]) == [PP.ACCESSIBILITY, PP.MICROPHONE, PP.SCREEN]
    assert PP.needed(["--no-voice"]) == PP.needed(["--voice-file", "x.wav"]) == [PP.ACCESSIBILITY, PP.SCREEN]
    assert PP.title(2) == "OpenDive needs two permissions" and PP.title(1) == "OpenDive needs one permission"
    assert PP.ACCESSIBILITY.url.endswith("?Privacy_Accessibility") and PP.MICROPHONE.url.endswith("?Privacy_Microphone")
    assert PP.SCREEN.url.endswith("?Privacy_ScreenCapture")
    assert all(len(p.why) <= 48 for p in (PP.ACCESSIBILITY, PP.MICROPHONE, PP.SCREEN))   # one short line each


def test_permission_messages_name_opendive_inside_the_app():
    assert P.host_app({"OPENDIVE_APP": "1", "__CFBundleIdentifier": "com.sahilmahendrakar.opendive"}) == "OpenDive"
    assert "Who needs it:  OpenDive\n" in P.accessibility_help({"OPENDIVE_APP": "1"})
    assert P.host_app({"TERM_PROGRAM": "Apple_Terminal"}) == "Terminal"


def test_the_live_2b_model_code_ships_with_the_app():
    """The registry names modules by string, so an import-closure copy of the repo can miss them: the live pair's
    2B (d1-2b) must be importable, or Kinglet cannot load in the app or in a clone."""
    import importlib
    from fastcu.posttrain import model as PM
    from fastcu.live.brain import D1Which  # noqa: F401  (the live loader)
    mod, _, cls = PM.get_base("d1-2b").picker.partition(":")
    assert hasattr(importlib.import_module(mod), cls)


def test_help_prints_and_exits_without_windows_or_setup(app_env, monkeypatch, capsys):
    tmp_path, alerts, starts = app_env
    monkeypatch.setattr(A, "permissions_ok", lambda args: pytest.fail("--help must not show the permissions window"))
    with pytest.raises(SystemExit) as e:
        A.main(["--help"])
    assert e.value.code == 0 and starts == [] and alerts == []
    assert "OpenDive" in capsys.readouterr().out
    assert not os.path.exists(tmp_path / "data")                    # nothing written either


def test_every_objective_c_class_has_its_own_name():
    """Objective-C class names are global in the process: two windows defining `_Target` made the second fail to
    load in the app (12-16), and the start fell back to the old text error. PyObjC can't run here, so read the code."""
    import re
    names = []
    from pathlib import Path
    root = Path(REPO)
    for f in sorted((root / "opendive").glob("*.py")) + sorted((root / "fastcu").rglob("*.py")):
        names += re.findall(r"^class (\w+)\((?:Foundation|AppKit|objc)\.NS\w+\)", f.read_text(), re.M)
    assert len(names) == len(set(names)), sorted(n for n in names if names.count(n) > 1)
    assert "OpenDiveSetupTarget" in names and "OpenDivePermissionsTarget" in names


def test_the_menu_bar_shows_the_bird():
    """The menu-bar item uses OpenDive's bird (a template image), shipped next to the app icon."""
    from pathlib import Path
    root = Path(REPO)
    assert (root / "assets/icon/MenuBarIconTemplate.png").is_file() and (root / "assets/icon/MenuBarIconTemplate@2x.png").is_file()
    assert "MenuBarIconTemplate" in (root / "packaging/macos/build.sh").read_text()
    assert "MenuBarIconTemplate.png" in (root / "fastcu/ui/mac.py").read_text()


def test_onboarding_window_pure_parts():
    """The first-run onboarding (fastcu/ui/mac_onboarding.py): keycaps from the hold setting, only the events its
    Try it step follows, its own Objective-C class name, and its page files are there."""
    from fastcu.ui import mac_onboarding as O
    assert O.key_names("ctrl-opt") == (["⌃", "⌥"], ["control", "option"])
    assert O.key_names("cmd+shift") == (["⌘", "⇧"], ["command", "shift"])
    assert O.forwarded({"type": "word", "i": 1, "text": "calculator", "t": 2.0}) == {"type": "word", "i": 1, "text": "calculator"}
    assert O.forwarded({"type": "result", "status": "done", "label": "Opened Calculator", "why": ""}) == \
        {"type": "result", "status": "done", "label": "Opened Calculator"}
    assert O.forwarded({"type": "level", "level": 0.3}) is None
    assert "window.onboarding.event(" in O.event_js({"type": "keys", "down": True})
    src = open(O.__file__).read()
    assert "class OpenDiveOnboardingDelegate(" in src
    for f in ("index.html", "onboarding.css", "onboarding.js"):
        assert os.path.isfile(os.path.join(O.PAGE_DIR, f))
    js = open(os.path.join(O.PAGE_DIR, "onboarding.js")).read()
    assert "messageHandlers.onboarding" in js and '"done"' in js


def test_first_run_opens_the_onboarding_not_the_settings_welcome():
    import fastcu.ui.mac as M
    src = open(M.__file__).read()
    assert "_guard(self.shell.open_onboarding)" in src and "def open_onboarding(self)" in src
    assert "applicationShouldHandleReopen_hasVisibleWindows_" in src     # opening the app again: Settings


def test_the_onboarding_resumes_where_a_restart_left_it(tmp_path):
    """Owner, 12-18: turning on Screen Recording quits and reopens OpenDive; the welcome picks up there."""
    from fastcu import settings as ST
    from fastcu.ui import mac_onboarding as O

    class Prefs:
        path, env = str(tmp_path / "settings.toml"), {}

        def settings(self):
            return ST.load(self.path, env=self.env)

        def command(self, c):
            if c.get("cmd") == "welcomed":
                ST.set_values({"ui.welcomed": True}, self.path, self.env)

    w = O.OnboardingWindow(None, Prefs())
    assert w.step == 0 and w.first_run
    w.on_message({"cmd": "step", "step": 1})
    again = O.OnboardingWindow(None, Prefs())
    assert again.step == 1                              # reopened: the ⌃⌥Space step
    again.mark_seen()
    assert O.OnboardingWindow(None, Prefs()).step == 0  # Show Welcome later starts at the beginning


def test_the_onboarding_ends_with_add_your_people(tmp_path):
    """Owner, 12-18: the last step suggests importing contacts; a restart on it resumes there."""
    from fastcu import contacts as CT
    from fastcu import settings as ST
    from fastcu.ui import mac_onboarding as O
    assert O.LAST == 3 and ST.SCHEMA["ui.onboarding_step"][2] == (0, 3)
    js = open(os.path.join(O.PAGE_DIR, "onboarding.js")).read()
    assert "[tryIt, tryIt, lives, people][S.step]" in js and "[0, 1, 2, 3].map" in js
    assert "Add your contacts" in js and "Import Contacts" in js and '"privacy"' in js

    class Prefs:
        path, env = str(tmp_path / "settings.toml"), {}
        result = 128

        def settings(self):
            return ST.load(self.path, env=self.env)

        def import_contacts(self):
            if isinstance(self.result, Exception):
                raise self.result
            return self.result

    p = Prefs()
    w = O.OnboardingWindow(None, p)
    w.on_message({"cmd": "step", "step": 3})
    assert O.OnboardingWindow(None, Prefs()).step == 3
    sent = []
    w._js = sent.append
    w.import_contacts(run_async=lambda fn: fn())
    assert w.contacts == {"busy": False, "added": 128} and '"added": 128' in sent[-1]
    p.result = CT.ContactsError("OpenDive isn't allowed to read Contacts.", denied=True)
    w.import_contacts(run_async=lambda fn: fn())
    assert w.contacts["denied"] is True and "isn't allowed" in w.contacts["error"]
