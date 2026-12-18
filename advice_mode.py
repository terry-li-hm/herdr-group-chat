"""Pure-stdlib prompt and control-flow helpers for the live multi-model advice mode.

Advice mode runs a bounded conversation between addressed seats while the human
watches: a blind parallel first pass to avoid anchoring bias, followed by
sequential freshness-gated follow-up turns where each seat sees every reply
posted so far and either adds something genuinely new or replies ``PASS``. The
round stops naturally as soon as every active seat has seen the latest message
and passed, or when the bounded follow-up round cap is reached. This module
builds the prompts and orchestrates the callbacks; it never touches the host,
the network, or any file.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

ADVICE_REPLY_WORD_BUDGET = 150
ADVICE_FOLLOWUP_WORD_BUDGET = 120

ADVICE_COMMAND_PREFIX = "/advise"
ALL_MENTIONS = "all"
NO_COMMENT_REPLY = "PASS"
DEFAULT_MAX_FOLLOWUP_ROUNDS = 3

_PASS_LINE_RE = re.compile(r"pass\.?", re.IGNORECASE)


class AdviceError(ValueError):
    """Raised when an advice request cannot be turned into a valid round."""


@dataclass(frozen=True)
class AdviceSpec:
    """A parsed advice request: who is addressed and what is being asked."""

    recipients: tuple[str, ...]
    question: str


@dataclass(frozen=True)
class AdviceMessage:
    """One recorded seat contribution inside an advice round."""

    seq: int
    speaker: str
    body: str
    phase: Literal["blind", "followup"]


@dataclass(frozen=True)
class FollowupDecision:
    """Parsed outcome of one sequential follow-up turn."""

    action: Literal["comment", "pass"]
    body: str = ""
    reason: Literal["", "pass", "empty", "duplicate"] = ""


@dataclass(frozen=True)
class AdviceResult:
    """Everything collected during one advice round."""

    status: Literal["settled", "capped", "shortfall", "cancelled"]
    recipients: tuple[str, ...]
    blind_replies: dict[str, str] = field(default_factory=dict)
    followup_messages: tuple[AdviceMessage, ...] = ()
    passed_seats: tuple[str, ...] = ()
    rounds_run: int = 0
    duplicates_held: int = 0


def _split_command_prefix(text: str) -> str:
    """Strip a leading ``/advise`` (case-insensitive) only when followed by whitespace or end."""
    stripped = text.strip()
    lowered = stripped.lower()
    if lowered == ADVICE_COMMAND_PREFIX:
        return ""
    if lowered.startswith(ADVICE_COMMAND_PREFIX + " ") or lowered.startswith(
        ADVICE_COMMAND_PREFIX + "\t"
    ):
        return stripped[len(ADVICE_COMMAND_PREFIX) :].strip()
    return stripped


def _parse_mention_token(token: str, participants: Sequence[str]) -> list[str]:
    """Expand one ``@a,@b`` or ``@all`` token into roster handles, preserving mention order."""
    body = token[1:]
    roster = {name.lower(): name for name in participants}
    resolved: list[str] = []
    saw_all = False
    for entry in body.split(","):
        # Only the first entry carries the leading "@" from the token; later ones may repeat it.
        handle = entry.strip().lstrip("@").strip()
        if not handle:
            raise AdviceError("Empty @handle in advice request")
        if handle.lower() == ALL_MENTIONS:
            saw_all = True
            continue
        known = roster.get(handle.lower())
        if known is None:
            raise AdviceError(f"Unknown participant @{handle}")
        if known not in resolved:
            resolved.append(known)
    return list(participants) if saw_all else resolved


def parse_advice_command(text: str, participants: Sequence[str]) -> AdviceSpec:
    """Parse raw arguments or a full ``/advise`` command into an :class:`AdviceSpec`."""
    body = _split_command_prefix(text)
    if not body:
        raise AdviceError("Advice mode needs a question")
    words = body.split()
    if words[0].startswith("@"):
        # A mention list may be written as "@a,@b" or "@a, @b"; only continue
        # into the next word when the preceding token ended with a comma.
        mentions: list[str] = [words[0]]
        for word in words[1:]:
            if mentions[-1].endswith(",") and word.startswith("@"):
                mentions.append(word)
            else:
                break
        recipients = _parse_mention_token("".join(mentions), participants)
        rest = " ".join(words[len(mentions) :]).strip()
    else:
        recipients = list(participants)
        rest = body.strip()
    if not rest:
        raise AdviceError("Advice mode needs a question")
    if len(recipients) < 2:
        raise AdviceError("Advice mode needs at least two participants")
    return AdviceSpec(recipients=tuple(recipients), question=rest)


def should_route_plain_to_advice(text: str, participants: Sequence[str]) -> bool:
    """Return True when a plain room message should run as an advice round.

    Slash commands never route here. A single-seat ``@handle`` message stays on
    ordinary direct delivery so the human can ask one seat a side question; an
    unaddressed question, ``@all``, or a multi-seat mention routes to advice.
    """
    stripped = text.strip()
    if not stripped or stripped.startswith("/"):
        return False
    if not stripped.startswith("@"):
        return len(set(participants)) >= 2
    try:
        spec = parse_advice_command(stripped, participants)
    except AdviceError:
        return False
    return len(spec.recipients) >= 2


def _roster(agent: str, participants: Sequence[str], host: str) -> str:
    names = ", ".join(f"@{name}" for name in participants)
    return (
        f"You are @{agent}, taking part in a live local group chat with a human who is "
        f"present and reading along, and with {names}. This is advisory, read-only "
        f"framing: give advice only, do not edit files, and do not use {host} to relay "
        "this reply because the group-chat relay handles delivery."
    )


def _format_thread(messages: Sequence[AdviceMessage], *, agent: str, unread_after_seq: int) -> str:
    """Format the round thread with sequence markers and highlight unseen peer posts."""
    blocks: list[str] = []
    for item in messages:
        tag = "initial" if item.phase == "blind" else "follow-up"
        is_new = item.speaker != agent and item.seq > unread_after_seq
        marker = " NEW" if is_new else ""
        blocks.append(f"[#{item.seq} @{item.speaker} ({tag}{marker})]\n{item.body}")
    return "\n\n".join(blocks)


def _wrap(token: str, instruction: str) -> str:
    return (
        f"{instruction}\n\nReturn one message. Wrap only that message between these "
        "exact marker lines:\n"
        f"HGCHAT_REPLY_BEGIN {token}\n"
        f"HGCHAT_REPLY_END {token}\n"
    )


def build_advice_blind_prompt(
    agent: str,
    question: str,
    token: str,
    participants: Sequence[str],
    host: str = "Herdr",
    prior_context: str = "",
) -> str:
    """Prompt one seat for an independent first-pass answer without seeing peers' replies."""
    context_block = (
        f"\n\nEarlier room messages since your last turn:\n\n{prior_context.strip()}"
        if prior_context.strip()
        else ""
    )
    return _wrap(
        token,
        _roster(agent, participants, host)
        + "\n\nThe human has asked the room for advice. This is the blind first pass: the "
        "other participants' answers are withheld from you until everyone has answered, "
        "so reason independently rather than guessing what peers will say."
        f"{context_block}\n\n"
        f"Question from the human:\n\n{question}\n\n"
        f"Lead with your recommendation, then the key reasons. Keep the reply under about "
        f"{ADVICE_REPLY_WORD_BUDGET} words unless detail was requested.",
    )


