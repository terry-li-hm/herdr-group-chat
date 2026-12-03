"""Acceptance assays: a Pi participant's route receipt names its account
surface, proven by `pi auth check`, so a peer bound by a disclosure rule can
read the receipt instead of touring the constitution before its first
protected read.
"""

from __future__ import annotations

import json
import sys

import pytest
from test_herdr_group_chat import ChatError

relay = sys.modules["herdr_group_chat"].__dict__
load_profile_receipt = relay["load_profile_receipt"]
profile_receipt_body = relay["profile_receipt_body"]

BASE_ENTRY = {
    "role": "astra",
    "target": "astra-peer",
    "harness": "pi",
    "model": "gpt-6-astra",
    "effort": "high",
    "provider": "openai-codex",
    "verification": "native-ui verified",
    "evidence": "pi-session",
}
FABLE_ENTRY = {
    "role": "fable",
    "target": "fable-peer",
    "harness": "claude",
    "model": "fable",
    "effort": "high",
    "verification": "native-ui verified",
    "evidence": "process-argv",
}
AGENTS = {"astra": "astra-peer", "fable": "fable-peer"}


def _env(entries: list[dict]) -> dict[str, str]:
    payload = {"profile": "astra-fable", "verified": entries}
    return {relay["PROFILE_RECEIPT_ENV"]: json.dumps(payload)}


def test_receipt_accepts_an_account_field_and_renders_it_after_provider() -> None:
    entry = {**BASE_ENTRY, "account": "pi auth check ready"}
    payload = load_profile_receipt("astra-fable", AGENTS, _env([entry, FABLE_ENTRY]))
    body = profile_receipt_body(payload)
    assert "provider openai-codex · account pi auth check ready · target astra-peer" in body
    assert body.count("account ") == 1  # fable carries no account field


def test_receipt_without_an_account_field_still_loads_and_renders_as_before() -> None:
    payload = load_profile_receipt("astra-fable", AGENTS, _env([BASE_ENTRY, FABLE_ENTRY]))
    assert "account" not in profile_receipt_body(payload)


@pytest.mark.parametrize("bad", ["", 7, None])
def test_receipt_rejects_an_empty_or_non_string_account(bad: object) -> None:
    entry = {**BASE_ENTRY, "account": bad}
    with pytest.raises(ChatError, match="invalid"):
        load_profile_receipt("astra-fable", AGENTS, _env([entry, FABLE_ENTRY]))
