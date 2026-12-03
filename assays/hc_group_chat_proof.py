"""Offline smoke proof: two fixed-response seats, one goal, and its minutes."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ADAPTER = Path(__file__).resolve().parents[1] / "hc-group-chat"
SEAT_A = "import sys\nsys.stdin.read()\nprint('AGREED proof-a')\n"
SEAT_B = """\
import sys

text = sys.stdin.read()
# The core currently introduces its minutes instructions with the second phrase.
if "Write minutes" in text or "asked for minutes of the room transcript" in text:
    print('''# Minutes

## Decisions
@proof-a and @proof-b agreed on the proof.

## Actions
| Action | Owner | Evidence |
| --- | --- | --- |

## Open questions

## Not agreed''')
else:
    print("AGREED proof-b")
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scratch", nargs="?", type=Path)
    args = parser.parse_args()
    if args.scratch is None:
        scratch = Path(tempfile.mkdtemp(prefix="hc-group-chat-proof-"))
    else:
        scratch = args.scratch.resolve()
        scratch.mkdir(parents=True, exist_ok=True, mode=0o700)
    state = scratch / "state"
    seats = []
    for handle, source in (("proof-a", SEAT_A), ("proof-b", SEAT_B)):
        script = scratch / f"{handle}.py"
        with script.open("x", encoding="utf-8") as stream:
            stream.write(source)
        seats.append(
            {
                "handle": handle,
                "mode": "oneshot",
                "kind": "command",
                "argv": [sys.executable, str(script)],
                "cwd": str(scratch),
                "env": {},
                "preamble": "This is an offline proof seat.",
                "preflight": [],
                "timeout_ms": 10_000,
            }
        )
    roster = scratch / "roster.json"
    with os.fdopen(os.open(roster, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump(
            {
                "version": 1,
                "room": "gc-proof",
                "synthesizer": "proof-b",
                "receipt": "Offline proof with two fixed-response seats",
                "seats": seats,
            },
            stream,
        )
    result = subprocess.run(  # noqa: S603 -- local checked-in adapter, no shell
        [
            sys.executable,
            str(ADAPTER),
            "--roster",
            str(roster),
            "--state-dir",
            str(state),
            "--once",
            "/goal @all Agree on the proof --rounds 2",
        ],
        stdout=subprocess.PIPE,
        text=True,
        check=False,
    )
    print(result.stdout, end="")
    print(f"exit code: {result.returncode}")
    print("history files:", ", ".join(sorted(path.name for path in state.glob("*.history.jsonl"))))
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
