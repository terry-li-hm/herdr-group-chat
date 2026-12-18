from __future__ import annotations

import base64
import json
import sys
import threading
import time
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, filename: str):
    loader = SourceFileLoader(name, str(ROOT / filename))
    spec = spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = module_from_spec(spec)
    sys.modules[spec.name] = mod
    loader.exec_module(mod)
    return mod


herdr_status = _load("herdr_status", "herdr_status.py")
core = _load("herdr_group_chat_status_test_core", "herdr-group-chat")
hc_adapter = _load("hc_group_chat_status_test_adapter", "hc-group-chat")


def _parse_osc7501(sequence: str) -> dict[str, str]:
    assert sequence.startswith("\x1b]7501;")
    assert sequence.endswith("\x1b\\")
    payload = sequence[len("\x1b]7501;") : -len("\x1b\\")]
    parsed = dict(part.split("=", 1) for part in payload.split(":"))
    for key in ("title", "msg"):
        if key in parsed:
            parsed[key] = base64.b64decode(parsed[key]).decode("utf-8")
    return parsed


def test_sanitize_osc_text_strips_controls_and_caps_length() -> None:
    raw = "Advice:\x1b[31m @astra\nworking\t:\x07done\x9b"
    cleaned = herdr_status.sanitize_osc_text(raw)
    assert cleaned == "Advice: [31m @astra working : done"
    assert all(
        ord(ch) >= 0x20 and ord(ch) != 0x7F and not (0x80 <= ord(ch) <= 0x9F) for ch in cleaned
    )

    capped = herdr_status.sanitize_osc_text("x" * 300, max_chars=20)
    assert len(capped) == 20
    assert capped.endswith("…")


def test_format_osc7501_builds_base64_root_records_and_clear() -> None:
    seq = herdr_status.format_osc7501(
        "working",
        app="herdr-group-chat",
        title="adv-room",
        msg="Advice: @astra working · @opus done",
    )
    assert _parse_osc7501(seq) == {
        "state": "working",
        "app": "herdr-group-chat",
        "title": "adv-room",
        "msg": "Advice: @astra working · @opus done",
    }
    assert herdr_status.format_osc7501("clear") == "\x1b]7501;state=clear\x1b\\"


def test_format_osc7501_rejects_unknown_state() -> None:
    with pytest.raises(ValueError, match="unsupported OSC 7501 state"):
        herdr_status.format_osc7501("bogus")


def test_reporter_deduplicates_and_tracks_working_to_done_and_error() -> None:
    emitted: list[str] = []
    reporter = herdr_status.HerdrStatusReporter(room="adv-1", emit=emitted.append)

    reporter.sync(False, msg="Ready.")
    reporter.sync(False, msg="Ready.")
    assert len(emitted) == 1
    assert _parse_osc7501(emitted[0])["state"] == "idle"

    reporter.sync(True, msg="Advice: @astra working")
    reporter.sync(True, msg="Advice: @astra working")
    reporter.sync(True, msg="Advice: @astra done · @opus working")
    assert len(emitted) == 3
    assert _parse_osc7501(emitted[1])["state"] == "working"
    assert _parse_osc7501(emitted[2])["msg"] == "Advice: @astra done · @opus working"

    reporter.sync(False, failed=False, msg="Advice complete.")
    assert _parse_osc7501(emitted[-1]) == {
        "state": "done",
        "app": "herdr-group-chat",
        "title": "adv-1",
        "msg": "Advice complete.",
    }

    reporter.sync(True, msg="Delivery: @opus working")
    reporter.sync(False, failed=True, msg="Delivery failed: timeout")
    assert _parse_osc7501(emitted[-1]) == {
        "state": "error",
        "app": "herdr-group-chat",
        "title": "adv-1",
        "msg": "Delivery failed: timeout",
    }

    reporter.clear()
    reporter.clear()
    assert emitted[-1] == "\x1b]7501;state=clear\x1b\\"


def test_reporter_disabled_emits_nothing() -> None:
    emitted: list[str] = []
    reporter = herdr_status.HerdrStatusReporter(room="adv-off", emit=emitted.append, enabled=False)
    reporter.report("working", msg="Launching")
    reporter.sync(True, msg="Busy")
    reporter.sync(False, msg="Done")
    reporter.clear()
    assert emitted == []


