"""Unit tests for the pure-stdlib advice mode module."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from advice_mode import (
    ADVICE_REPLY_WORD_BUDGET,
    AdviceError,
    AdviceVerdict,
    build_advice_blind_prompt,
    build_advice_check_prompt,
    build_advice_exchange_prompt,
    build_advice_final_prompt,
    parse_advice_command,
    parse_advice_verdict,
    run_advice_round,
)

TOKEN = "0123456789abcdef0123456789abcdef"  # noqa: S105 - synthetic reply marker token
ROSTER = ("alpha", "beta", "gamma")


def forbidden_prompt_failures(self: unittest.TestCase, prompt: str) -> None:
    """Every advice prompt must keep the marker, human-present and read-only contract."""
    self.assertIn(f"HGCHAT_REPLY_BEGIN {TOKEN}\n", prompt)
    self.assertIn(f"HGCHAT_REPLY_END {TOKEN}\n", prompt)
    lowered = prompt.lower()
    self.assertIn("human", lowered)
    self.assertIn("present", lowered)
    self.assertNotIn("is away", lowered)
    self.assertNotIn("unattended", lowered)
    # Advice is read-only: the prompt must forbid editing and never invite it.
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


class PromptBuilderTests(unittest.TestCase):
    def test_blind_prompt_withholds_peers_and_leads_with_recommendation(self) -> None:
        prompt = build_advice_blind_prompt("alpha", "Ship?", TOKEN, ROSTER)
        forbidden_prompt_failures(self, prompt)
        self.assertIn("Ship?", prompt)
        self.assertIn("@alpha", prompt)
        self.assertIn("withheld", prompt)
        self.assertIn("Lead with your recommendation", prompt)
        self.assertIn(str(ADVICE_REPLY_WORD_BUDGET), prompt)

    def test_check_prompt_states_verdict_contract_and_includes_all_blind_replies(self) -> None:
        replies = {"alpha": "Ship Friday.", "beta": "Wait for tests."}
        prompt = build_advice_check_prompt("gamma", "Ship?", ROSTER, replies, TOKEN)
        forbidden_prompt_failures(self, prompt)
        self.assertIn("ALIGNED", prompt)
        self.assertIn("DIVERGENT", prompt)
        self.assertIn("[@alpha]\nShip Friday.", prompt)
        self.assertIn("[@beta]\nWait for tests.", prompt)

    def test_exchange_prompt_includes_replies_summary_and_anti_conformity_guidance(self) -> None:
        replies = {"alpha": "Ship Friday.", "beta": "Wait for tests."}
        prompt = build_advice_exchange_prompt(
            "alpha", "Ship?", replies, "1. Timing of release", TOKEN, ROSTER
        )
        forbidden_prompt_failures(self, prompt)
        self.assertIn("[@alpha]\nShip Friday.", prompt)
        self.assertIn("[@beta]\nWait for tests.", prompt)
        self.assertIn("1. Timing of release", prompt)
        self.assertIn("Do not cave politely", prompt)

    def test_final_prompt_includes_blind_and_exchange_replies(self) -> None:
        prompt = build_advice_final_prompt(
            "gamma",
            "Ship?",
            ROSTER,
            {"alpha": "Ship Friday."},
            {"beta": "Agreed, Friday then."},
            TOKEN,
        )
        forbidden_prompt_failures(self, prompt)
        self.assertIn("[@alpha]\nShip Friday.", prompt)
        self.assertIn("[@beta]\nAgreed, Friday then.", prompt)
        self.assertIn("fake consensus", prompt)


class ParseAdviceVerdictTests(unittest.TestCase):
    def test_exact_aligned_header_splits_status_and_body(self) -> None:
        verdict = parse_advice_verdict("ALIGNED\nShip Friday after tests.\n")
        self.assertEqual(verdict, AdviceVerdict("aligned", "Ship Friday after tests."))

    def test_exact_divergent_header_splits_status_and_body(self) -> None:
        verdict = parse_advice_verdict("DIVERGENT\n1. Timing\n2. Risk")
        self.assertEqual(verdict, AdviceVerdict("divergent", "1. Timing\n2. Risk"))

    def test_leading_blank_lines_before_marker_are_tolerated(self) -> None:
        self.assertEqual(parse_advice_verdict("\n\n  ALIGNED\nBody").status, "aligned")

    def test_malformed_missing_or_lowercase_marker_fails_safe_to_divergent(self) -> None:
        for reply in ("", "aligned\nBody", "DIVERGENT-ish\nBody", "I think ALIGNED", "Body only"):
            with self.subTest(reply=reply):
                verdict = parse_advice_verdict(reply)
                self.assertEqual(verdict.status, "divergent")
                self.assertEqual(verdict.body, reply.strip())


class RunAdviceRoundTests(unittest.TestCase):
    def setUp(self) -> None:
        self.calls: list[str] = []
        self.blind = {"alpha": "Ship Friday.", "beta": "Wait for tests.", "gamma": "Either."}

    def _check(self, reply: str):
        def run_check(synthesizer: str, blind_replies: dict[str, str]) -> str:
            self.calls.append("check")
            return reply

        return run_check

    def _no_op_callbacks(self) -> dict:
        """Callbacks that record nothing; for rounds expected to fail validation."""
        return {
            "run_blind": lambda recipients: {},
            "run_check": self._check(""),
            "run_exchange": lambda active, blind, summary: {},
            "run_final": lambda synthesizer, blind, exchange: "",
        }

    def _run(self, **overrides) -> object:
        def run_blind(recipients):
            self.calls.append("blind")
            return self.blind

        def run_exchange(active, blind_replies, summary):
            self.calls.append("exchange")
            return {name: f"{name} refined" for name in active}

        def run_final(synthesizer, blind_replies, exchange_replies):
            self.calls.append("final")
            return "Final summary."

        callbacks = {
            "run_blind": run_blind,
            "run_check": self._check("ALIGNED\nShip Friday."),
            "run_exchange": run_exchange,
            "run_final": run_final,
        }
        callbacks.update(overrides)
        return run_advice_round("Ship?", ("alpha", "beta", "gamma"), "gamma", **callbacks)

    def test_aligned_path_skips_exchange_and_final(self) -> None:
        result = self._run()
        self.assertEqual(result.status, "aligned")
        self.assertEqual(self.calls, ["blind", "check"])
        self.assertEqual(result.exchange_replies, {})
        self.assertEqual(result.final_summary, result.check_verdict.body)
        self.assertEqual(result.final_summary, "Ship Friday.")
        self.assertEqual(result.recipients, ("alpha", "beta", "gamma"))
        self.assertEqual(result.synthesizer, "gamma")

    def test_divergent_path_runs_one_exchange_for_active_responders_then_final(self) -> None:
        self.blind = {"alpha": "Ship Friday.", "beta": "Wait for tests.", "gamma": "   \n"}
        seen: dict[str, object] = {}

        def run_exchange(active, blind_replies, summary):
            self.calls.append("exchange")
            seen["active"] = active
            seen["summary"] = summary
            return {name: f"{name} refined" for name in active}

        result = self._run(
            run_check=self._check("DIVERGENT\n1. Timing"),
            run_exchange=run_exchange,
        )
        self.assertEqual(result.status, "divergent")
        self.assertEqual(self.calls, ["blind", "check", "exchange", "final"])
        self.assertEqual(seen["active"], ("alpha", "beta"))
        self.assertEqual(seen["summary"], "1. Timing")
        self.assertEqual(result.blind_replies, {"alpha": "Ship Friday.", "beta": "Wait for tests."})
        self.assertEqual(
            result.exchange_replies,
            {"alpha": "alpha refined", "beta": "beta refined"},
        )
        self.assertEqual(result.final_summary, "Final summary.")

    def test_malformed_check_verdict_triggers_exchange_fail_safely(self) -> None:
        result = self._run(run_check=self._check("Sounds good, mostly."))
        self.assertEqual(result.status, "divergent")
        self.assertEqual(self.calls, ["blind", "check", "exchange", "final"])
        self.assertEqual(result.check_verdict.status, "divergent")

    def test_shortfall_skips_check_exchange_and_final(self) -> None:
        for blind in ({}, {"alpha": "Only one."}, {"alpha": " ", "beta": ""}):
            with self.subTest(blind=blind):
                self.calls.clear()
                self.blind = blind
                result = self._run()
                self.assertEqual(result.status, "shortfall")
                self.assertEqual(self.calls, ["blind"])
                self.assertIsNone(result.check_verdict)
                self.assertIsNone(result.final_summary)

    def test_cancellation_before_blind_stops_immediately(self) -> None:
        result = self._run(is_cancelled=lambda: True)
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(self.calls, [])
        self.assertEqual(result.blind_replies, {})

    def test_cancellation_after_blind_stops_before_check(self) -> None:
        result = self._run(is_cancelled=lambda: len(self.calls) >= 1)
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(self.calls, ["blind"])
        self.assertEqual(result.blind_replies, self.blind)
        self.assertIsNone(result.check_verdict)

    def test_cancellation_after_check_stops_before_exchange_even_when_divergent(self) -> None:
        result = self._run(
            run_check=self._check("DIVERGENT\n1. Timing"),
            is_cancelled=lambda: len(self.calls) >= 2,
        )
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(self.calls, ["blind", "check"])
        self.assertEqual(result.check_verdict.status, "divergent")
        self.assertEqual(result.exchange_replies, {})

    def test_cancellation_after_exchange_stops_before_final(self) -> None:
        result = self._run(
            run_check=self._check("DIVERGENT\n1. Timing"),
            is_cancelled=lambda: len(self.calls) >= 3,
        )
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(self.calls, ["blind", "check", "exchange"])
        # The default blind set has all three seats answered, so all three took part.
        self.assertEqual(set(result.exchange_replies), {"alpha", "beta", "gamma"})
        self.assertIsNone(result.final_summary)

    def test_cancellation_after_final_discards_final_summary(self) -> None:
        result = self._run(
            run_check=self._check("DIVERGENT\n1. Timing"),
            is_cancelled=lambda: len(self.calls) >= 4,
        )
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(self.calls, ["blind", "check", "exchange", "final"])
        self.assertIsNone(result.final_summary)

    def test_fewer_than_two_recipients_raises(self) -> None:
        for recipients in ((), ("alpha",), ("alpha", "alpha")):
            with self.subTest(recipients=recipients), self.assertRaises(AdviceError):
                run_advice_round("Ship?", recipients, "gamma", **self._no_op_callbacks())

    def test_blank_question_raises(self) -> None:
        with self.assertRaises(AdviceError):
            run_advice_round("   ", ("alpha", "beta"), "beta", **self._no_op_callbacks())


class GroupChatAdviseIntegrationTests(unittest.TestCase):
    """Exercise /advise end-to-end through GroupChat and the transcript."""

    @staticmethod
    def _load_core():
        from importlib.machinery import SourceFileLoader
        from importlib.util import module_from_spec, spec_from_loader

        core_path = Path(__file__).resolve().parents[1] / "herdr-group-chat"
        loader = SourceFileLoader("herdr_group_chat_advise_test_core", str(core_path))
        spec = spec_from_loader(loader.name, loader)
        assert spec is not None
        module = module_from_spec(spec)
        sys.modules[spec.name] = module
        loader.exec_module(module)
        return module

    def test_aligned_and_divergent_rounds_through_group_chat(self) -> None:
        import tempfile

        core = self._load_core()

        class FakeClient:
            def __init__(self, check_reply: str) -> None:
                self.check_reply = check_reply
                self.calls: list[tuple[str, str]] = []

            def live_targets(self) -> set[str]:
                return {"astra", "opus", "neon"}

            def turn(self, target, prompt, timeout_ms, cancel_event, agent_label=None):
                self.calls.append((target, prompt))
                if "exact first line ALIGNED" in prompt:
                    return ("done", self.check_reply)
                if "single exchange round" in prompt:
                    return ("done", f"{target} exchange reply")
                if "Exchange-round replies:" in prompt:
                    return ("done", "Final summary: split resolved on scope.")
                return ("done", f"{target} blind advice")

        with tempfile.TemporaryDirectory() as tmp:
            # 1. Aligned: stops after blind + check with zero exchange calls.
            aligned_client = FakeClient("ALIGNED\nAll three recommend shipping the small slice.")
            with core.Transcript(Path(tmp), "advise-aligned") as transcript:
                chat = core.GroupChat(
                    transcript,
                    {"astra": "astra", "opus": "opus", "neon": "neon"},
                    aligned_client,
                    synthesizer="opus",
                )
                review = chat.advise("@all Should we ship the small slice?")
                self.assertEqual(review.terminal_outcome, "aligned")
                self.assertEqual(len(aligned_client.calls), 4)
                kinds = [item.get("kind") for item in transcript.read()]
                self.assertIn("advice_aligned", kinds)
                self.assertNotIn("advice_exchange", kinds)

            # 2. Divergent: blind (3) + check (1) + exchange (3) + final (1) = 8 turns.
            div_client = FakeClient("DIVERGENT\n1. Scope size differs.")
            with core.Transcript(Path(tmp), "advise-divergent") as transcript:
                chat = core.GroupChat(
                    transcript,
                    {"astra": "astra", "opus": "opus", "neon": "neon"},
                    div_client,
                    synthesizer="opus",
                )
                review = chat.advise("@all Should we ship the small slice?")
                self.assertEqual(review.terminal_outcome, "divergent")
                self.assertEqual(len(div_client.calls), 8)
                kinds = [item.get("kind") for item in transcript.read()]
                self.assertEqual(kinds.count("advice_blind"), 3)
                self.assertEqual(kinds.count("advice_exchange"), 3)
                self.assertIn("advice_final", kinds)

    def test_mixed_all_mention_expands_to_roster_and_comma_space_stays_strict(self) -> None:
        spec = parse_advice_command("@alpha,@all Should we ship?", ROSTER)
        self.assertEqual(spec.recipients, ROSTER)
        self.assertEqual(spec.question, "Should we ship?")
        # Without a comma, a second @word belongs to the question, so single @alpha fails.
        with self.assertRaises(AdviceError):
            parse_advice_command("@alpha @beta Should we ship?", ROSTER)


if __name__ == "__main__":
    unittest.main()
