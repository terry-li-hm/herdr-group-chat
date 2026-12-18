"""Pure-stdlib OSC 7501 status reporting for Herdr core terminals."""

from __future__ import annotations

import base64
from collections.abc import Callable
from dataclasses import dataclass

HERDR_STATUS_APP = "herdr-group-chat"
VALID_STATES = frozenset({"idle", "working", "done", "blocked", "error", "clear"})
MAX_APP_CHARS = 32
MAX_TITLE_CHARS = 80
MAX_MSG_CHARS = 160
MAX_PAYLOAD_BYTES = 2048


def sanitize_osc_text(value: str, *, max_chars: int = MAX_MSG_CHARS) -> str:
    """Strip control characters, collapse whitespace, and bound length."""
    if not value:
        return ""
    cleaned: list[str] = []
    for char in value:
        code = ord(char)
        if code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F:
            cleaned.append(" ")
        else:
            cleaned.append(char)
    collapsed = " ".join("".join(cleaned).split())
    if len(collapsed) <= max_chars:
        return collapsed
    return collapsed[: max(0, max_chars - 1)].rstrip() + "…"


def _sanitize_app(value: str) -> str:
    clean = sanitize_osc_text(value, max_chars=MAX_APP_CHARS)
    return "".join(
        ch for ch in clean if ch not in {":", ";", "="} and ch.isascii() and not ch.isspace()
    )


def _encode_b64(value: str) -> str:
    return base64.b64encode(value.encode("utf-8")).decode("ascii")


def format_osc7501(
    state: str,
    *,
    app: str = HERDR_STATUS_APP,
    msg: str = "",
    title: str = "",
) -> str:
    """Build one OSC 7501 root status record terminated by ST.

    Herdr core reads `title` and `msg` as base64-encoded UTF-8.
    """
    if state not in VALID_STATES:
        raise ValueError(f"unsupported OSC 7501 state: {state!r}")
    if state == "clear":
        return "\x1b]7501;state=clear\x1b\\"
    pairs = [f"state={state}"]
    clean_app = _sanitize_app(app)
    if clean_app:
        pairs.append(f"app={clean_app}")
    clean_title = sanitize_osc_text(title, max_chars=MAX_TITLE_CHARS)
    if clean_title:
        pairs.append(f"title={_encode_b64(clean_title)}")
    clean_msg = sanitize_osc_text(msg, max_chars=MAX_MSG_CHARS)
    if clean_msg:
        pairs.append(f"msg={_encode_b64(clean_msg)}")
    payload = ":".join(pairs)
    if len(payload.encode("ascii")) > MAX_PAYLOAD_BYTES:
        raise ValueError("OSC 7501 payload exceeds maximum byte length")
    return f"\x1b]7501;{payload}\x1b\\"


@dataclass
class HerdrStatusReporter:
    """Emit deduplicated OSC 7501 lifecycle transitions for a group-chat room."""

    room: str
    emit: Callable[[str], None]
    app: str = HERDR_STATUS_APP
    enabled: bool = True
    _last_sequence: str = ""
    _was_working: bool = False

    def _send(self, state: str, *, msg: str = "") -> str | None:
        if not self.enabled:
            return None
        sequence = (
            format_osc7501("clear")
            if state == "clear"
            else format_osc7501(state, app=self.app, title=self.room, msg=msg)
        )
        if sequence == self._last_sequence:
            return None
        self._last_sequence = sequence
        self.emit(sequence)
        return sequence

    def report(self, state: str, *, msg: str = "") -> str | None:
        """Emit an explicit OSC 7501 state."""
        if state == "working":
            self._was_working = True
        elif state in {"idle", "done", "error", "clear"}:
            self._was_working = False
        return self._send(state, msg=msg)

    def sync(self, active: bool, *, failed: bool = False, msg: str = "") -> str | None:
        """Drive working -> done/error transitions from TUI controller state."""
        if active:
            self._was_working = True
            return self._send("working", msg=msg)
        if self._was_working:
            self._was_working = False
            return self._send("error" if failed else "done", msg=msg)
        if not self._last_sequence:
            return self._send("idle", msg=msg or "Ready.")
        return None

    def clear(self) -> str | None:
        """Clear the terminal status when leaving interactive mode."""
        self._was_working = False
        return self._send("clear")