def test_run_tui_emits_osc7501_lifecycle_for_delivery_and_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    emitted: list[str] = []
    monkeypatch.setattr(
        core, "emit_terminal_sequence", lambda sequence, **_kwargs: emitted.append(sequence)
    )
    monkeypatch.setattr(core.curses, "curs_set", lambda _visibility: None)
    monkeypatch.setattr(core, "draw_tui", lambda *_args, **_kwargs: 0)

    started = threading.Event()
    release = threading.Event()

    class SlowClient:
        def live_targets(self) -> set[str]:
            return {"astra"}

        def states(self) -> dict[str, str]:
            return {"astra": "idle"}

        def turn(
            self,
            target: str,
            prompt: str,
            timeout_ms: int | None = None,
            cancel_event: threading.Event | None = None,
            agent_label: str | None = None,
        ) -> tuple[str, str]:
            del target, prompt, timeout_ms, cancel_event, agent_label
            started.set()
            release.wait(2.0)
            return "done", "All good."

    transcript = core.Transcript(tmp_path, "adv-tui")
    with transcript:
        chat = core.GroupChat(
            transcript,
            {"astra": "astra"},
            SlowClient(),
            synthesizer="astra",
            host_label="herdr-core",
        )
        reporter = herdr_status.HerdrStatusReporter(
            room="adv-tui", emit=core.emit_terminal_sequence
        )

        class ScriptedScreen:
            def __init__(self) -> None:
                self.phase = 0
                self.keys = list("@astra hi\n")

            def keypad(self, _flag: bool) -> None:
                pass

            def timeout(self, _ms: int) -> None:
                pass

            def getmaxyx(self) -> tuple[int, int]:
                return (24, 80)

            def get_wch(self) -> object:
                if self.keys:
                    return self.keys.pop(0)
                if self.phase == 0:
                    started.wait(2.0)
                    self.phase = 1
                    raise core.curses.error()
                if self.phase == 1:
                    release.set()
                    time.sleep(0.05)
                    self.phase = 2
                    raise core.curses.error()
                if self.phase == 2:
                    self.phase = 3
                    raise core.curses.error()
                return "\x11"

        core.run_tui(ScriptedScreen(), chat, "adv-tui", status_reporter=reporter)

    osc = [_parse_osc7501(seq) for seq in emitted if seq.startswith("\x1b]7501;")]
    states = [record["state"] for record in osc]
    assert "idle" in states
    assert "working" in states
    assert "done" in states
    assert states[-1] == "clear"
    assert all(
        record["app"] == "herdr-group-chat" and record["title"] == "adv-tui"
        for record in osc[:-1]
    )


def test_hc_group_chat_emits_working_during_launch_and_error_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    roster = {
        "version": 1,
        "room": "adv-boot",
        "synthesizer": "neon",
        "receipt": "Route checked",
        "seats": [
            {
                "handle": "astra",
                "mode": "persistent",
                "kind": "pi",
                "cwd": str(tmp_path),
                "argv": ["pi"],
                "session_file": str(tmp_path / "astra.jsonl"),
                "expect_model": "model-a",
                "env": {},
                "preflight": [],
                "timeout_ms": 1000,
            },
            {
                "handle": "neon",
                "mode": "persistent",
                "kind": "pi",
                "cwd": str(tmp_path),
                "argv": ["pi"],
                "session_file": str(tmp_path / "neon.jsonl"),
                "expect_model": "model-n",
                "env": {},
                "preflight": [],
                "timeout_ms": 1000,
            },
        ],
    }
    roster_path = tmp_path / "roster.json"
    roster_path.touch(mode=0o600)
    roster_path.write_text(json.dumps(roster))

    emitted: list[str] = []
    monkeypatch.setattr(
        hc_adapter.core,
        "emit_terminal_sequence",
        lambda sequence, **_kwargs: emitted.append(sequence),
    )
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)

    class FailingClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.unavailable = {"neon"}

        def launch(self) -> None:
            pass

    monkeypatch.setattr(hc_adapter, "HcClient", FailingClient)
    exit_code = hc_adapter.main(["--roster", str(roster_path), "--state-dir", str(tmp_path)])
    assert exit_code == 2
    osc = [_parse_osc7501(seq) for seq in emitted if seq.startswith("\x1b]7501;")]
    assert osc[0] == {
        "state": "working",
        "app": "herdr-group-chat",
        "title": "adv-boot",
        "msg": "Launching 2 seats",
    }
    assert osc[-1]["state"] == "error"
    assert "synthesizer @neon unavailable" in osc[-1]["msg"]
