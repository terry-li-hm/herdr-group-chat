from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import threading
from dataclasses import replace
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

import pytest

EFFECTOR = Path(__file__).resolve().parents[1] / "hc-group-chat"
loader = SourceFileLoader("hc_group_chat", str(EFFECTOR))
spec = spec_from_loader(loader.name, loader)
assert spec is not None
adapter = module_from_spec(spec)
sys.modules[spec.name] = adapter
loader.exec_module(adapter)

TOKEN = "e" * 32
OLD_TOKEN = "a" * 32
BEGIN = f"HGCHAT_REPLY_BEGIN {TOKEN}"
END = f"HGCHAT_REPLY_END {TOKEN}"
OLD_BEGIN = f"HGCHAT_REPLY_BEGIN {OLD_TOKEN}"
OLD_END = f"HGCHAT_REPLY_END {OLD_TOKEN}"
PROMPT = f"Give me a short answer.\n{BEGIN}\n{END}"
ANSWER = f"{BEGIN}\nmy reply\n{END}"


@pytest.fixture
def data(tmp_path):
    common = {"cwd": str(tmp_path), "env": {}, "preflight": [], "timeout_ms": 1050}
    return {
        "version": 1,
        "room": "gc-test",
        "synthesizer": "neon",
        "receipt": "Route checked locally",
        "seats": [
            {
                **common,
                "handle": "astra",
                "mode": "persistent",
                "kind": "pi",
                "argv": ["pi", "--session", str(tmp_path / "astra.jsonl"), "first question"],
                "session_file": str(tmp_path / "astra.jsonl"),
                "expect_model": "model-a",
                "env": {"ROUTE": "profile a"},
                "preflight": [["route-check", "pi"]],
            },
            {
                **common,
                "handle": "fable",
                "mode": "persistent",
                "kind": "claude",
                "argv": ["claude", "--session-id", "fixture", "first question"],
                "session_file": str(tmp_path / "fable.jsonl"),
                "expect_model": "model-f",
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
    }


@pytest.fixture
def roster_path(tmp_path, data):
    path = tmp_path / "roster.json"
    path.touch(mode=0o600)
    path.write_text(json.dumps(data))
    return path


def _write_roster(path, data):
    path.write_text(json.dumps(data))
    return adapter.load_roster(path)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("version", True),
        ("version", 2),
        ("room", "Bad_room"),
        ("room", "a" * 21),
        ("seats", []),
        ("synthesizer", "not-a-seat"),
        ("receipt", "two\nlines"),
    ],
)
def test_roster_fields(roster_path, data, field, value):
    data[field] = value
    with pytest.raises(adapter.ChatError, match=field):
        _write_roster(roster_path, data)


@pytest.mark.parametrize(
    ("index", "field", "value"),
    [
        (0, "handle", "system"),
        (0, "handle", "aster!"),
        (0, "handle", "fable"),
        (0, "mode", "unknown"),
        (0, "kind", "command"),
        (2, "kind", "pi"),
        (0, "argv", []),
        (0, "argv", [12]),
        (0, "cwd", "relative"),
        (0, "session_file", "relative"),
        (0, "env", {"X": 3}),
        (0, "env", {"X=Y": "z"}),
        (0, "preflight", ["route-check"]),
        (0, "preflight", [[]]),
        (0, "timeout_ms", 0),
        (0, "timeout_ms", True),
        (0, "expect_model", []),
        (2, "preamble", 3),
    ],
)
def test_seat_fields(roster_path, data, index, field, value):
    data["seats"][index][field] = value
    with pytest.raises(adapter.ChatError, match=field):
        _write_roster(roster_path, data)


@pytest.mark.parametrize("mode", [0o620, 0o602])
def test_roster_refuses_writable_file(roster_path, mode):
    roster_path.chmod(mode)
    with pytest.raises(adapter.ChatError, match="roster must not be group- or world-writable"):
        adapter.load_roster(roster_path)


def test_roster_refuses_symlink_and_fifo(tmp_path, roster_path):
    link, fifo = tmp_path / "link", tmp_path / "fifo"
    link.symlink_to(roster_path)
    os.mkfifo(fifo, 0o600)
    for path in (link, fifo):
        with pytest.raises(adapter.ChatError, match="roster"):
            adapter.load_roster(path)


