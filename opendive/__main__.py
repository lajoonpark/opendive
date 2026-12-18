"""`python -m opendive`: OpenDive with the microphone and the on-screen interface.

The same as `python -m fastcu.live --ui --voice`. Any other flag is passed through
(`python -m fastcu.live --help` lists them); `--no-voice` starts without the microphone (type with Control-Option-T).
"""
from __future__ import annotations

import sys

from fastcu.live.__main__ import main

HELP = """OpenDive: talk to your Mac, it acts while you're still talking.

  opendive                 the interface with the microphone (hold Control-Option to talk)
  opendive --no-voice      without the microphone (Control-Option-T to type a command)
  opendive --show-me       start in Show me: it points at what it would do and does nothing

The options below are the engine's (fastcu.live); most people never need them."""


def run(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    voice = "--no-voice" not in args
    args = [a for a in args if a != "--no-voice"]
    return main(["--ui"] + (["--voice"] if voice else []) + args, prog="opendive", description=HELP)


if __name__ == "__main__":
    sys.exit(run())