def build_advice_followup_prompt(
    agent: str,
    question: str,
    messages: Sequence[AdviceMessage],
    unread_after_seq: int,
    token: str,
    participants: Sequence[str],
    host: str = "Herdr",
    followup_round: int = 1,
    max_followup_rounds: int = DEFAULT_MAX_FOLLOWUP_ROUNDS,
) -> str:
    """Prompt one seat for a freshness-gated sequential comment-or-pass follow-up turn."""
    thread = _format_thread(messages, agent=agent, unread_after_seq=unread_after_seq)
    return _wrap(
        token,
        _roster(agent, participants, host)
        + f"\n\nFollow-up pass {followup_round} of {max_followup_rounds}. "
        "You are seeing the live thread in sequence; entries marked NEW arrived after "
        "your last turn.\n\n"
        f"Question from the human:\n\n{question}\n\n"
        f"Thread so far:\n\n{thread}\n\n"
        "Respond only if you have something genuinely new to add, challenge, refine, or "
        "resolve for the human. Do not repeat points already made and do not post polite "
        "agreement or filler. Do not cave politely merely to match your peers; if you "
        "still disagree on something material, say why briefly. "
        f"If you have nothing new to add, reply with the exact single word {NO_COMMENT_REPLY} "
        "on its own line and nothing else. Keep any comment under about "
        f"{ADVICE_FOLLOWUP_WORD_BUDGET} words.",
    )


def _normalize_body(text: str) -> str:
    return " ".join(text.split())


def parse_followup_reply(
    reply: str,
    *,
    peer_messages: Sequence[AdviceMessage] = (),
) -> FollowupDecision:
    """Classify one follow-up reply as a substantive comment or a quiet pass."""
    stripped = reply.strip()
    if not stripped:
        return FollowupDecision(action="pass", reason="empty")
    first_line = next((line.strip() for line in stripped.splitlines() if line.strip()), "")
    if _PASS_LINE_RE.fullmatch(first_line):
        return FollowupDecision(action="pass", reason="pass")
    normalized = _normalize_body(stripped)
    for peer in peer_messages:
        if _normalize_body(peer.body) == normalized:
            return FollowupDecision(action="pass", reason="duplicate")
    return FollowupDecision(action="comment", body=stripped)


def _non_empty(replies: Mapping[str, str], order: Sequence[str]) -> dict[str, str]:
    """Keep only addressed seats whose stripped reply is non-empty, in recipient order."""
    kept: dict[str, str] = {}
    for name in order:
        text = str(replies.get(name, "") or "").strip()
        if text:
            kept[name] = text
    return kept