class FakeHc:
    def __init__(self, roster):
        self.calls = []
        self.roster = roster
        self.seats = {seat.handle: seat for seat in roster.seats}
        self.terminals = {}
        self.on_send = lambda _argv: None
        self.on_run = lambda handle: self.live(handle)
        self.gate = (0, "ok")

    def live(self, handle, status="idle", **kwargs):
        record = {
            "address": f"term:{handle}",
            "name": f"{self.roster.room}-{handle}",
            "cwd": self.seats[handle].cwd,
            "state": "live",
            "status": status,
            "parent": "room",
        }
        self.terminals[handle] = record | kwargs

    def __call__(self, argv, **options):
        self.calls.append((argv, options))
        assert not options.get("shell")
        if argv[0] == "route-check":
            code, out = self.gate
            return subprocess.CompletedProcess(argv, code, out, "")
        assert argv[0] == "hc-test"
        command = argv[1]
        out = ""
        if command == "ls":
            assert argv[2:] == ["--json"]
            out = json.dumps({"terminals": list(self.terminals.values())})
        elif command == "run":
            name = argv[argv.index("--name") + 1]
            self.on_run(name.removeprefix(f"{self.roster.room}-"))
        elif command == "send":
            self.on_send(argv)
        else:
            pytest.fail(f"unexpected hc command: {command}")
        return subprocess.CompletedProcess(argv, 0, out, "")


