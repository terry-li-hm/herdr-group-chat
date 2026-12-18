"""Pure-stdlib prompt and control-flow helpers for the live multi-model ``/advise`` mode.

Advice mode runs a bounded conversation between addressed seats while the human
watches: a blind independent first pass, a convergence check by one synthesizer
seat, and a single exchange round only when the synthesizer reports disagreement.
This module builds the prompts and orchestrates the callbacks; it never touches
the host, the network, or any file.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

ADVICE_REPLY_WORD_BUDGET = 150

ADVICE_COMMAND_PREFIX = "/advise"
ALL_MENTIONS = "all"

ALIGNED = "ALIGNED"
DIVERGENT = "DIVERGENT"


class AdviceError(ValueError):
    """Raised when an advice request cannot be turned into a valid round."""


@dataclass(frozen=True)
class AdviceSpec:
    """A parsed ``/advise`` request: who is addressed and what is being asked."""

    recipients: tuple[str, ...]
    question: str


@dataclass(frozen=True)
class AdviceVerdict:
    """The synthesizer's convergence check: ``status`` is the header, ``body`` the rest."""

    status: Literal["aligned", "divergent"]
    body: str


@dataclass(frozen=True)
class AdviceResult:
    """Everything collected during one advice round."""

    status: Literal["aligned", "divergent", "shortfall", "cancelled"]
    recipients: tuple[str, ...]
    synthesizer: str
    blind_replies: dict[str, str] = field(default_factory=dict)
    check_verdict: AdviceVerdict | None = None
    exchange_replies: dict[str, str] = field(default_factory=dict)
    final_summary: str | None = None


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


def _roster(agent: str, participants: Sequence[str], host: str) -> str:
    names = ", ".join(f"@{name}" for name in participants)
    return (
        f"You are @{agent}, taking part in a live local group chat with a human who is "
        f"present and reading along, and with {names}. This is advisory, read-only "
        f"framing: give advice only, do not edit files, and do not use {host} to relay "
        "this reply because the group-chat relay handles delivery."
    )


def _labelled(replies: Mapping[str, str]) -> str:
    return "\n\n".join(f"[@{name}]\n{text}" for name, text in replies.items())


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
) -> str:
    """Prompt one seat for an independent first-pass answer without seeing peers' replies."""
    return _wrap(
        token,
        _roster(agent, participants, host)
        + "\n\nThe human has asked the room for advice. This is the blind first pass: the "
        "other participants' answers are withheld from you until everyone has answered, "
        "so reason independently rather than guessing what peers will say.\n\n"
        f"Question from the human:\n\n{question}\n\n"
        f"Lead with your recommendation, then the key reasons. Keep the reply under about "
        f"{ADVICE_REPLY_WORD_BUDGET} words unless detail was requested.",
    )


def build_advice_check_prompt(
    synthesizer: str,
    question: str,
    participants: Sequence[str],
    blind_replies: Mapping[str, str],
    token: str,
    host: str = "Herdr",
) -> str:
    """Prompt the synthesizer seat to judge whether the blind replies converge."""
    return _wrap(
        token,
        _roster(synthesizer, participants, host)
        + "\n\nYou are the synthesizer for an advice round. The human asked:\n\n"
        f"{question}\n\nBlind first-pass replies from the participants:\n\n"
        f"{_labelled(blind_replies)}\n\n"
        "Decide whether these replies substantially agree on the core recommendation. "
        f"Reply with the exact first line {ALIGNED} followed by a concise shared "
        "recommendation and any minor caveats when they agree, or the exact first line "
        f"{DIVERGENT} followed by 1 to 3 concrete numbered points of disagreement when "
        "they differ materially. The first line must be exactly one of those two words "
        "in uppercase with nothing else on it.",
    )


def build_advice_exchange_prompt(
    agent: str,
    question: str,
    blind_replies: Mapping[str, str],
    divergence_summary: str,
    token: str,
    participants: Sequence[str],
    host: str = "Herdr",
) -> str:
    """Prompt one seat for the single exchange round held only when replies diverge."""
    return _wrap(
        token,
        _roster(agent, participants, host)
        + "\n\nThe human asked:\n\n"
        f"{question}\n\nThe blind first-pass replies were:\n\n{_labelled(blind_replies)}\n\n"
        "The synthesizer judged these replies divergent on these points:\n\n"
        f"{divergence_summary}\n\n"
        "This is the single exchange round. Respond only to the named disagreements: "
        "defend, challenge, or refine the positions with concrete reasons or evidence. "
        "Do not cave politely merely to match your peers; if you still disagree, say so "
        "and why. The human is present and will decide.",
    )


