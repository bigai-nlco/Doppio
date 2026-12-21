import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from benchmark.turn_ab import CAP_MS, Decision, Pause, decide, pauses, verify
from benchmark.turn_ab_report import (
    distribution,
    first,
    hold_hits,
    paired_counts,
    read_rows,
    report,
    summarize,
)
from doppio.config import Recognition


class ReplayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = Recognition(model="batch", base_url="http://localhost", wire="batch", silence_ms=128)

    def test_vad_rejects_impulses_and_keeps_preroll(self):
        self.assertEqual(pauses([1, 1, 0, 1, 1], self.cfg), (None, []))
        values = [0] * 10 + [1] * 3 + [0.36] + [0] * 4 + [1] + [0] * 6
        self.assertEqual(pauses(values, self.cfg), (160, [Pause(448, 608), Pause(608, 832)]))

    async def simulate(self, gap, score, ms=40, *, reference=False):
        calls = []
        if isinstance(score, list):
            predict = AsyncMock(side_effect=[(value, ms) for value in score])
        else:
            predict = AsyncMock(return_value=(score, ms))
        with patch("benchmark.turn_ab.time.perf_counter_ns", side_effect=[0, ms * 10**6] * 10):
            result = await decide(gap, 0, 0.8, predict, self.cfg, calls, reference=reference)
        return result, [call.at for call in calls]

    async def test_floor_and_resumed_speech(self):
        result, calls = await self.simulate(Pause(960, 2304), 0.8)
        self.assertEqual((result, calls), (Decision(1664, "eot"), [1088]))
        result, _ = await self.simulate(Pause(1600, 2304), 0.95)
        self.assertEqual(result, Decision(2208, "eot"))
        result, _ = await self.simulate(Pause(1600, 2208), 0.95)
        self.assertIsNone(result)

    async def test_first_probe_rounds_up_and_resumption_or_cap_cancels_it(self):
        self.cfg.silence_ms = 200
        result, calls = await self.simulate(Pause(960, 1216), 0.99)
        self.assertEqual(calls, [1184])
        self.assertIsNone(result)
        result, calls = await self.simulate(Pause(CAP_MS - 192, CAP_MS + 800), 0.99)
        self.assertEqual(calls, [])
        self.assertIsNone(result)

    async def test_recheck_and_timeout_on_the_audio_clock(self):
        result, calls = await self.simulate(Pause(960, 3200), 0.0)
        self.assertEqual(calls, [1088, 1568, 1728, 1888, 2048, 2208])
        self.assertEqual(result, Decision(2272, "timeout"))
        result, calls = await self.simulate(Pause(960, 3200), 0.0, reference=True)
        self.assertEqual(calls, list(range(1088, 2369, 160)))
        self.assertEqual(result, Decision(2408, "timeout"))
        self.cfg.opening_pause_ms = 0
        _, calls = await self.simulate(Pause(960, 1376), 0.0, ms=197)
        self.assertEqual(calls, [1088, 1280])

    async def test_skip_redundant_probes_but_keep_two_frames_for_speech_to_resume(self):
        self.cfg.silence_ms = 200
        gap = Pause(1600, 3000)
        decision, calls = await self.simulate(gap, [0.1, 0.8])
        self.assertEqual(calls, [1824, 2144])
        self.assertEqual(decision, Decision(2208, "eot"))
        decision, calls = await self.simulate(Pause(1600, 2368), [0.1, 0.2, 0.9])
        self.assertEqual(calls, [1824, 2144, 2304])
        self.assertIsNone(decision)
        decision, _ = await self.simulate(gap, [0.1, 0.2, 0.9], ms=85)
        self.assertEqual(decision, Decision(2389, "eot"))

    async def test_last_retry_uses_the_silence_limit_and_still_loses_to_resumption(self):
        self.cfg.silence_ms = 200
        # The first complete frame after 1,300 ms arrives at 1,312 ms.
        decision, calls = await self.simulate(Pause(1600, 3200), 0.1, ms=50)
        self.assertEqual(calls[-1], 2912)
        self.assertEqual(decision, Decision(2962, "timeout"))
        decision, _ = await self.simulate(Pause(1600, 2944), 0.1, ms=50)
        self.assertIsNone(decision)

    async def test_retry_guard_ends_at_the_configured_maximum(self):
        self.cfg.silence_ms = 200
        self.cfg.max_silence_ms = 704
        decision, calls = await self.simulate(Pause(960, 1696), 0.1, ms=10)
        self.assertEqual(calls[-1], 1664)
        self.assertEqual(decision, Decision(1674, "timeout"))
        # A retry starting one frame before the limit needs only that frame.
        self.cfg.max_silence_ms = 576
        decision, calls = await self.simulate(Pause(960, 1568), 0.1, ms=10)
        self.assertEqual(calls[-1], 1504)
        self.assertEqual(decision, Decision(1536, "timeout"))

    async def test_last_retry_can_finish_before_the_length_guard(self):
        self.cfg.silence_ms = 200
        gap = Pause(738 * 32, CAP_MS + 512)
        decision, _ = await self.simulate(gap, 0.1, ms=50)
        self.assertEqual(decision, Decision(24978, "timeout"))
        decision, _ = await self.simulate(gap, 0.1, ms=96)
        self.assertIsNone(decision)

    def test_unverified_input_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "unexpected"
            file.write_bytes(b"")
            with self.assertRaises(ValueError):
                verify(file, "zh")


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.row = {
            "origin": 0,
            "frames": 1000,
            "holds": [[500, 1200], [2000, 3000]],
            "eot": 5000,
            "doppioturn": {
                "calls": [
                    {"at": 720, "inference": 70, "wall": 72},
                    {"at": 880, "inference": 76, "wall": 80},
                ],
                "decisions": [{"at": 5220, "reason": "eot"}],
            },
            "livekit": {
                "calls": [{"at": 720, "inference": 31, "wall": 32}],
                "decisions": [{"at": 1000, "reason": "eot"}, {"at": 5100, "reason": "eot"}],
            },
        }

    def test_match_calls_at_same_offsets_and_never_repair_first_error(self):
        for arm in ("livekit", "doppioturn"):
            self.row[arm]["calls"].append({"at": 4000, "inference": 240, "wall": 260})
        report = summarize([self.row])
        self.assertEqual(report["early_pairs"]["only_livekit"], 1)
        self.assertEqual(report["doppioturn"]["inference"]["p50_ms"], 70)
        self.assertEqual(report["doppioturn"]["all_inference"]["n"], 3)
        self.assertEqual(report["livekit"]["paired_endpoint"], {"n": 0})
        self.assertEqual(report["livekit"]["hold_pct"], 50)

    def test_miss_limit_and_hold_boundaries(self):
        self.row["livekit"]["decisions"] = [
            {"at": 1200, "reason": "eot"},
            {"at": 2000, "reason": "eot"},
            {"at": 2200, "reason": "timeout"},
        ]
        self.assertEqual(hold_hits(self.row, "livekit"), 1)
        self.assertEqual(first(self.row, "livekit"), ("early", None))
        self.row["doppioturn"]["decisions"] = [{"at": CAP_MS, "reason": "eot"}]
        self.assertEqual(first(self.row, "doppioturn"), ("limit", None))
        self.row["frames"] = 500
        self.row["doppioturn"]["decisions"] = []
        self.assertEqual(first(self.row, "doppioturn"), ("no_decision", None))
        self.row["origin"] = None
        self.assertEqual(first(self.row, "doppioturn"), ("no_onset", None))

    def test_paired_counts_and_percentiles(self):
        self.assertEqual(paired_counts([True], [True])["exact_p"], 1)
        self.assertEqual(paired_counts([False] * 6, [True] * 6)["exact_p"], 0.03125)
        self.assertEqual(distribution(range(1, 21))["p95_ms"], 19)

    def test_release_differences_only_compare_jointly_completed_turns(self):
        rows = [self.row]
        for delay in (5230, 5188, 5252):
            rows.append(
                dict(self.row, livekit={"calls": [], "decisions": [{"at": delay, "reason": "eot"}]})
            )
        result = summarize(rows)["endpoint_pairs"]
        self.assertEqual(result["livekit_minus_doppioturn"]["n"], 3)
        self.assertEqual(result["livekit_minus_doppioturn"]["p50_ms"], 10)
        self.assertEqual(result["livekit_faster_by_frame"], 1)
        self.assertEqual(result["within_one_frame"], 1)
        self.assertEqual(result["doppioturn_faster_by_frame"], 1)

    def test_worker_and_reference_must_use_consistent_thresholds(self):
        primary = dict(self.row, device="cpu", thresholds={"doppioturn": 0.8, "livekit": 0.29})
        other = primary.copy()
        with (
            patch("benchmark.turn_ab_report.EXPECTED", {"zh": 2}),
            patch(
                "benchmark.turn_ab_report.read_rows", return_value={("zh", 0): primary, ("zh", 1): other}
            ),
        ):
            self.assertEqual(report("primary")["zh"]["doppioturn"]["early_pct"], 0)
            other["thresholds"] = {"doppioturn": 0.6, "livekit": 0.29}
            with self.assertRaisesRegex(ValueError, "Mixed thresholds"):
                report("primary")

    def test_partial_and_duplicate_runs_are_not_scores(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "replay.jsonl"
            line = '{"lang":"en","index":1}\n'
            file.write_text(line)
            with self.assertRaisesRegex(ValueError, "Missing"):
                read_rows(file)
            file.write_text(line * 2)
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                read_rows(file)
