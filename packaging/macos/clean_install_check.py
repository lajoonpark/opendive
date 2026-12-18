"""Check a clean install: download every model into an empty folder as the setup window does, then start
OpenDive offline up to its interface, with a stand-in for the Mac's accessibility reader and menu-bar UI.

Run it with the Python inside a built app to check exactly what ships:

    dist/OpenDive.app/Contents/Resources/python/bin/python3 -I packaging/macos/clean_install_check.py /tmp/od-clean

The folder (default: a new temporary one) gets the models and a fresh Hugging Face cache (HF_HOME inside it),
so nothing already on this computer is used. Needs a Hugging Face sign-in while the Kinglet weights are private.
Exit 0 when OpenDive reached its interface; prints every relative file it tried to read that was not there.
On a machine with no GPU: FASTCU_ALLOW_CPU=1 and `--device cpu --small-device cpu` after the folder.
--light (for CI runners, which have no GPU and 7 GB of memory): the 2B is not loaded; its adapter files are
checked as the full start checks them, and the base model must be in the cache. Everything else starts as usual.
Nothing is clicked, typed or shown on screen.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import types


def main(argv: list[str]) -> int:
    light = "--light" in argv
    argv = [a for a in argv if a != "--light"]
    home = os.path.abspath(argv[0]) if argv else tempfile.mkdtemp(prefix="opendive-clean-")
    extra = argv[1:]
    os.makedirs(home, exist_ok=True)
    os.environ["FASTCU_HOME"] = home
    if not os.environ.get("HF_TOKEN"):           # the sign-in lives in the usual cache, which is swapped below
        token = os.path.join(os.path.expanduser(os.environ.get("HF_HOME", "~/.cache/huggingface")), "token")
        if os.path.isfile(token):
            with open(token) as f:
                os.environ["HF_TOKEN"] = f.read().strip()
    os.environ["HF_HOME"] = os.path.join(home, "hf-cache")   # set before huggingface_hub is imported
    os.environ["OPENDIVE_APP"] = "1"
    os.chdir(home)

    from opendive import setup as S
    items = S.plan(home)
    progress = S.Progress(sum(S.size(i) for i in items))
    t = time.monotonic()
    S.fetch(items, progress)
    S.mark_ready(home, items)
    print(f"clean install: {S.gb(progress.total)} downloaded in {time.monotonic() - t:.0f} s into {home}", flush=True)

    os.environ["HF_HUB_OFFLINE"] = "1"            # from here on, everything must already be there
    missing: list[str] = []

    def hook(event, args):
        if event == "open" and isinstance(args[0], str) and not os.path.isabs(args[0]) and not os.path.exists(args[0]):
            missing.append(args[0])
    sys.addaudithook(hook)

    import fastcu.mac.ax as AX

    class Reader:                                  # trusted, and does nothing (no window is read)
        def __init__(self, *a, **k):
            pass

        def trusted(self):
            return True

        def prompt_trust(self):
            return True

        def __getattr__(self, name):
            from unittest import mock
            return mock.MagicMock(name=name)
    AX.MacReader = Reader
    reached = []
    ui = types.ModuleType("fastcu.ui.mac")
    ui.run = lambda engine, out, **k: reached.append(True) or 0
    sys.modules["fastcu.ui.mac"] = ui
    import fastcu.ui
    fastcu.ui.mac = ui

    if light:                                     # what the full start reads before loading the 2B
        from huggingface_hub import snapshot_download
        from fastcu.live import brain as B, pairs as PR
        pp = PR.pair(PR.DEFAULT_PAIR)
        B.check_whenbig_adapter(pp["adapter"], pp["small_ckpt"])
        base = next(i for i in items if i.key.startswith("base:"))
        snapshot_download(base.repo, revision=base.revision, local_files_only=True)
        print("clean install: 2B adapter files and base model present (--light: the 2B is not loaded)", flush=True)
        extra = ["--big", "none"] + extra

    from opendive.__main__ import run
    voice_file = os.path.join(home, "silence.wav")
    import numpy as np
    import soundfile as sf
    sf.write(voice_file, np.zeros(16000, dtype="float32"), 16000)
    code = run(["--voice-file", voice_file, "--no-trace"] + extra)
    gone = sorted({m for m in missing if not m.startswith("live_traces")})
    print(f"clean install: {'REACHED the interface' if reached else 'did NOT reach the interface'} "
          f"(exit {code}); missing files read: {gone or 'none'}", flush=True)
    return 0 if reached and code == 0 and not gone else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