def _write_entry(seat, text, model, *, append=False):
    message = {"model": model, "content": [{"type": "text", "text": text}]}
    if seat.kind == "pi":
        message.update(role="assistant", provider="fixture")
    record = {"type": "message" if seat.kind == "pi" else "assistant", "message": message}
    with seat.session_file.open("a" if append else "w", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


@pytest.fixture
def connection(tmp_path, roster_path, monkeypatch):
    monkeypatch.setenv("HC_BIN", "hc-test")
    roster = adapter.load_roster(roster_path)
    fake = FakeHc(roster)
    with adapter.Transcript(tmp_path / "state", roster.room) as transcript:
        yield roster, fake, transcript


def test_launch_uses_env_labels_and_reuses_exact_terminal(connection):
    roster, fake, transcript = connection
    astra, fable, _ = roster.seats
    _write_entry(astra, "a" * 210 + "\nsecond line", "fixture/model-a")
    _write_entry(fable, "already here", "model-f")
    fake.live("fable")
    client = adapter.HcClient(roster, transcript, runner=fake)
    client.launch()
    commands = [argv for argv, _ in fake.calls]
    assert commands == [
        ["route-check", "pi"],
        ["hc-test", "ls", "--json"],
        [
            "hc-test",
            "run",
            "--bg",
            "--no-notify",
            "--name",
            "gc-test-astra",
            "--cwd",
            astra.cwd,
            "--label",
            "vivesca.role=council-seat",
            "--label",
            "vivesca.room=gc-test",
            "env",
            "ROUTE=profile a",
            *astra.argv,
        ],
        ["hc-test", "ls", "--json"],
        ["hc-test", "ls", "--json"],
    ]
    assert fake.calls[0][1]["timeout"] == 120
    assert fake.calls[0][1]["env"]["ROUTE"] == "profile a"
    assert [(row["sender"], row["body"]) for row in transcript.read()] == [
        ("system", "astra ready: " + "a" * 200),
        ("system", "fable ready: already here"),
    ]


def test_startup_launches_all_before_waiting_and_requires_text_and_idle(connection):
    roster, fake, transcript = connection
    astra, fable, neon = roster.seats
    roster = replace(roster, seats=(replace(astra, timeout_ms=4000), fable, neon))
    sleeps = []
    started = []

    def on_run(handle):
        started.append(handle)
        fake.live(handle)
        if handle == "fable":
            _write_entry(fable, "first Claude reply", "model-f")

    def sleep(seconds):
        assert started == ["astra", "fable"]
        assert [row["body"] for row in transcript.read()] == ["fable ready: first Claude reply"]
        sleeps.append(seconds)
        if len(sleeps) == 1:
            _write_entry(astra, "  ", "model-a")  # Assistant entry without text is not ready.
        elif len(sleeps) == 2:
            fake.live("astra", "working")
            _write_entry(astra, "first Pi reply", "model-a", append=True)
        else:
            fake.live("astra", "idle")

    fake.on_run = on_run
    client = adapter.HcClient(
        roster, transcript, runner=fake, clock=lambda: sum(sleeps), sleep=sleep
    )
    client.launch()

    assert sleeps == [adapter.core.POLL_INTERVAL_S] * 3
    expected = [["hc-test", "ls", "--json"]] * (2 + 4)  # Reuse checks, then shared polls.
    assert [argv for argv, _ in fake.calls if argv[1] == "ls"] == expected
    assert client.live_targets() == {"astra", "fable", "neon"}
    assert [row["body"] for row in transcript.read()] == [
        "fable ready: first Claude reply",
        "astra ready: first Pi reply",
    ]


def test_startup_seat_that_never_answers_expires_at_its_own_timeout(connection):
    roster, fake, transcript = connection
    astra, fable, neon = roster.seats
    roster = replace(roster, seats=(astra, replace(fable, timeout_ms=2500), neon))
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        if sum(sleeps) >= 1.5:
            _write_entry(fable, "still in time", "model-f")

    client = adapter.HcClient(
        roster, transcript, runner=fake, clock=lambda: sum(sleeps), sleep=sleep
    )
    client.launch()
    assert sum(sleeps) == pytest.approx(1.55)
    assert sleeps[2] == pytest.approx(0.05)
    assert client.live_targets() == {"fable", "neon"}
    assert [row["body"] for row in transcript.read()] == [
        "astra startup reply timed out after 1050 ms",
        "fable ready: still in time",
    ]


def test_startup_waits_through_blocked_status_until_ready(connection):
    roster, fake, transcript = connection
    astra, fable, _ = roster.seats
    _write_entry(astra, "Pi is ready", "model-a")
    fake.live("fable", "blocked")
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        assert "fable" not in client.unavailable
        assert [row["body"] for row in transcript.read()] == [
            "astra ready: Pi is ready",
            "fable shows a dialog at startup; the room keeps waiting",
        ]
        if len(sleeps) == 1:
            _write_entry(fable, "READY", "model-f")
        else:
            fake.live("fable", "done")

    client = adapter.HcClient(
        roster, transcript, runner=fake, clock=lambda: sum(sleeps), sleep=sleep
    )
    client.launch()
    assert sleeps == [adapter.core.POLL_INTERVAL_S] * 2
    assert client.live_targets() == {"astra", "fable", "neon"}
    assert [row["body"] for row in transcript.read()] == [
        "astra ready: Pi is ready",
        "fable shows a dialog at startup; the room keeps waiting",
        "fable ready: READY",
    ]


@pytest.mark.parametrize("final_status", ["blocked", "idle"])
def test_startup_timeout_reports_only_the_last_seen_status(connection, final_status):
    roster, fake, transcript = connection
    _write_entry(roster.seats[0], "Pi is ready", "model-a")
    fake.live("fable", "blocked")
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        assert "fable" not in client.unavailable
        if len(sleeps) == 2:
            fake.live("fable", final_status)

    client = adapter.HcClient(
        roster, transcript, runner=fake, clock=lambda: sum(sleeps), sleep=sleep
    )
    client.launch()
    assert sum(sleeps) == pytest.approx(1.05)
    assert client.live_targets() == {"astra", "neon"}
    detail = "fable startup reply timed out after 1050 ms"
    if final_status == "blocked":
        detail += "; last seen blocked, needs Terry in its pane"
    assert [row["body"] for row in transcript.read()] == [
        "astra ready: Pi is ready",
        "fable shows a dialog at startup; the room keeps waiting",
        detail,
    ]


@pytest.mark.parametrize(
    ("problem", "detail"),
    [
        ("missing", "terminal missing or changed at startup"),
        ("changed", "terminal missing or changed at startup"),
        ("wrong model", "answered on cheaper, expected model-a; reply discarded"),
    ],
)
def test_startup_refuses_invalid_terminal_or_model(connection, problem, detail):
    roster, fake, transcript = connection
    astra, fable, _ = roster.seats
    _write_entry(fable, "first Claude reply", "model-f")
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        _write_entry(
            astra, "not a ready reply", "cheaper" if problem == "wrong model" else "model-a"
        )
        if problem == "missing":
            del fake.terminals["astra"]
        elif problem == "changed":
            fake.live("astra", address="term:replacement")

    client = adapter.HcClient(
        roster, transcript, runner=fake, clock=lambda: sum(sleeps), sleep=sleep
    )
    client.launch()
    assert sleeps == [adapter.core.POLL_INTERVAL_S]
    assert client.live_targets() == {"fable", "neon"}
    assert [row["body"] for row in transcript.read()] == [
        "fable ready: first Claude reply",
        f"astra {detail}",
    ]


def test_preflight_refuses_launch_and_every_turn(connection):
    roster, fake, transcript = connection
    _write_entry(roster.seats[1], "ready", "model-f")
    fake.live("astra")
    fake.live("fable")
    fake.gate = (7, "denied\nadditional output")
    client = adapter.HcClient(roster, transcript, runner=fake, turn_store=transcript)
    client.launch()
    assert "astra" not in client.live_targets()
    assert transcript.read()[0]["body"] == "astra route check refused: denied"
    assert not any("gc-test-astra" in argv for argv, _ in fake.calls)
    fake.calls.clear()
    with pytest.raises(adapter.ChatError, match="astra route check refused: denied"):
        client.turn("astra", PROMPT)
    assert [argv for argv, _ in fake.calls] == [["route-check", "pi"]]
    assert not transcript.turns_dir.exists()


def test_persistent_turn_blocked_before_send_returns_without_sending(connection):
    roster, fake, transcript = connection
    fake.live("fable", "blocked")
    client = adapter.HcClient(
        roster,
        transcript,
        runner=fake,
        turn_store=transcript,
        clock=lambda: 0,
        sleep=lambda _: pytest.fail("pre-send blocked turn should not wait"),
    )
    assert client.turn("fable", PROMPT) == ("blocked", "")
    assert not any(argv[1] == "send" for argv, _ in fake.calls)
    assert transcript.read() == []
    assert not transcript.turns_dir.exists()


def test_persistent_turn_waits_through_blocked_mid_turn_until_reply(connection, monkeypatch):
    roster, fake, transcript = connection
    fake.live("fable")
    fake.on_send = lambda _argv: fake.live("fable", "blocked")
    turn_file = transcript.turns_dir / f"{TOKEN}.md"
    sleeps = []
    session_reply = adapter._session_reply

    def harvest(seat, token):
        assert fake.terminals[seat.handle]["status"] == "done"
        return session_reply(seat, token)

    monkeypatch.setattr(adapter, "_session_reply", harvest)

    def sleep(seconds):
        sleeps.append(seconds)
        assert turn_file.read_text() == PROMPT
        if len(sleeps) == 2:
            fake.live("fable", "working")
        elif len(sleeps) == 3:
            _write_entry(fake.seats["fable"], ANSWER, "model-f")
            fake.live("fable", "done")

    client = adapter.HcClient(
        roster,
        transcript,
        runner=fake,
        turn_store=transcript,
        clock=lambda: sum(sleeps),
        sleep=sleep,
    )
    assert client.turn("fable", PROMPT, timeout_ms=2000) == ("done", "my reply")
    assert sleeps == [adapter.core.POLL_INTERVAL_S] * 3
    [row] = transcript.read()
    assert row["body"] == "fable shows a dialog mid-turn; the room keeps waiting"
    assert row["sender"] == "system"
    assert row["recipients"] == ["human"]
    assert row["kind"] == "message"
    assert sum(argv[1] == "send" for argv, _ in fake.calls) == 1
    assert not turn_file.exists()


@pytest.mark.parametrize("final_status", ["blocked", "working"])
def test_persistent_turn_timeout_reports_only_the_last_seen_status(connection, final_status):
    roster, fake, transcript = connection
    fake.live("fable")
    fake.on_send = lambda _argv: fake.live("fable", "blocked")
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 1:
            fake.live("fable", final_status)

    client = adapter.HcClient(
        roster,
        transcript,
        runner=fake,
        turn_store=transcript,
        clock=lambda: sum(sleeps),
        sleep=sleep,
    )
    detail = "fable turn timed out after 1050 ms"
    if final_status == "blocked":
        detail += "; last seen blocked, needs Terry in its pane"
    with pytest.raises(adapter.ChatError) as caught:
        client.turn("fable", PROMPT)
    assert str(caught.value) == detail
    assert sum(sleeps) == pytest.approx(1.05)
    [row] = transcript.read()
    assert row["body"] == "fable shows a dialog mid-turn; the room keeps waiting"
    assert row["sender"] == "system"
    assert row["recipients"] == ["human"]
    assert row["kind"] == "message"
    assert (transcript.turns_dir / f"{TOKEN}.md").read_text() == PROMPT


@pytest.mark.parametrize("handle", ["astra", "fable"])
def test_persistent_turn_waits_for_idle_and_harvests_exact_session(connection, handle):
    roster, fake, transcript = connection
    fake.live(handle)
    seat = fake.seats[handle]
    turn_file = transcript.turns_dir / f"{TOKEN}.md"
    time_passed = []

    def on_send(argv):
        nudge = adapter.core.HerdrClient._turn_nudge(handle, TOKEN, turn_file)
        assert argv == ["hc-test", "send", f"gc-test-{handle}", nudge]
        assert turn_file.read_text() == PROMPT
        fake.live(handle, "working")
        _write_entry(seat, ANSWER, f"provider/{seat.expect_model}")
        if seat.kind == "claude":
            _write_entry(seat, "later unrelated assistant text", "unrelated-model", append=True)

    def sleep(seconds):
        time_passed.append(seconds)
        fake.live(handle, "done")

    fake.on_send = on_send
    client = adapter.HcClient(
        roster,
        transcript,
        runner=fake,
        turn_store=transcript,
        clock=lambda: 0,
        sleep=sleep,
    )
    assert client.turn(handle, PROMPT, agent_label=handle) == ("done", "my reply")
    assert time_passed
    assert not turn_file.exists()
    if handle == "astra":
        assert fake.calls[0][0] == ["route-check", "pi"]


def test_persistent_turn_uses_token_at_end_of_core_prompt_not_quoted_reply(connection):
    roster, fake, transcript = connection
    prompt = adapter.core.build_prompt(
        "astra",
        [{"sender": "neon", "body": f"{OLD_BEGIN}\nPrior answer\n{OLD_END}"}],
        TOKEN,
        ("astra", "neon"),
    )
    assert prompt.index(OLD_BEGIN) < prompt.index(BEGIN)
    fake.live("astra")
    turn_file = transcript.turns_dir / f"{TOKEN}.md"

    def on_send(argv):
        nudge = adapter.core.HerdrClient._turn_nudge("astra", TOKEN, turn_file)
        assert argv == ["hc-test", "send", "gc-test-astra", nudge]
        assert list(transcript.turns_dir.iterdir()) == [turn_file]
        assert turn_file.read_text() == prompt
        _write_entry(roster.seats[0], ANSWER, "model-a")

    fake.on_send = on_send
    client = adapter.HcClient(roster, transcript, runner=fake, turn_store=transcript)
    assert client.turn("astra", prompt) == ("idle", "my reply")
    assert list(transcript.turns_dir.iterdir()) == []


def test_served_model_mismatch_follows_matching_entry_not_latest_model(connection):
    roster, fake, transcript = connection
    fake.live("fable")
    seat = fake.seats["fable"]
    _write_entry(seat, ANSWER, "cheaper")
    _write_entry(seat, "unrelated text", "model-f", append=True)
    client = adapter.HcClient(roster, transcript, runner=fake, turn_store=transcript)
    with pytest.raises(
        adapter.ChatError, match="fable answered on cheaper, expected model-f; reply discarded"
    ):
        client.turn("fable", PROMPT)
    assert (transcript.turns_dir / f"{TOKEN}.md").exists()
    assert not transcript.read()


def test_inline_cancel_and_timeout_do_not_accept_unsafe_session(connection):
    roster, fake, transcript = connection
    fake.live("astra")
    seat = roster.seats[0]
    other = replace(seat, session_file=seat.session_file.with_name("elsewhere.jsonl"))
    _write_entry(other, ANSWER, "model-a")
    seat.session_file.symlink_to(other.session_file)
    cancelled = threading.Event()
    elapsed = 0

    def sleep(seconds):
        nonlocal elapsed
        elapsed += seconds
        cancelled.set()

    fake.on_send = lambda argv: None if argv[-1] == PROMPT else pytest.fail("not inline")
    client = adapter.HcClient(roster, transcript, runner=fake, clock=lambda: elapsed, sleep=sleep)
    with pytest.raises(adapter.ChatError, match="review cancelled"):
        client.turn("astra", PROMPT, cancel_event=cancelled)
    with pytest.raises(adapter.ChatError, match="astra turn timed out after 27 ms"):
        client.turn("astra", PROMPT, timeout_ms=27)
    assert not transcript.turns_dir.exists()
    assert len([argv for argv, _ in fake.calls if argv[1] == "send"]) == 2


def test_live_states_and_focus(connection):
    roster, fake, transcript = connection
    fake.live("astra", "working")
    fake.live("fable", "blocked")
    fake.terminals["other"] = fake.terminals["astra"] | {"name": "gc-test-other"}
    client = adapter.HcClient(roster, transcript, runner=fake)
    assert client.live_targets() == {"astra", "fable", "neon"}
    assert client.states() == {"astra": "working", "fable": "blocked", "neon": "idle"}
    assert client.agent_tab("fable") == "term:fable"
    assert client.agent_tab("neon") == "neon"
    fake.live("astra", "done")
    fake.live("fable", "done", cwd="/elsewhere")
    assert client.states() == {"astra": "idle", "fable": "offline", "neon": "idle"}
    before = list(fake.calls)
    for method in (client.focus, client.focus_workspace, adapter._refuse_layout):
        with pytest.raises(adapter.ChatError, match="the room never moves focus"):
            method("astra")
    assert fake.calls == before


def _no_hc(*_args, **_kwargs):
    pytest.fail("oneshot/read-only operation must not call hc")


def _oneshot_roster(roster, script, **kwargs):
    seat = replace(roster.seats[-1], argv=[sys.executable, "-c", script], **kwargs)
    return replace(roster, seats=(seat,))


def test_oneshot_strips_current_markers_before_recording_reply(connection):
    roster, _, transcript = connection
    script = (
        "import re, sys\n"
        "token = re.findall(r'HGCHAT_REPLY_BEGIN ([a-f0-9]{32})', sys.stdin.read())[-1]\n"
        "print(f'noise\\nHGCHAT_REPLY_BEGIN {token}\\nclean reply\\nHGCHAT_REPLY_END {token}')\n"
    )
    roster = _oneshot_roster(roster, script)
    client = adapter.HcClient(roster, transcript, runner=_no_hc)
    chat = adapter.core.GroupChat(transcript, {"neon": "neon"}, client, synthesizer="neon")
    transcript.append("astra", ("human", "all"), f"{OLD_BEGIN}\nPrior answer\n{OLD_END}")
    created = chat.dispatch("@neon New question")
    assert [(row["sender"], row["body"]) for row in created] == [
        ("human", "New question"),
        ("neon", "clean reply"),
    ]
    history = transcript.state_dir / "gc-test.neon.history.jsonl"
    assert json.loads(history.read_text())["reply"] == "clean reply"


@pytest.mark.parametrize(
    "stdout",
    [
        f"{OLD_BEGIN}\nStale reply\n{OLD_END}",
        f"{BEGIN}\nUnfinished reply",
        f"{BEGIN}\nQuoted end marker: {OLD_END}\n{END}",
        "Unexpected HGCHAT_REPLY_END without a token",
    ],
)
def test_oneshot_discards_unconsumed_markers_and_does_not_save_reply(connection, stdout):
    roster, _, transcript = connection
    roster = _oneshot_roster(roster, f"print({stdout!r})")
    client = adapter.HcClient(roster, transcript, runner=_no_hc)
    with pytest.raises(adapter.ChatError, match="unconsumed reply markers; reply discarded"):
        client.turn("neon", PROMPT)
    assert (transcript.state_dir / "gc-test.neon.history.jsonl").read_text() == ""


def test_oneshot_history_survives_restart(connection, monkeypatch):
    roster, _, transcript = connection
    monkeypatch.setenv("TEST_HC_ENV", "inherited")
    script = (
        "import os, sys; "
        "assert os.environ['TEST_HC_ENV'] == 'inherited'; "
        "assert os.getcwd() == os.environ['EXPECTED_CWD']; "
        "print('reply:' + sys.stdin.read())"
    )
    roster = _oneshot_roster(roster, script, env={"EXPECTED_CWD": roster.seats[-1].cwd})
    client = adapter.HcClient(roster, transcript, runner=_no_hc)
    client.launch()
    assert client.live_targets() == {"neon"}
    status, first = client.turn("neon", "first prompt")
    assert status == "done"
    assert first == "reply:PREAMBLE:\nStanding brief\n\nCURRENT PROMPT:\nfirst prompt"
    with adapter.Transcript(transcript.state_dir, roster.room) as restarted:
        second_client = adapter.HcClient(roster, restarted, runner=_no_hc)
        status, second = second_client.turn("neon", "second prompt")
    assert status == "done"
    assert "EARLIER EXCHANGE 1 PROMPT:\nfirst prompt" in second
    assert f"EARLIER EXCHANGE 1 REPLY:\n{first}" in second
    assert second.endswith("CURRENT PROMPT:\nsecond prompt")
    history = transcript.state_dir / "gc-test.neon.history.jsonl"
    assert stat.S_IMODE(history.stat().st_mode) == 0o600
    assert [json.loads(line) for line in history.read_text().splitlines()] == [
        {"prompt": "first prompt", "reply": first},
        {"prompt": "second prompt", "reply": second},
    ]


@pytest.mark.parametrize(
    ("script", "diagnostic"),
    [
        ("import sys; print('x' * 400, file=sys.stderr); sys.exit(7)", r"exit 7\): x{300}$"),
        ("print('  ')", r"empty stdout \(exit 0\)"),
    ],
)
def test_oneshot_failure_never_appends(connection, script, diagnostic):
    roster, _, transcript = connection
    roster = _oneshot_roster(roster, script)
    client = adapter.HcClient(roster, transcript, runner=_no_hc)
    with pytest.raises(adapter.ChatError, match=diagnostic):
        client.turn("neon", "prompt")
    assert (transcript.state_dir / "gc-test.neon.history.jsonl").read_text() == ""
    assert client.states() == {"neon": "idle"}


@pytest.mark.parametrize("cancel", [True, False])
def test_running_oneshot_is_working_and_is_terminated(connection, cancel):
    roster, _, transcript = connection
    roster = _oneshot_roster(roster, "")
    event = threading.Event()
    now = 0

    class Process:
        stdin = stdout = stderr = None
        returncode = None

        def communicate(self, input=None, *, timeout):
            nonlocal now
            if self.returncode is not None:
                return "", "some stderr"
            assert client.states() == {"neon": "working"}
            assert "CURRENT PROMPT:\nprompt" in input
            if cancel:
                event.set()
            now += timeout
            raise subprocess.TimeoutExpired("neon", timeout, stderr=b"some stderr")

        def terminate(self):
            self.returncode = -15

    process = Process()
    client = adapter.HcClient(
        roster,
        transcript,
        runner=_no_hc,
        popen_factory=lambda *_a, **_kw: process,
        clock=lambda: now,
    )
    message = "review cancelled" if cancel else r"timed out \(exit -15\): some stderr"
    with pytest.raises(adapter.ChatError, match=message):
        client.turn("neon", "prompt", timeout_ms=50, cancel_event=event)
    assert process.returncode == -15
    assert client.states() == {"neon": "idle"}
    assert (transcript.state_dir / "gc-test.neon.history.jsonl").read_text() == ""


def test_readonly_cli_never_launches_and_receipt_is_recorded_once(
    roster_path,
    data,
    tmp_path,
    monkeypatch,
    capsys,
):
    state = tmp_path / "cli-state"
    monkeypatch.setenv("HC_GROUP_CHAT_STATE_DIR", str(state))
    args = ["--roster", str(roster_path)]
    with monkeypatch.context() as scoped:
        scoped.setattr(adapter, "HcClient", _no_hc)
        assert adapter.main([*args, "--show"]) == 0
        assert adapter.main([*args, "--council-status"]) == 0
        assert "No council" in capsys.readouterr().out
        assert adapter.main([*args, "--council-export", str(tmp_path / "ledger.json")]) == 2
        assert "hc-group-chat:" in capsys.readouterr().err
        with adapter.Transcript(state, data["room"]) as transcript:
            assert transcript.read() == []

    first, second = [data["seats"][-1] | {"handle": handle} for handle in ("neon", "other")]
    data["seats"] = [first, second]
    _write_roster(roster_path, data)
    args.extend(["--state-dir", str(state)])
    for _ in range(2):
        assert adapter.main([*args, "--once", "@neon Say hello"]) == 0
    assert adapter.main([*args, "--show"]) == 0
    capsys.readouterr()
    with adapter.Transcript(state, data["room"]) as transcript:
        receipts = [row for row in transcript.read() if row["kind"] == "hc_route_receipt"]
        assert [(row["sender"], row["body"]) for row in receipts] == [("system", data["receipt"])]
