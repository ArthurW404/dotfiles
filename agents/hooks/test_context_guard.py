#!/usr/bin/env python3
"""Unit tests for context_guard.py."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import context_guard  # noqa: E402


def _entry_json(base: datetime, idx: int, etype: str, content: str | None = None) -> str:
    payload: dict[str, object] = {
        "step_index": idx,
        "type": etype,
        "created_at": (base + timedelta(seconds=idx)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if content is not None:
        payload["content"] = content
    return json.dumps(payload)


def _planner_json(base: datetime, idx: int, inp: int, cached: int) -> str:
    return json.dumps(
        {
            "step_index": idx,
            "type": "PLANNER_RESPONSE",
            "created_at": (base + timedelta(seconds=idx)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "input_tokens": inp,
            "cache_read_tokens": cached,
        }
    )


def _checkpoint_json(base: datetime, idx: int) -> str:
    return json.dumps(
        {
            "step_index": idx,
            "type": "CHECKPOINT",
            "created_at": (base + timedelta(seconds=idx)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "input_tokens": 29_000,
            "cache_read_tokens": 300_000,
            "content": "# Resuming from a compaction",
        }
    )


def _write_transcript(
    path: Path,
    total_steps: int,
    idle_minutes: float = 1.0,
    pad_bytes: int = 0,
) -> None:
    """Write a synthetic Antigravity transcript ending in a USER_INPUT entry."""
    base = datetime(2026, 11, 22, 1, 0, 0, tzinfo=timezone.utc)
    lines: list[str] = []
    last_idx = max(0, total_steps - 1)
    pad = ("x" * pad_bytes) if pad_bytes > 0 else ""

    for idx in range(last_idx):
        ts = (base + timedelta(seconds=idx)).strftime("%Y-%m-%dT%H:%M:%SZ")
        entry = {
            "step_index": idx,
            "type": "PLANNER_RESPONSE" if idx % 2 else "GENERIC",
            "created_at": ts,
        }
        if idx == 0 and pad:
            entry["content"] = pad
        lines.append(json.dumps(entry))

    user_ts = (base + timedelta(seconds=max(0, last_idx - 1), minutes=idle_minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines.append(
        json.dumps(
            {
                "step_index": last_idx,
                "type": "USER_INPUT",
                "created_at": user_ts,
                "content": "Next prompt",
            }
        )
    )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class TestContextGuard(unittest.TestCase):
    def test_fresh_session_is_silent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tp = root / "transcript.jsonl"
            _write_transcript(tp, total_steps=5, idle_minutes=1.0)
            res = context_guard.evaluate_payload(
                {"conversationId": "c1", "invocationNum": 0, "initialNumSteps": 5, "transcriptPath": str(tp)},
                state_dir=root / "state",
            )
            self.assertEqual(res, {})

    def test_skips_mid_turn_invocations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tp = root / "transcript.jsonl"
            _write_transcript(tp, total_steps=200, idle_minutes=1.0)
            for inv_num in (1, 2):
                res = context_guard.evaluate_payload(
                    {"conversationId": "c2", "invocationNum": inv_num, "initialNumSteps": 200, "transcriptPath": str(tp)},
                    state_dir=root / "state",
                )
                self.assertEqual(res, {})

    def test_long_session_step_threshold_and_throttling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            tp = root / "transcript.jsonl"

            _write_transcript(tp, total_steps=150, idle_minutes=1.0)
            res1 = context_guard.evaluate_payload(
                {"conversationId": "c3", "invocationNum": 0, "initialNumSteps": 150, "transcriptPath": str(tp)},
                state_dir=state_dir,
            )
            msg = res1["injectSteps"][0]["systemMessage"]
            self.assertEqual(msg["systemMessage"], "")
            md = msg["metadata"]["user_markdown"]
            self.assertIn("150 steps", md)
            self.assertIn("/compact", md)

            _write_transcript(tp, total_steps=170, idle_minutes=1.0)
            res2 = context_guard.evaluate_payload(
                {"conversationId": "c3", "invocationNum": 0, "initialNumSteps": 170, "transcriptPath": str(tp)},
                state_dir=state_dir,
            )
            self.assertEqual(res2, {})

            _write_transcript(tp, total_steps=255, idle_minutes=1.0)
            res3 = context_guard.evaluate_payload(
                {"conversationId": "c3", "invocationNum": 0, "initialNumSteps": 255, "transcriptPath": str(tp)},
                state_dir=state_dir,
            )
            self.assertIn("255 steps", res3["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])

    def test_long_session_byte_threshold(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tp = root / "transcript.jsonl"
            _write_transcript(tp, total_steps=40, idle_minutes=1.0, pad_bytes=360_000)
            res = context_guard.evaluate_payload(
                {"conversationId": "c4", "invocationNum": 0, "initialNumSteps": 40, "transcriptPath": str(tp)},
                state_dir=root / "state",
            )
            md = res["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"]
            self.assertIn("40 steps", md)
            self.assertIn("KB", md)

    def test_idle_gap_triggers_on_established_session_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            tp_small = root / "small.jsonl"
            _write_transcript(tp_small, total_steps=5, idle_minutes=60.0)
            res_small = context_guard.evaluate_payload(
                {"conversationId": "c5a", "invocationNum": 0, "initialNumSteps": 5, "transcriptPath": str(tp_small)},
                state_dir=state_dir,
            )
            self.assertEqual(res_small, {})

            tp_est = root / "established.jsonl"
            _write_transcript(tp_est, total_steps=25, idle_minutes=60.0)
            res_est = context_guard.evaluate_payload(
                {"conversationId": "c5b", "invocationNum": 0, "initialNumSteps": 25, "transcriptPath": str(tp_est)},
                state_dir=state_dir,
            )
            md = res_est["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"]
            self.assertIn("Idle 60m", md)
            self.assertIn("prompt cache", md)

    def test_deduplicates_same_user_step(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            tp = root / "transcript.jsonl"
            _write_transcript(tp, total_steps=160, idle_minutes=1.0)
            payload = {"conversationId": "c6", "initialNumSteps": 160, "transcriptPath": str(tp)}

            first = context_guard.evaluate_payload(payload, state_dir=state_dir)
            self.assertIn("injectSteps", first)

            second = context_guard.evaluate_payload(payload, state_dir=state_dir)
            self.assertEqual(second, {})

    def test_tail_read_handles_large_transcript_and_partial_first_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tp = root / "large_tail.jsonl"
            _write_transcript(tp, total_steps=30, idle_minutes=52.0, pad_bytes=75_000)
            res = context_guard.evaluate_payload(
                {"conversationId": "c7", "invocationNum": 0, "initialNumSteps": 30, "transcriptPath": str(tp)},
                state_dir=root / "state",
            )
            md = res["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"]
            self.assertIn("Idle 52m", md)

    def test_fails_open_on_missing_or_corrupt_transcript(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            res_missing = context_guard.evaluate_payload(
                {"conversationId": "c8a", "initialNumSteps": 5, "transcriptPath": str(root / "missing.jsonl")},
                state_dir=state_dir,
            )
            self.assertEqual(res_missing, {})

            corrupt = root / "corrupt.jsonl"
            corrupt.write_text("{not json\nstill broken\n", encoding="utf-8")
            res_corrupt = context_guard.evaluate_payload(
                {"conversationId": "c8b", "initialNumSteps": 5, "transcriptPath": str(corrupt)},
                state_dir=state_dir,
            )
            self.assertEqual(res_corrupt, {})

    def test_skips_reactive_system_message_wakeup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, state_dir = Path(tmp), Path(tmp) / "state"
            tp = root / "wakeup.jsonl"
            base = datetime(2026, 12, 3, 5, 30, 0, tzinfo=timezone.utc)
            lines = [_entry_json(base, 0, "USER_INPUT", "Scheduled audit"), _entry_json(base, 1, "GENERIC", "x" * 360_000)]
            lines += [_entry_json(base, i, "GENERIC") for i in range(2, 179)] + [_entry_json(base, 179, "SYSTEM_MESSAGE", "Subagent finished")]
            tp.write_text("\n".join(lines) + "\n", encoding="utf-8")

            res = context_guard.evaluate_payload(
                {"conversationId": "c9", "invocationNum": 0, "initialNumSteps": 180, "transcriptPath": str(tp)},
                state_dir=state_dir,
            )
            self.assertEqual(res, {})
            self.assertFalse((state_dir / "c9.json").exists())

            lines.append(_entry_json(base, 180, "USER_INPUT", "Follow-up"))
            tp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            res_user = context_guard.evaluate_payload(
                {"conversationId": "c9", "invocationNum": 0, "initialNumSteps": 181, "transcriptPath": str(tp)},
                state_dir=state_dir,
            )
            self.assertIn("181 steps", res_user["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])

    def test_large_user_input_and_trailing_hook_system_message(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, state_dir = Path(tmp), Path(tmp) / "state"
            tp = root / "large_user.jsonl"
            base = datetime(2026, 12, 4, 1, 0, 0, tzinfo=timezone.utc)
            lines = [_entry_json(base, i, "GENERIC") for i in range(160)]
            lines += [_entry_json(base, 160, "USER_INPUT", "y" * 70_000), _entry_json(base, 161, "SYSTEM_MESSAGE", "Hook notice")]
            tp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            res = context_guard.evaluate_payload(
                {"conversationId": "c10", "invocationNum": 0, "initialNumSteps": 162, "transcriptPath": str(tp)},
                state_dir=state_dir,
            )
            self.assertIn("162 steps", res["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])

    def test_idle_gap_ignores_intervening_system_messages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, state_dir = Path(tmp), Path(tmp) / "state"
            tp = root / "idle_sys.jsonl"
            base = datetime(2026, 12, 12, 0, 0, 0, tzinfo=timezone.utc)
            lines = [_entry_json(base, i, "PLANNER_RESPONSE" if i % 2 else "GENERIC") for i in range(25)]
            lines.append(
                json.dumps(
                    {
                        "step_index": 25,
                        "type": "SYSTEM_MESSAGE",
                        "created_at": (base + timedelta(seconds=24, minutes=59)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "content": "Background daemon exited",
                    }
                )
            )
            lines.append(
                json.dumps(
                    {
                        "step_index": 26,
                        "type": "USER_INPUT",
                        "created_at": (base + timedelta(seconds=24, minutes=60)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "content": "Back after break",
                    }
                )
            )
            tp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            res = context_guard.evaluate_payload(
                {"conversationId": "c11", "invocationNum": 0, "initialNumSteps": 27, "transcriptPath": str(tp)},
                state_dir=state_dir,
            )
            self.assertIn("Idle 60m", res["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])

    def test_context_token_threshold_rewarn_and_compaction_reset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, state_dir = Path(tmp), Path(tmp) / "state"
            tp = root / "tokens.jsonl"
            base = datetime(2026, 12, 12, 10, 0, 0, tzinfo=timezone.utc)

            def write_with_tokens(step: int, inp: int, cached: int) -> None:
                lines = [_entry_json(base, i, "GENERIC") for i in range(step - 1)]
                lines.append(
                    json.dumps(
                        {
                            "step_index": step - 1,
                            "type": "PLANNER_RESPONSE",
                            "created_at": (base + timedelta(seconds=step - 1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "input_tokens": inp,
                            "cache_read_tokens": cached,
                        }
                    )
                )
                lines.append(_entry_json(base, step, "USER_INPUT", f"Turn {step}"))
                tp.write_text("\n".join(lines) + "\n", encoding="utf-8")

            write_with_tokens(40, 12_000, 145_000)
            res1 = context_guard.evaluate_payload(
                {"conversationId": "c12", "invocationNum": 0, "initialNumSteps": 41, "transcriptPath": str(tp)},
                state_dir=state_dir,
            )
            self.assertIn("~157k tok", res1["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])

            write_with_tokens(45, 20_000, 160_000)
            res2 = context_guard.evaluate_payload(
                {"conversationId": "c12", "invocationNum": 0, "initialNumSteps": 46, "transcriptPath": str(tp)},
                state_dir=state_dir,
            )
            self.assertEqual(res2, {})

            write_with_tokens(50, 20_000, 220_000)
            res3 = context_guard.evaluate_payload(
                {"conversationId": "c12", "invocationNum": 0, "initialNumSteps": 51, "transcriptPath": str(tp)},
                state_dir=state_dir,
            )
            self.assertIn("~240k tok", res3["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])

            # After /compact, context drops below threshold; climbing back over 150k should fire again.
            write_with_tokens(55, 10_000, 25_000)
            self.assertEqual(
                context_guard.evaluate_payload(
                    {"conversationId": "c12", "invocationNum": 0, "initialNumSteps": 56, "transcriptPath": str(tp)},
                    state_dir=state_dir,
                ),
                {},
            )
            write_with_tokens(70, 5_000, 150_000)
            res4 = context_guard.evaluate_payload(
                {"conversationId": "c12", "invocationNum": 0, "initialNumSteps": 71, "transcriptPath": str(tp)},
                state_dir=state_dir,
            )
            self.assertIn("~155k tok", res4["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])

    def test_immediate_post_checkpoint_turn_ignores_pre_compact_bloat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, state_dir = Path(tmp), Path(tmp) / "state"
            tp = root / "fresh_ckpt.jsonl"
            base = datetime(2026, 12, 19, 0, 0, 0, tzinfo=timezone.utc)
            lines = [_entry_json(base, 0, "GENERIC", "x" * 380_000)]
            lines += [_entry_json(base, i, "GENERIC") for i in range(1, 200)]
            lines.append(_planner_json(base, 200, 25_000, 300_000))
            lines.append(_entry_json(base, 201, "USER_INPUT", "/compact"))
            lines.append(_checkpoint_json(base, 202))
            lines.append(_entry_json(base, 203, "USER_INPUT", "First turn after compact"))
            tp.write_text("\n".join(lines) + "\n", encoding="utf-8")

            stats = context_guard.inspect_transcript(tp, 204)
            self.assertIsNone(stats.context_tokens)
            self.assertTrue(stats.just_compacted)
            res = context_guard.evaluate_payload(
                {"conversationId": "c13a", "invocationNum": 0, "initialNumSteps": 204, "transcriptPath": str(tp)},
                state_dir=state_dir,
            )
            self.assertEqual(res, {})

    def test_post_compact_lean_tokens_override_cumulative_steps_and_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, state_dir = Path(tmp), Path(tmp) / "state"
            tp = root / "compacted.jsonl"
            base = datetime(2026, 12, 19, 0, 0, 0, tzinfo=timezone.utc)

            lines = [_entry_json(base, 0, "GENERIC", "x" * 380_000)]
            lines += [_entry_json(base, i, "GENERIC") for i in range(1, 200)]
            lines += [_planner_json(base, 200, 25_000, 300_000), _entry_json(base, 201, "USER_INPUT", "Pre-compact")]
            tp.write_text("\n".join(lines) + "\n", encoding="utf-8")

            res_pre = context_guard.evaluate_payload(
                {"conversationId": "c13b", "invocationNum": 0, "initialNumSteps": 202, "transcriptPath": str(tp)},
                state_dir=state_dir,
            )
            self.assertIn("~325k tok", res_pre["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])

            lines += [_entry_json(base, 202, "USER_INPUT", "/compact"), _checkpoint_json(base, 203)]
            lines += [_entry_json(base, i, "GENERIC") for i in range(204, 325)]
            lines += [_planner_json(base, 325, 8_800, 80_000), _entry_json(base, 326, "USER_INPUT", "Lean post-compact")]
            tp.write_text("\n".join(lines) + "\n", encoding="utf-8")

            res_lean = context_guard.evaluate_payload(
                {"conversationId": "c13b", "invocationNum": 0, "initialNumSteps": 327, "transcriptPath": str(tp)},
                state_dir=state_dir,
            )
            self.assertEqual(res_lean, {})

            lines += [_planner_json(base, 327, 12_000, 146_000), _entry_json(base, 328, "USER_INPUT", "Grew again")]
            tp.write_text("\n".join(lines) + "\n", encoding="utf-8")

            res_regrown = context_guard.evaluate_payload(
                {"conversationId": "c13b", "invocationNum": 0, "initialNumSteps": 329, "transcriptPath": str(tp)},
                state_dir=state_dir,
            )
            self.assertIn("~158k tok", res_regrown["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])


def run_tests() -> None:
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TestContextGuard)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful():
        sys.exit(1)


if __name__ == "__main__":
    run_tests()