def build_advice_final_prompt(
    synthesizer: str,
    question: str,
    participants: Sequence[str],
    blind_replies: Mapping[str, str],
    exchange_replies: Mapping[str, str],
    token: str,
    host: str = "Herdr",
) -> str:
    """Prompt the synthesizer seat for the final summary left for the human."""
    return _wrap(
        token,
        _roster(synthesizer, participants, host)
        + "\n\nYou are the synthesizer for an advice round. The human asked:\n\n"
        f"{question}\n\nBlind first-pass replies:\n\n{_labelled(blind_replies)}\n\n"
        f"Exchange-round replies:\n\n{_labelled(exchange_replies)}\n\n"
        "State what resolved during the exchange and clearly present any remaining split "
        "for the human to decide. Do not force a fake consensus; if seats still "
        "disagree, lay out both sides plainly.",
    )


def parse_advice_verdict(reply: str) -> AdviceVerdict:
    """Read the synthesizer's header; anything ambiguous fails safe to ``divergent``."""
    lines = reply.strip().splitlines()
    if not lines:
        return AdviceVerdict(status="divergent", body="")
    header, *rest = lines
    body = "\n".join(rest).strip()
    if header.strip() == ALIGNED:
        return AdviceVerdict(status="aligned", body=body)
    if header.strip() == DIVERGENT:
        return AdviceVerdict(status="divergent", body=body)
    return AdviceVerdict(status="divergent", body=reply.strip())


def _non_empty(replies: Mapping[str, str], order: Sequence[str]) -> dict[str, str]:
    """Keep only addressed seats whose stripped reply is non-empty, in recipient order."""
    kept: dict[str, str] = {}
    for name in order:
        text = str(replies.get(name, "") or "").strip()
        if text:
            kept[name] = text
    return kept


def _validate_round_inputs(recipients: Sequence[str], question: str) -> tuple[str, ...]:
    names = tuple(recipients)
    if len(set(names)) < 2:
        raise AdviceError("Advice mode needs at least two participants")
    if not question.strip():
        raise AdviceError("Advice mode needs a question")
    return names


def run_advice_round(
    question: str,
    recipients: Sequence[str],
    synthesizer: str,
    *,
    run_blind: Callable[[tuple[str, ...]], Mapping[str, str]],
    run_check: Callable[[str, Mapping[str, str]], str],
    run_exchange: Callable[[tuple[str, ...], Mapping[str, str], str], Mapping[str, str]],
    run_final: Callable[[str, Mapping[str, str], Mapping[str, str]], str],
    is_cancelled: Callable[[], bool] | None = None,
) -> AdviceResult:
    """Run one advice round through the injected callbacks, stopping on cancellation.

    Cancellation is checked before the blind pass and after every later phase so a
    cancelled round never invokes the next callback.
    """
    names = _validate_round_inputs(recipients, question)
    cancelled = is_cancelled or (lambda: False)
    result = AdviceResult(status="cancelled", recipients=names, synthesizer=synthesizer)
    if cancelled():
        return result

    blind_replies = _non_empty(run_blind(names), names)
    result = AdviceResult(
        status="cancelled", recipients=names, synthesizer=synthesizer, blind_replies=blind_replies
    )
    if cancelled():
        return result
    if len(blind_replies) < 2:
        return AdviceResult(
            status="shortfall",
            recipients=names,
            synthesizer=synthesizer,
            blind_replies=blind_replies,
        )

    verdict = parse_advice_verdict(run_check(synthesizer, blind_replies))
    result = AdviceResult(
        status="cancelled",
        recipients=names,
        synthesizer=synthesizer,
        blind_replies=blind_replies,
        check_verdict=verdict,
    )
    if cancelled():
        return result
    if verdict.status == "aligned":
        return AdviceResult(
            status="aligned",
            recipients=names,
            synthesizer=synthesizer,
            blind_replies=blind_replies,
            check_verdict=verdict,
            exchange_replies={},
            final_summary=verdict.body,
        )

    active = tuple(name for name in names if name in blind_replies)
    exchange_replies = _non_empty(run_exchange(active, blind_replies, verdict.body), active)
    result = AdviceResult(
        status="cancelled",
        recipients=names,
        synthesizer=synthesizer,
        blind_replies=blind_replies,
        check_verdict=verdict,
        exchange_replies=exchange_replies,
    )
    if cancelled():
        return result

    final_text = run_final(synthesizer, blind_replies, exchange_replies).strip()
    if cancelled():
        return result
    return AdviceResult(
        status="divergent",
        recipients=names,
        synthesizer=synthesizer,
        blind_replies=blind_replies,
        check_verdict=verdict,
        exchange_replies=exchange_replies,
        final_summary=final_text,
    )
