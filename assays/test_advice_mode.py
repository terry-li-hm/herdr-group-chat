"""Unit and integration tests for the natural Cumora-inspired advice mode."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from advice_mode import (
    ADVICE_FOLLOWUP_WORD_BUDGET,
    ADVICE_REPLY_WORD_BUDGET,
    NO_COMMENT_REPLY,
    AdviceError,
    AdviceMessage,
    FollowupDecision,
    build_advice_blind_prompt,
    build_advice_followup_prompt,
    parse_advice_command,
    parse_followup_reply,
    run_advice_round,
    should_route_plain_to_advice,
)

TOKEN = "0123456789abcdef0123456789abcdef"  # noqa: S105 - synthetic reply marker token
ROSTER = ("alpha", "beta", "gamma")


def _load_script(name: str, filename: str):
    script_path = Path(__file__).resolve().parents[1] / filename
    loader = SourceFileLoader(name, str(script_path))
    spec = spec_from_loader(loader.name, loader)
    assert spec is not None
    module = module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


def forbidden_prompt_failures(self: unittest.TestCase, prompt: str) -> None:
    """Every advice prompt must keep the marker, human-present and read-only contract."""
    self.assertIn(f"HGCHAT_REPLY_BEGIN {TOKEN}\n", prompt)
    self.assertIn(f"HGCHAT_REPLY_END {TOKEN}\n", prompt)
    lowered = prompt.lower()
    self.assertIn("human", lowered)
    self.assertIn("present", lowered)
    self.assertNotIn("is away", lowered)
    self.assertNotIn("unattended", lowered)
    self.assertIn("do not edit files", lowered)
    for phrase in ("please edit", "apply the patch", "write the file", "modify the file"):
        self.assertNotIn(phrase, lowered)
    self.assertIn("do not use herdr to relay", lowered)


class ParseAdviceCommandTests(unittest.TestCase):
    def test_defaults_to_all_participants_when_no_mention(self) -> None:
        spec = parse_advice_command("Should we ship now?", ROSTER)
        self.assertEqual(spec.recipients, ROSTER)
        self.assertEqual(spec.question, "Should we ship now?")

    def test_explicit_mentions_preserve_mention_order_and_take_rest_as_question(self) -> None:
        spec = parse_advice_command("@gamma,@alpha Should we ship now?", ROSTER)
        self.assertEqual(spec.recipients, ("gamma", "alpha"))
        self.assertEqual(spec.question, "Should we ship now?")

    def test_all_mention_expands_to_roster_order(self) -> None:
        spec = parse_advice_command("@all Should we ship now?", ROSTER)
        self.assertEqual(spec.recipients, ROSTER)

    def test_slash_prefix_is_stripped_with_and_without_mentions(self) -> None:
        self.assertEqual(parse_advice_command("/advise Ship?", ROSTER).question, "Ship?")
        spec = parse_advice_command("/advise @alpha,@beta Ship?", ROSTER)
        self.assertEqual(spec.recipients, ("alpha", "beta"))
        self.assertEqual(spec.question, "Ship?")
        self.assertEqual(
            parse_advice_command("/ADVISE @beta,@gamma Ship?", ROSTER).recipients,
            ("beta", "gamma"),
        )
        self.assertEqual(
            parse_advice_command("/adviselement Ship?", ROSTER).question,
            "/adviselement Ship?",
        )

    def test_handles_are_case_insensitive_and_resolve_to_roster_spelling(self) -> None:
        spec = parse_advice_command("@BETA, @ALPHA Ship?", ROSTER)
        self.assertEqual(spec.recipients, ("beta", "alpha"))

    def test_duplicate_mentions_are_deduplicated_keeping_first_seen_order(self) -> None:
        spec = parse_advice_command("@beta,@alpha,@beta Ship?", ROSTER)
        self.assertEqual(spec.recipients, ("beta", "alpha"))

    def test_empty_question_is_rejected(self) -> None:
        with self.assertRaises(AdviceError):
            parse_advice_command("@alpha,@beta   ", ROSTER)
        with self.assertRaises(AdviceError):
            parse_advice_command("/advise", ROSTER)

    def test_unknown_handle_is_rejected(self) -> None:
        with self.assertRaises(AdviceError):
            parse_advice_command("@alpha,@delta Ship?", ROSTER)

    def test_malformed_mention_token_is_rejected(self) -> None:
        for bad in ("@alpha,", "@", "@,", "@alpha,,@beta"):
            with self.subTest(token=bad), self.assertRaises(AdviceError):
                parse_advice_command(f"{bad} Ship?", ROSTER)

    def test_single_seat_mention_is_rejected(self) -> None:
        with self.assertRaises(AdviceError):
            parse_advice_command("@alpha Ship?", ROSTER)

    def test_one_participant_room_is_rejected(self) -> None:
        with self.assertRaises(AdviceError):
            parse_advice_command("Ship?", ("solo",))

    def test_mixed_all_mention_expands_to_roster_and_comma_space_stays_strict(self) -> None:
        spec = parse_advice_command("@alpha,@all Should we ship?", ROSTER)
        self.assertEqual(spec.recipients, ROSTER)
        self.assertEqual(spec.question, "Should we ship?")
        with self.assertRaises(AdviceError):
            parse_advice_command("@alpha @beta Should we ship?", ROSTER)


class PlainRoutingTests(unittest.TestCase):
    def test_plain_questions_and_multi_mentions_route_to_advice(self) -> None:
        self.assertTrue(should_route_plain_to_advice("Should we ship now?", ROSTER))
        self.assertTrue(should_route_plain_to_advice("@all Should we ship now?", ROSTER))
        self.assertTrue(should_route_plain_to_advice("@alpha,@gamma Should we ship?", ROSTER))

    def test_slash_commands_and_single_seat_mentions_stay_out_of_advice(self) -> None:
        for text in (
            "",
            "   ",
            "/help",
            "/mode chat",
            "/task @alpha check tests",
            "@alpha clarify your second point",
            "@unknown hello",
            "@alpha,@beta",
        ):
            with self.subTest(text=text):
                self.assertFalse(should_route_plain_to_advice(text, ROSTER))

    def test_single_seat_room_never_routes_plain_to_advice(self) -> None:
        self.assertFalse(should_route_plain_to_advice("Should we ship?", ("solo",)))


class PromptBuilderTests(unittest.TestCase):
    def test_blind_prompt_withholds_peers_and_optionally_includes_prior_context(self) -> None:
        prompt = build_advice_blind_prompt("alpha", "Ship?", TOKEN, ROSTER)
        forbidden_prompt_failures(self, prompt)
        self.assertIn("Ship?", prompt)
        self.assertIn("@alpha", prompt)
        self.assertIn("withheld", prompt)
        self.assertIn("Lead with your recommendation", prompt)
        self.assertIn(str(ADVICE_REPLY_WORD_BUDGET), prompt)
        self.assertNotIn("Earlier room messages", prompt)

        with_context = build_advice_blind_prompt(
            "alpha", "Next question?", TOKEN, ROSTER, prior_context="[beta] Earlier caveat."
        )
        self.assertIn("Earlier room messages since your last turn:", with_context)
        self.assertIn("[beta] Earlier caveat.", with_context)

    def test_followup_prompt_marks_only_unseen_peer_messages_new(self) -> None:
        messages = (
            AdviceMessage(seq=1, speaker="alpha", body="Ship Friday.", phase="blind"),
            AdviceMessage(seq=2, speaker="beta", body="Wait for tests.", phase="blind"),
            AdviceMessage(seq=3, speaker="gamma", body="Split release.", phase="followup"),
        )
        prompt = build_advice_followup_prompt(
            "alpha",
            "Ship?",
            messages,
            unread_after_seq=2,
            token=TOKEN,
            participants=ROSTER,
            followup_round=2,
            max_followup_rounds=3,
        )
        forbidden_prompt_failures(self, prompt)
        self.assertIn("Follow-up pass 2 of 3.", prompt)
        self.assertIn("[#1 @alpha (initial)]\nShip Friday.", prompt)
        self.assertIn("[#2 @beta (initial)]\nWait for tests.", prompt)
        self.assertIn("[#3 @gamma (follow-up NEW)]\nSplit release.", prompt)
        self.assertIn(NO_COMMENT_REPLY, prompt)
        self.assertIn("Do not cave politely", prompt)
        self.assertIn(str(ADVICE_FOLLOWUP_WORD_BUDGET), prompt)


class ParseFollowupReplyTests(unittest.TestCase):
    def test_pass_variants_and_empty_replies_resolve_to_pass(self) -> None:
        for reply, expected_reason in (
            ("PASS", "pass"),
            ("  pass  ", "pass"),
            ("PASS.", "pass"),
            ("PASS\nNothing further to add.", "pass"),
            ("", "empty"),
            ("   \n\t", "empty"),
        ):
            with self.subTest(reply=reply):
                self.assertEqual(
                    parse_followup_reply(reply),
                    FollowupDecision(action="pass", reason=expected_reason),
                )

    def test_normal_sentence_starting_with_pass_is_not_treated_as_pass(self) -> None:
        decision = parse_followup_reply("Pass the timeout flag directly to the worker.")
        self.assertEqual(decision.action, "comment")
        self.assertEqual(decision.body, "Pass the timeout flag directly to the worker.")

    def test_verbatim_peer_duplicate_is_held_as_pass(self) -> None:
        peers = (
            AdviceMessage(
                seq=2,
                speaker="beta",
                body="Wait  for\nintegration tests.",
                phase="blind",
            ),
        )
        decision = parse_followup_reply("Wait for integration tests.", peer_messages=peers)
        self.assertEqual(decision, FollowupDecision(action="pass", reason="duplicate"))


class RunAdviceRoundTests(unittest.TestCase):
    def setUp(self) -> None:
        self.blind = {"alpha": "Ship Friday.", "beta": "Wait for tests.", "gamma": "Ship small."}

    def test_all_pass_in_first_cycle_settles_with_zero_followups(self) -> None:
        seen_calls: list[tuple[str, int, int]] = []

        def run_followup(seat, messages, unread_after, round_index):
            seen_calls.append((seat, unread_after, round_index))
            return "PASS"

        result = run_advice_round(
            "Ship?",
            ROSTER,
            run_blind=lambda recipients: self.blind,
            run_followup=run_followup,
        )
        self.assertEqual(result.status, "settled")
        self.assertEqual(result.rounds_run, 1)
        self.assertEqual(result.followup_messages, ())
        self.assertEqual(result.passed_seats, ROSTER)
        self.assertEqual(seen_calls, [("alpha", 0, 1), ("beta", 0, 1), ("gamma", 0, 1)])

    def test_sequential_followup_shows_live_peer_comment_and_stops_without_reasking_author(
        self,
    ) -> None:
        seen_seqs: list[tuple[str, tuple[int, ...], int]] = []

        def run_followup(seat, messages, unread_after, round_index):
            seen_seqs.append((seat, tuple(item.seq for item in messages), unread_after))
            if seat == "alpha" and round_index == 1:
                return "Good point on tests; ship behind a flag Friday."
            return "PASS"

        result = run_advice_round(
            "Ship?",
            ROSTER,
            run_blind=lambda recipients: self.blind,
            run_followup=run_followup,
        )
        self.assertEqual(result.status, "settled")
        self.assertEqual(result.rounds_run, 1)
        self.assertEqual(len(result.followup_messages), 1)
        self.assertEqual(result.followup_messages[0].speaker, "alpha")
        self.assertEqual(result.followup_messages[0].seq, 4)
        # Beta and gamma see alpha's seq 4 immediately; alpha is never re-prompted.
        self.assertEqual(
            seen_seqs,
            [
                ("alpha", (1, 2, 3), 0),
                ("beta", (1, 2, 3, 4), 0),
                ("gamma", (1, 2, 3, 4), 0),
            ],
        )
        self.assertEqual(result.passed_seats, ("beta", "gamma"))

    def test_seat_that_passed_wakes_in_next_cycle_when_later_peer_comments(self) -> None:
        calls: list[tuple[str, int, int]] = []

        def run_followup(seat, messages, unread_after, round_index):
            calls.append((seat, unread_after, round_index))
            if seat == "beta" and round_index == 1:
                return "Wait until Monday so support is staffed."
            return "PASS"

        result = run_advice_round(
            "Ship?",
            ROSTER,
            run_blind=lambda recipients: self.blind,
            run_followup=run_followup,
        )
        self.assertEqual(result.status, "settled")
        self.assertEqual(result.rounds_run, 2)
        # Round 1: alpha passes (seen=3), beta posts seq 4, gamma sees seq 4 and passes.
        # Round 2: only alpha has unseen peer msg (seq 4 > 3), wakes, passes -> settled immediately.
        self.assertEqual(
            calls,
            [
                ("alpha", 0, 1),
                ("beta", 0, 1),
                ("gamma", 0, 1),
                ("alpha", 3, 2),
            ],
        )

    def test_verbatim_duplicate_is_held_and_counted(self) -> None:
        def run_followup(seat, messages, unread_after, round_index):
            if seat == "alpha":
                return "Wait for tests."
            return "PASS"

        result = run_advice_round(
            "Ship?",
            ROSTER,
            run_blind=lambda recipients: self.blind,
            run_followup=run_followup,
        )
        self.assertEqual(result.status, "settled")
        self.assertEqual(result.duplicates_held, 1)
        self.assertEqual(result.followup_messages, ())

    def test_cap_stops_continuous_discussion_cleanly(self) -> None:
        counter = 0

        def run_followup(seat, messages, unread_after, round_index):
            nonlocal counter
            counter += 1
            return f"{seat} adds new point #{counter}."

        result = run_advice_round(
            "Ship?",
            ROSTER,
            run_blind=lambda recipients: self.blind,
            run_followup=run_followup,
            max_followup_rounds=2,
        )
        self.assertEqual(result.status, "capped")
        self.assertEqual(result.rounds_run, 2)
        self.assertEqual(len(result.followup_messages), 6)

    def test_failed_followup_seat_is_dropped_from_later_cycles(self) -> None:
        calls: list[tuple[str, int]] = []

        def run_followup(seat, messages, unread_after, round_index):
            calls.append((seat, round_index))
            if seat == "beta":
                return None
            if seat == "alpha" and round_index == 1:
                return "Alpha refines timeline."
            return "PASS"

        result = run_advice_round(
            "Ship?",
            ROSTER,
            run_blind=lambda recipients: self.blind,
            run_followup=run_followup,
        )
        self.assertEqual(result.status, "settled")
        self.assertEqual(calls, [("alpha", 1), ("beta", 1), ("gamma", 1)])

    def test_shortfall_and_cancellation_and_validation(self) -> None:
        self.assertEqual(
            run_advice_round(
                "Ship?",
                ROSTER,
                run_blind=lambda recipients: {"alpha": "Only one."},
                run_followup=lambda *args: "should not run",
            ).status,
            "shortfall",
        )
        self.assertEqual(
            run_advice_round(
                "Ship?",
                ROSTER,
                run_blind=lambda recipients: self.blind,
                run_followup=lambda *args: "should not run",
                is_cancelled=lambda: True,
            ).status,
            "cancelled",
        )
        with self.assertRaises(AdviceError):
            run_advice_round(
                "Ship?",
                ROSTER,
                run_blind=lambda recipients: self.blind,
                run_followup=lambda *args: "PASS",
                max_followup_rounds=-1,
            )


class GroupChatNaturalAdviceIntegrationTests(unittest.TestCase):
    """Exercise natural advice rounds, multi-turn continuity, and default advice mode."""

    def test_settled_and_capped_rounds_with_multi_question_continuity(self) -> None:
        core = _load_script("herdr_group_chat_advise_test_core", "herdr-group-chat")

        class FakeClient:
            def __init__(self, followup_script) -> None:
                self.followup_script = followup_script
                self.calls: list[tuple[str, str]] = []

            def live_targets(self) -> set[str]:
                return {"astra", "opus", "neon"}

            def turn(self, target, prompt, timeout_ms, cancel_event, agent_label=None):
                self.calls.append((target, prompt))
                if "Follow-up pass " in prompt:
                    return ("done", self.followup_script(target, prompt))
                return ("done", f"{target} initial answer")

        with tempfile.TemporaryDirectory() as tmp:
            # 1. Settled round: astra adds one follow-up, opus and neon pass -> stops cleanly.
            settled_client = FakeClient(
                lambda seat, prompt: (
                    "Astra adds one caveat." if seat == "astra" else "PASS"
                )
            )
            with core.Transcript(Path(tmp), "advise-settled") as transcript:
                chat = core.GroupChat(
                    transcript,
                    {"astra": "astra", "opus": "opus", "neon": "neon"},
                    settled_client,
                    synthesizer="opus",
                    default_mode="advice",
                )
                review = chat.advise("Should we ship the small slice?")
                self.assertEqual(review.terminal_outcome, "settled")
                self.assertEqual(len(settled_client.calls), 6)
                items = transcript.read()
                kinds = [item.get("kind") for item in items]
                self.assertEqual(kinds.count("advice_blind"), 3)
                self.assertEqual(kinds.count("advice_followup"), 1)
                self.assertEqual(kinds[-1], "advice_status")
                self.assertEqual(items[-1]["meta"]["status"], "settled")

            # 2. Capped round -> next question carries unseen final follow-up via prior_context.
            turn_n = 0

            def noisy_followups(seat, prompt):
                nonlocal turn_n
                turn_n += 1
                return f"{seat} extra point {turn_n}"

            capped_client = FakeClient(noisy_followups)
            with core.Transcript(Path(tmp), "advise-capped") as transcript:
                chat = core.GroupChat(
                    transcript,
                    {"astra": "astra", "opus": "opus", "neon": "neon"},
                    capped_client,
                    synthesizer="opus",
                    default_mode="advice",
                    advice_max_followups=1,
                )
                first = chat.advise("First question?")
                self.assertEqual(first.terminal_outcome, "capped")
                capped_client.calls.clear()
                second = chat.advise("Second question?")
                self.assertEqual(second.terminal_outcome, "capped")
                blind_prompts = {
                    seat: prompt
                    for seat, prompt in capped_client.calls[:3]
                }
                # Neon spoke last in round 1 (point 3); astra and opus must receive it in Q2.
                self.assertIn("neon extra point 3", blind_prompts["astra"])
                self.assertIn("neon extra point 3", blind_prompts["opus"])
                self.assertNotIn("neon extra point 3", blind_prompts["neon"])

    def test_hc_group_chat_roster_and_once_default_advice_mode(self) -> None:
        adapter = _load_script("hc_group_chat_advice_test_adapter", "hc-group-chat")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            roster_path = tmp_path / "roster.json"
            roster_payload = {
                "version": 1,
                "room": "adv-live",
                "synthesizer": "astra",
                "receipt": "astra synthetic fp=abc",
                "default_mode": "advice",
                "advice_max_followups": 2,
                "seats": [
                    {
                        "handle": "astra",
                        "mode": "oneshot",
                        "kind": "command",
                        "argv": ["/bin/echo", "hi"],
                        "cwd": str(tmp_path),
                        "env": {},
                        "preflight": [],
                        "timeout_ms": 5000,
                        "preamble": "brief",
                    },
                    {
                        "handle": "neon",
                        "mode": "oneshot",
                        "kind": "command",
                        "argv": ["/bin/echo", "hi"],
                        "cwd": str(tmp_path),
                        "env": {},
                        "preflight": [],
                        "timeout_ms": 5000,
                        "preamble": "brief",
                    },
                ],
            }
            roster_path.write_text(json.dumps(roster_payload), encoding="utf-8")
            roster_path.chmod(0o600)
            roster = adapter.load_roster(roster_path)
            self.assertEqual(roster.default_mode, "advice")
            self.assertEqual(roster.advice_max_followups, 2)

            # Invalid default_mode must fail closed.
            bad_path = tmp_path / "bad-roster.json"
            roster_payload["default_mode"] = "bogus"
            bad_path.write_text(json.dumps(roster_payload), encoding="utf-8")
            bad_path.chmod(0o600)
            with self.assertRaises(adapter.ChatError):
                adapter.load_roster(bad_path)

            # Verify _once routes plain questions to advice and @single to dispatch.
            class RecordingClient:
                def __init__(self) -> None:
                    self.calls: list[tuple[str, str]] = []

                def live_targets(self) -> set[str]:
                    return {"astra", "neon"}

                def turn(
                    self, target, prompt, timeout_ms=None, cancel_event=None, agent_label=None
                ):
                    self.calls.append((target, prompt))
                    if "Follow-up pass " in prompt:
                        return ("done", "PASS")
                    return ("done", f"{target} says ok")

            client = RecordingClient()
            with adapter.Transcript(tmp_path, "adv-once") as transcript:
                chat = adapter.core.GroupChat(
                    transcript,
                    {"astra": "astra", "neon": "neon"},
                    client,
                    synthesizer="astra",
                    default_mode="advice",
                    advice_max_followups=2,
                )
                adapter._once(chat, "Plain question without slash command?")
                kinds = [item.get("kind") for item in transcript.read()]
                self.assertIn("advice_question", kinds)
                self.assertEqual(kinds.count("advice_blind"), 2)

                before = len(transcript.read())
                adapter._once(chat, "@astra just one quick question")
                after_items = transcript.read()[before:]
                self.assertEqual(after_items[0]["kind"], "message")
                self.assertEqual(after_items[0]["recipients"], ["astra"])

    def test_mode_local_command_toggles_default_mode(self) -> None:
        core = _load_script("herdr_group_chat_mode_test_core", "herdr-group-chat")

        class DummyClient:
            def live_targets(self) -> set[str]:
                return {"astra", "opus"}

        with (
            tempfile.TemporaryDirectory() as tmp,
            core.Transcript(Path(tmp), "mode-room") as transcript,
        ):
            chat = core.GroupChat(
                transcript,
                {"astra": "astra", "opus": "opus"},
                DummyClient(),
                synthesizer="astra",
            )
            self.assertEqual(chat.default_mode, "chat")
            self.assertIn("chat", core.handle_local_command("/mode", chat))
            self.assertIn("advice", core.handle_local_command("/mode advice", chat))
            self.assertEqual(chat.default_mode, "advice")
            self.assertTrue(core.focus_label(chat).startswith("Advice · "))
            self.assertIn("chat", core.handle_local_command("/mode chat", chat))
            self.assertEqual(chat.default_mode, "chat")

    def test_tui_default_advice_routes_plain_question_without_intent_stall(self) -> None:
        import time

        core = _load_script("herdr_group_chat_tui_advice_test_core", "herdr-group-chat")

        class FakeScreen:
            def getmaxyx(self) -> tuple[int, int]:
                return (24, 100)

            def erase(self) -> None:
                pass

            def addnstr(self, *_args, **_kwargs) -> None:
                pass

            def move(self, *_args, **_kwargs) -> None:
                pass

            def refresh(self) -> None:
                pass

        class ScriptedKeys:
            def __init__(self, text: str, transcript) -> None:
                self._chars = [*text, "\n"]
                self._transcript = transcript
                self._deadline = time.monotonic() + 5.0

            def read(self):
                if self._chars:
                    return self._chars.pop(0)
                if any(
                    item.get("kind") == "advice_status"
                    for item in self._transcript.read()
                ):
                    return "\x03"
                if time.monotonic() > self._deadline:
                    return "\x03"
                time.sleep(0.02)
                return None

        class FastClient:
            def live_targets(self) -> set[str]:
                return {"astra", "opus"}

            def states(self) -> dict[str, str]:
                return {"astra": "idle", "opus": "idle"}

            def turn(self, target, prompt, timeout_ms, cancel_event, agent_label=None):
                if "Follow-up pass " in prompt:
                    return ("done", "PASS")
                return ("done", f"{target} quick advice")

        with (
            tempfile.TemporaryDirectory() as tmp,
            core.Transcript(Path(tmp), "tui-advice") as transcript,
        ):
            transcript.set_intent_enabled(True)
            chat = core.GroupChat(
                transcript,
                {"astra": "astra", "opus": "opus"},
                FastClient(),
                synthesizer="astra",
                default_mode="advice",
            )
            # Contains "review" which would trigger intent proposal in ordinary chat mode.
            keys = ScriptedKeys("Please review whether we should ship now?", transcript)
            core._run_tui_loop(FakeScreen(), keys, chat, "tui-advice")
            items = transcript.read()
            kinds = [item.get("kind") for item in items]
            self.assertNotIn("intent", kinds)
            self.assertIn("advice_question", kinds)
            self.assertEqual(kinds.count("advice_blind"), 2)
            self.assertIn("advice_status", kinds)


if __name__ == "__main__":
    unittest.main()