def _validate_round_inputs(
    recipients: Sequence[str],
    question: str,
    max_followup_rounds: int,
) -> tuple[str, ...]:
    names = tuple(recipients)
    if len(set(names)) < 2:
        raise AdviceError("Advice mode needs at least two participants")
    if not question.strip():
        raise AdviceError("Advice mode needs a question")
    if max_followup_rounds < 0:
        raise AdviceError("max_followup_rounds must be non-negative")
    return names


def run_advice_round(
    question: str,
    recipients: Sequence[str],
    *,
    run_blind: Callable[[tuple[str, ...]], Mapping[str, str]],
    run_followup: Callable[[str, tuple[AdviceMessage, ...], int, int], str | None],
    max_followup_rounds: int = DEFAULT_MAX_FOLLOWUP_ROUNDS,
    is_cancelled: Callable[[], bool] | None = None,
    on_followup_decision: Callable[
        [str, FollowupDecision, AdviceMessage | None, int, int], None
    ]
    | None = None,
) -> AdviceResult:
    """Run one natural advice round: blind parallel pass then sequential comment-or-pass turns.

    Each active seat tracks the highest thread sequence it has seen or authored.
    A seat is prompted in a follow-up cycle only when a peer has posted a newer
    message than that cursor. Returning ``None`` from ``run_followup`` drops a
    failed or blocked seat from later follow-up cycles in the same round.
    """
    names = _validate_round_inputs(recipients, question, max_followup_rounds)
    cancelled = is_cancelled or (lambda: False)
    if cancelled():
        return AdviceResult(status="cancelled", recipients=names)

    blind_replies = _non_empty(run_blind(names), names)
    if cancelled():
        return AdviceResult(
            status="cancelled",
            recipients=names,
            blind_replies=blind_replies,
        )
    if len(blind_replies) < 2:
        return AdviceResult(
            status="shortfall",
            recipients=names,
            blind_replies=blind_replies,
        )

    active = [name for name in names if name in blind_replies]
    messages: list[AdviceMessage] = []
    for index, seat in enumerate(active, 1):
        messages.append(
            AdviceMessage(seq=index, speaker=seat, body=blind_replies[seat], phase="blind")
        )

    # No seat saw peers' blind replies yet, so every active seat starts at seq 0.
    seen_seq: dict[str, int] = dict.fromkeys(active, 0)
    eligible: list[str] = list(active)
    passed_last: dict[str, bool] = dict.fromkeys(active, False)
    followups: list[AdviceMessage] = []
    duplicates_held = 0
    rounds_run = 0

    def has_unseen_peer(seat: str) -> bool:
        cursor = seen_seq[seat]
        return any(item.speaker != seat and item.seq > cursor for item in messages)

    def snapshot_result(
        status: Literal["settled", "capped", "cancelled"],
    ) -> AdviceResult:
        return AdviceResult(
            status=status,
            recipients=names,
            blind_replies=blind_replies,
            followup_messages=tuple(followups),
            passed_seats=tuple(seat for seat in active if passed_last[seat]),
            rounds_run=rounds_run,
            duplicates_held=duplicates_held,
        )

    for round_index in range(1, max_followup_rounds + 1):
        if cancelled():
            return snapshot_result("cancelled")
        if not any(has_unseen_peer(seat) for seat in eligible):
            break
        rounds_run = round_index
        for seat in tuple(eligible):
            if cancelled():
                return snapshot_result("cancelled")
            if not has_unseen_peer(seat):
                continue
            snapshot_seq = messages[-1].seq
            unread_after = seen_seq[seat]
            raw_reply = run_followup(seat, tuple(messages), unread_after, round_index)
            if cancelled():
                return snapshot_result("cancelled")
            if raw_reply is None:
                eligible.remove(seat)
                continue
            # Shown => seen: this seat has now read through snapshot_seq.
            seen_seq[seat] = snapshot_seq
            peer_messages = tuple(item for item in messages if item.speaker != seat)
            decision = parse_followup_reply(raw_reply, peer_messages=peer_messages)
            posted: AdviceMessage | None = None
            if decision.action == "comment":
                next_seq = messages[-1].seq + 1
                posted = AdviceMessage(
                    seq=next_seq,
                    speaker=seat,
                    body=decision.body,
                    phase="followup",
                )
                messages.append(posted)
                followups.append(posted)
                seen_seq[seat] = next_seq
                passed_last[seat] = False
            else:
                if decision.reason == "duplicate":
                    duplicates_held += 1
                passed_last[seat] = True
            if on_followup_decision is not None:
                on_followup_decision(seat, decision, posted, snapshot_seq, round_index)
            if not any(has_unseen_peer(other) for other in eligible):
                break

    if cancelled():
        return snapshot_result("cancelled")
    settled = not any(has_unseen_peer(seat) for seat in eligible)
    return snapshot_result("settled" if settled else "capped")
