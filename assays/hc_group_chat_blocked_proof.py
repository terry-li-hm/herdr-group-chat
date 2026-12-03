"""Offline proof that a persistent turn waits through a mid-turn dialog."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

ADAPTER = Path(__file__).resolve().parents[1] / "hc-group-chat"
# Same fixture prompt and answer as test_hc_group_chat.py, without importing pytest.
TOKEN = "e" * 32
BEGIN = f"HGCHAT_REPLY_BEGIN {TOKEN}"
END = f"HGCHAT_REPLY_END {TOKEN}"
PROMPT = f"Give me a short answer.\n{BEGIN}\n{END}"
ANSWER = f"{BEGIN}\nmy reply\n{END}"
MODEL = "model-f"
TIMEOUT_MS = 1050
NOTICE = "fable shows a dialog mid-turn; the room keeps waiting"


def load_adapter(path: Path):
    loader = SourceFileLoader("hc_group_chat", str(path.resolve()))
    spec = spec_from_loader(loader.name, loader)
    assert spec is not None
    adapter = module_from_spec(spec)
    sys.modules[spec.name] = adapter
    loader.exec_module(adapter)
    return adapter


def write_roster(scratch: Path) -> Path:
    common = {"cwd": str(scratch), "env": {}, "preflight": [], "timeout_ms": TIMEOUT_MS}
    path = scratch / "roster.json"
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
        json.dump(
            {
                "version": 1,
                "room": "gc-test",
                "synthesizer": "neon",
                "receipt": "Route checked locally",
                "seats": [
                    {
                        **common,
                        "handle": "fable",
                        "mode": "persistent",
                        "kind": "claude",
                        "argv": ["claude", "--session-id", "fixture", "first question"],
                        "session_file": str(scratch / "fable.jsonl"),
                        "expect_model": MODEL,
                    },
                    {
                        **common,
                        "handle": "neon",
                        "mode": "oneshot",
                        "kind": "command",
                        "argv": [sys.executable, "-c", "print('hello')"],
                        "preamble": "Standing brief",
                    },
                ],
            },
            stream,
        )
    return path


def run_scenario(adapter, roster, scratch: Path, scenario: str):
    fable = roster.seats[0]
    name = f"{roster.room}-{fable.handle}"
    terminal = {
        "address": "term:fable",
        "name": name,
        "cwd": fable.cwd,
        "state": "live",
        "status": "idle",
    }
    sends = polls = 0
    elapsed = 0.0

    def runner(argv, **_options):
        nonlocal sends
        if argv == ["hc-test", "send", name, PROMPT]:
            sends += 1
            terminal["status"] = "blocked"
            stdout = ""
        elif argv == ["hc-test", "ls", "--json"]:
            stdout = json.dumps({"terminals": [terminal]})
        else:
            raise AssertionError(f"unexpected fake hc command: {argv!r}")
        return subprocess.CompletedProcess(argv, 0, stdout, "")

    def sleep(seconds):
        nonlocal elapsed, polls
        elapsed += seconds
        polls += 1
        if scenario != "reply":
            return
        if polls == 2:
            terminal["status"] = "working"
        elif polls == 3:
            record = {
                "type": "assistant",
                "message": {"model": MODEL, "content": [{"type": "text", "text": ANSWER}]},
            }
            with fable.session_file.open("x", encoding="utf-8") as stream:
                stream.write(json.dumps(record) + "\n")
            terminal["status"] = "done"

    with adapter.Transcript(scratch / scenario, roster.room) as transcript:
        # Keep the proof's files in place: use inline prompts, not a turn store.
        client = adapter.HcClient(
            roster, transcript, runner=runner, clock=lambda: elapsed, sleep=sleep
        )
        try:
            outcome = client.turn("fable", PROMPT, timeout_ms=2000 if scenario == "reply" else None)
        except adapter.ChatError as error:
            outcome = error
        return outcome, transcript.read(), sends


def check_notice(scenario: str, rows) -> bool:
    notices = [(row["sender"], row["recipients"], row["kind"], row["body"]) for row in rows]
    expected = [("system", ["human"], "message", NOTICE)]
    if notices != expected:
        print(f"{scenario}: expected transcript {expected!r}, got {notices!r}")
        return False
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adapter", type=Path, default=ADAPTER)
    parser.add_argument("scratch", nargs="?", type=Path)
    args = parser.parse_args()
    if args.scratch is None:
        scratch = Path(tempfile.mkdtemp(prefix="hc-group-chat-blocked-proof-"))
    else:
        scratch = args.scratch.resolve()
        scratch.mkdir(mode=0o700, exist_ok=True)

    sys.dont_write_bytecode = True
    os.environ["HC_BIN"] = "hc-test"
    adapter = load_adapter(args.adapter)
    roster = adapter.load_roster(write_roster(scratch))

    # Run the timeout before the reply so the fake session is still empty.
    timed_out, timeout_rows, _ = run_scenario(adapter, roster, scratch, "timeout")
    outcome, rows, sends = run_scenario(adapter, roster, scratch, "reply")
    result = (
        f"status={outcome[0]} reply={outcome[1]}"
        if isinstance(outcome, tuple)
        else f"{type(outcome).__name__}: {outcome}"
    )
    print(f"reply: {result} notices={len(rows)} sends={sends}")
    reply_ok = outcome == ("done", "my reply") and sends == 1
    if not reply_ok:
        print("reply: expected status=done reply=my reply sends=1")
    reply_notice_ok = check_notice("reply", rows)

    result = (
        f"{type(timed_out).__name__}: {timed_out}"
        if isinstance(timed_out, adapter.ChatError)
        else f"unexpected return {timed_out!r}"
    )
    print(f"timeout: {result} notices={len(timeout_rows)}")
    expected = (
        f"fable turn timed out after {TIMEOUT_MS} ms; last seen blocked, needs Terry in its pane"
    )
    timeout_ok = isinstance(timed_out, adapter.ChatError) and str(timed_out) == expected
    if not timeout_ok:
        print(f"timeout: expected ChatError: {expected}")
    timeout_notice_ok = check_notice("timeout", timeout_rows)
    return 0 if reply_ok and reply_notice_ok and timeout_ok and timeout_notice_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
