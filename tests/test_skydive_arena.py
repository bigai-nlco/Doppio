"""No configured providers, live microphones or benchmark assets required."""

import asyncio
import base64
import io
import json
import os
import runpy
import sys
import tempfile
import unittest
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from PIL import Image

from benchmark.session import Controller
from benchmark.skydive_arena.adapter import ACK_TIMEOUT, Audio, Tab
from benchmark.skydive_arena.runner import export, main, run, summary
from benchmark.skydive_arena.smoke import Probe, loopback
from doppio.config import SERVICES, load

ROUND = dict(
    version="0.5",
    id="courier",
    level=4,
    lang="zh",
    edition="advanced",
    mode="single",
    role="agent",
    seed="live-01",
    score=28,
    voided=False,
    events=["private"],
    metrics={"派送正确": "0/5", "分拣正确": "2/17", "改单次数": 3},
) | {"pass": False}
CLICK = dict(op="click", x=0.5, y=0.25)
DRAG = dict(op="drag", x=0.5, y=0.25, end=dict(x=0.75, y=0.5))


class ArenaTests(unittest.IsolatedAsyncioTestCase):
    def test_setup_rejects_wrong_archive_and_preserves_existing_files(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(sys, "path", sys.path.copy()):
            install = runpy.run_path("scripts/skydive-arena-setup.py")["install"]
            archive, target = Path(tmp) / "bad.zip", Path(tmp) / "arena"
            archive.write_bytes(b"bad")
            with self.assertRaises(ValueError):
                install(archive, target)
            self.assertFalse(target.exists())
            target.mkdir()
            existing = target / "index.html"
            existing.write_bytes(b"original")
            with self.assertRaises(ValueError):
                install(None, target)
            self.assertEqual(existing.read_bytes(), b"original")

    def test_official_non_pass_and_timeout_are_scores(self):
        result = summary("d1", ROUND | {"metrics": ROUND["metrics"] | {"hidden": "private"}}, True)
        self.assertEqual(
            result,
            {
                "game": "d1",
                "status": "scored",
                "score": 28,
                "pass": False,
                "voided": False,
                "metrics": ROUND["metrics"],
            },
        )
        metrics = {"约束满足": "1/9", "已排艺人": "1/5", "海报失误": 0, "调灯": "✗", "超时": "是"}
        report = ROUND | dict(id="festival", level=3, metrics=metrics)
        self.assertEqual(summary("d2", report, True)["metrics"], metrics)

    def test_missing_audio_and_official_void_are_distinct(self):
        missing = summary("d1", ROUND, False)
        self.assertEqual(missing["status"], "incomplete")
        self.assertNotIn("score", missing)
        void = summary("d1", ROUND | dict(voided=True, metrics={}), False)
        self.assertEqual(void, {"game": "d1", "status": "voided"})

    def test_invalid_export_cannot_be_reported(self):
        for fields in (
            dict(seed="other"),
            dict(role="human"),
            dict(mode="ladder"),
            dict(level=3),
            dict(level=4.0),
            dict(score=True),
            dict(score=1001),
            {"pass": 1},
            {"pass": True, "voided": True},
            dict(metrics={"派送正确": "private"}),
            dict(metrics=ROUND["metrics"] | {"派送正确": "是"}),
            dict(metrics=ROUND["metrics"] | {"改单次数": -1}),
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                summary("d1", ROUND | fields, True)

    async def test_invalid_download_is_deleted(self):
        download = AsyncMock()
        download.path.return_value = Mock(read_bytes=Mock(return_value=b"{}"))
        pending = asyncio.Future()
        pending.set_result(download)
        page = Mock()
        page.locator.return_value = AsyncMock()
        page.expect_download.return_value = nullcontext(Mock(value=pending))
        with self.assertRaises(ValueError):
            await export(page, "d1", True)
        download.delete.assert_awaited_once()

    async def test_transport_error_is_sanitized(self):
        with patch("benchmark.skydive_arena.runner.arena", side_effect=RuntimeError("private")):
            result = await run("d1")
        self.assertEqual(result["status"], "incomplete")
        self.assertNotIn("private", str(result))
        self.assertNotIn("score", result)

    async def test_live_requires_image_opt_in_before_browser_or_providers(self):
        with (
            patch("benchmark.skydive_arena.runner.load") as profile,
            patch("benchmark.skydive_arena.runner.arena") as browser,
            patch("benchmark.skydive_arena.runner.Controller") as controller,
        ):
            profile.return_value.decision.images = False
            result = await run("d1", live=True)
            self.assertEqual(result["status"], "incomplete")
            self.assertIn("decision.images", result["reason"])
            self.assertFalse(profile.return_value.decision.images)
            browser.assert_not_called()
            controller.assert_not_called()

    async def test_live_path_keeps_official_score_separate_from_speech_count(self):
        official = summary("d1", ROUND, True)
        with (
            patch("benchmark.skydive_arena.runner.load", return_value=Mock(decision=Mock(images=True))),
            patch("benchmark.skydive_arena.runner.arena", return_value=nullcontext((Mock(), "fixture"))),
            patch("benchmark.skydive_arena.runner.Controller", return_value=nullcontext(Mock())),
            patch("benchmark.skydive_arena.runner.loopback") as fixture,
            patch("benchmark.skydive_arena.runner.play", return_value=(True, 0)),
            patch("benchmark.skydive_arena.runner.export", return_value=official),
        ):
            result = await run("d1", live=True)
        self.assertEqual(result, official | {"speech_turns": 0})
        fixture.assert_not_called()

    async def test_service_failure_closes_controller_and_browser_before_export(self):
        browser, controller = MagicMock(), MagicMock()
        browser.__aenter__.return_value = Mock(), "fixture"
        with (
            patch("benchmark.skydive_arena.runner.load", return_value=Mock(decision=Mock(images=True))),
            patch("benchmark.skydive_arena.runner.arena", return_value=browser),
            patch("benchmark.skydive_arena.runner.Controller", return_value=controller),
            patch("benchmark.skydive_arena.runner.play", side_effect=ConnectionError("private")),
            patch("benchmark.skydive_arena.runner.export") as report,
        ):
            result = await run("d1", live=True)
        self.assertEqual(result["status"], "incomplete")
        self.assertNotIn("private", str(result))
        report.assert_not_awaited()
        controller.__aexit__.assert_awaited_once()
        browser.__aexit__.assert_awaited_once()

    async def test_audio_requires_valid_non_silent_pcm_sent_successfully(self):
        audio, client, source = Audio(), AsyncMock(), AsyncMock()
        silence = base64.b64encode(bytes(640)).decode()
        tone = base64.b64encode(b"\x01\x00" * 320).decode()
        source.evaluate.side_effect = [[silence, tone], ["AA=="]]
        with self.assertRaises(RuntimeError):
            await audio.stream(client, source)
        self.assertTrue(audio.audible)
        self.assertEqual(client.send.await_count, 2)
        client.send.assert_awaited_with("audio", pcm=tone)
        audio = Audio()
        client.send.side_effect = BrokenPipeError
        source.evaluate.side_effect = [[tone]]
        with self.assertRaises(BrokenPipeError):
            await audio.stream(client, source)
        self.assertFalse(audio.audible)

    async def test_native_session_receives_audio_and_remembers_the_click(self):
        """Use the real subprocess with synthetic pixels, PCM and loopback providers."""
        clicked = asyncio.Event()
        page = Mock(url="fixture", mouse=AsyncMock(), evaluate=AsyncMock(return_value=True))
        page.mouse.up.side_effect = clicked.set

        def screenshot(**kwargs):
            image = io.BytesIO()
            Image.new("RGB", (320, 300), "white" if clicked.is_set() else "black").save(image, "JPEG")
            return image.getvalue()

        page.screenshot = AsyncMock(side_effect=screenshot)
        source = AsyncMock()
        chunk = base64.b64encode(b"\x01\x00" * 320).decode()
        source.evaluate.side_effect = [[chunk], asyncio.CancelledError]
        page.evaluate_handle = AsyncMock(return_value=source)

        async def wait_for(**kwargs):
            await clicked.wait()

        async def result(**kwargs):
            await probe.remembered.wait()
            await probe.heard.wait()

        page.locator.side_effect = [Mock(wait_for=wait_for), Mock(wait_for=result)]
        with patch.dict(os.environ, DOPPIO_CONFIG="missing-profile-for-test"):
            async with asyncio.timeout(15), loopback() as probe:
                with (
                    patch("benchmark.skydive_arena.runner.loopback", return_value=nullcontext(probe)),
                    patch(
                        "benchmark.skydive_arena.runner.arena",
                        return_value=nullcontext((page, "Choose the visible button")),
                    ),
                    patch(
                        "benchmark.skydive_arena.runner.export", return_value=summary("d1", ROUND, True)
                    ),
                ):
                    report = await run("d1")
        self.assertEqual(report["status"], "checked")
        self.assertEqual(report["audible_blocks"], 1)
        self.assertTrue(report["remembered_click"])
        self.assertTrue(report["decision_image"])
        page.mouse.down.assert_awaited_once()
        page.mouse.up.assert_awaited_once()


class OfflineTests(unittest.IsolatedAsyncioTestCase):
    def test_cli_requires_explicit_live_flag(self):
        for args, live in [([], False), (["--live"], True)]:
            with (
                self.subTest(args=args),
                patch.object(sys, "argv", ["runner", "--game", "d1", *args]),
                patch(
                    "benchmark.skydive_arena.runner.run", return_value={"status": "incomplete"}
                ) as call,
                redirect_stdout(io.StringIO()) as out,
            ):
                self.assertEqual(main(), 1)
                call.assert_awaited_once_with("d1", live=live)
                self.assertEqual(json.loads(out.getvalue())["mode"], "live" if live else "offline")

    async def test_offline_profile_is_child_only_and_removed_after_failure(self):
        with patch.dict(
            os.environ, DOPPIO_CONFIG="absent", DOPPIO_ENV="absent", OTHER_SERVICE="fixture"
        ):
            with self.assertRaises(TimeoutError):
                async with loopback() as probe:
                    self.assertEqual(os.environ["DOPPIO_CONFIG"], "absent")
                    self.assertNotIn("OTHER_SERVICE", probe.env)
                    profile = Path(probe.env["DOPPIO_CONFIG"])
                    with patch.dict(os.environ, probe.env, clear=True):
                        cfg = load()
                    self.assertTrue(cfg.local_only)
                    self.assertTrue(cfg.decision.images)
                    for role in SERVICES:
                        endpoint = getattr(cfg, role)
                        self.assertTrue(endpoint.local)
                        self.assertFalse(endpoint.key)
                    raise TimeoutError
            self.assertFalse(await asyncio.to_thread(profile.exists))
            self.assertEqual(os.environ["DOPPIO_CONFIG"], "absent")
            self.assertEqual(os.environ["DOPPIO_ENV"], "absent")

    async def test_failed_offline_setup_cannot_fall_back_to_real_services(self):
        with (
            patch("benchmark.skydive_arena.runner.arena", return_value=nullcontext((Mock(), "fixture"))),
            patch("benchmark.skydive_arena.runner.loopback", side_effect=RuntimeError("private")),
            patch("benchmark.skydive_arena.runner.Controller") as controller,
        ):
            self.assertEqual((await run("d1"))["status"], "incomplete")
            controller.assert_not_called()

    def test_fixture_never_reports_agent_scores(self):
        probe = Probe()
        result = summary("d1", ROUND, True)
        probe.started = True
        self.assertEqual(probe.report(result)["status"], "incomplete")
        probe.audible = probe.blocks = 1
        probe.heard.set()
        self.assertEqual(probe.report(result)["status"], "incomplete")
        probe.remembered.set()
        self.assertEqual(probe.report(result)["status"], "incomplete")
        probe.saw_image = True
        checked = probe.report(result)
        self.assertEqual(checked["status"], "checked")
        self.assertTrue({"score", "pass", "metrics"}.isdisjoint(checked))
        self.assertEqual(probe.report({"game": "d1", "status": "voided"})["status"], "voided")


class PointerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.page = Mock(url="https://arena.test", mouse=AsyncMock())
        self.page.evaluate = AsyncMock(return_value=True)
        self.page.screenshot = AsyncMock(return_value=b"next")
        self.client = Controller(source=True)
        self.client.send = AsyncMock()
        self.client.epoch = self.client.turn = self.client.seq = self.client.frame_received = 1
        self.client.channel = "tab"
        self.tab = Tab(self.page, self.client)
        self.proposal = dict(
            event="action", epoch=1, turn=1, seq=1, window="tab", id="one", routine=True, action=CLICK
        )

    async def test_failed_turn_does_not_end_a_running_round(self):
        self.page.locator.return_value.is_visible = AsyncMock(return_value=True)
        for event in (
            dict(event="error", epoch=1, turn=0, message="work · invalid plan"),
            dict(event="idle", epoch=1, turn=0),
            self.proposal,
            dict(event="closed"),
        ):
            self.client.inbox.put_nowait(event)
        with self.assertRaisesRegex(RuntimeError, "^closed"):
            await self.tab.actions()
        self.page.mouse.down.assert_awaited_once()
        self.page.mouse.up.assert_awaited_once()
        self.assertEqual(self.tab.used, {"one"})

    async def test_turn_errors_still_stop_startup_and_ordinary_waits(self):
        self.page.locator.return_value.is_visible = AsyncMock(return_value=False)
        error = dict(event="error", epoch=1, turn=1, message="work · failed")
        async with asyncio.timeout(1):
            self.client.inbox.put_nowait(error)
            with self.assertRaises(RuntimeError):
                await self.tab.actions()
            self.client.inbox.put_nowait(error)
            with self.assertRaises(RuntimeError):
                await self.client.wait("action")
        self.page.mouse.down.assert_not_awaited()

    async def test_terminal_events_still_stop_a_running_round(self):
        self.page.locator.return_value.is_visible = AsyncMock(return_value=True)
        async with asyncio.timeout(1):
            for name in ("mic_error", "fatal", "pause", "closed"):
                self.client.inbox.put_nowait(dict(event=name))
                with self.subTest(name=name), self.assertRaisesRegex(RuntimeError, "^" + name):
                    await self.tab.actions()
        self.page.mouse.down.assert_not_awaited()

    async def test_left_click_then_fresh_frame_without_dom_and_no_replay(self):
        await self.tab.dispatch(self.proposal)
        self.page.mouse.move.assert_awaited_once_with(640, 205)
        self.page.mouse.down.assert_awaited_once()
        self.page.mouse.up.assert_awaited_once()
        self.assertEqual(
            [call.args[0] for call in self.client.send.await_args_list], ["receipt", "frame"]
        )
        with self.assertRaises(RuntimeError):
            await self.tab.dispatch(self.proposal)
        self.page.mouse.down.assert_awaited_once()

    def test_only_committed_speech_is_counted(self):
        for event in ("partial", "status", "utterance", "reply"):
            self.tab.observe(dict(event=event, text="private"))
        self.assertEqual(self.tab.speech_turns, 1)
        self.assertNotIn("private", repr(vars(self.tab)))

    async def test_revoke_during_last_hit_test_prevents_mouse_down(self):
        def check(*args):
            if self.page.mouse.move.await_count:
                self.client.turn += 1
            return True

        self.page.evaluate.side_effect = check
        await self.tab.dispatch(self.proposal)
        self.page.mouse.down.assert_not_awaited()
        self.client.send.assert_not_awaited()

    async def test_drag_releases_at_destination(self):
        await self.tab.dispatch(self.proposal | dict(action=DRAG))
        self.page.mouse.down.assert_awaited_once()
        self.page.mouse.move.assert_awaited_with(960, 410)
        self.page.mouse.up.assert_awaited_once()

    async def test_drag_to_same_pixel_cannot_turn_into_click(self):
        for x in (0.50, 0.5001):
            drag = DRAG | dict(end=dict(x=x, y=0.25))
            await self.tab.dispatch(self.proposal | dict(id=str(x), action=drag))
        self.page.mouse.move.assert_not_awaited()
        self.page.mouse.down.assert_not_awaited()
        self.assertEqual(self.client.send.await_count, 2)
        for call in self.client.send.await_args_list:
            self.assertEqual(call.kwargs["delivery"], "none")

    async def test_drag_losing_its_target_stops_and_releases(self):
        self.page.evaluate.side_effect = [True, True, True, False]
        await self.tab.dispatch(self.proposal | dict(action=DRAG))
        self.assertEqual(self.page.mouse.move.await_count, 2)
        self.page.mouse.up.assert_awaited_once()
        self.client.send.assert_awaited_once_with(
            "receipt", id="one", result="Input refused", reason="interrupted", delivery="started"
        )

    async def test_cancel_during_drag_releases_without_success(self):
        pressed = asyncio.Event()

        async def hold():
            pressed.set()
            await asyncio.Future()

        self.page.mouse.down.side_effect = hold
        job = asyncio.create_task(self.tab.dispatch(self.proposal | dict(action=DRAG)))
        await asyncio.wait_for(pressed.wait(), 1)
        job.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await job
        self.page.mouse.up.assert_awaited_once()
        self.client.send.assert_not_awaited()

    async def test_result_page_blocks_new_frames_and_proposals(self):
        self.page.evaluate.return_value = False
        await self.tab.publish()
        self.page.evaluate.return_value = True
        await self.tab.publish()
        self.client.send.assert_not_awaited()
        await self.tab.dispatch(self.proposal)
        self.page.mouse.down.assert_not_awaited()

    async def test_unacknowledged_frame_blocks_input_and_times_out(self):
        await self.tab.publish()
        await self.tab.publish()
        self.page.screenshot.assert_awaited_once()
        await self.tab.dispatch(self.proposal | dict(seq=2))
        self.page.mouse.down.assert_not_awaited()
        self.tab.sent_at -= ACK_TIMEOUT
        with self.assertRaises(RuntimeError):
            await self.tab.publish()

    async def test_navigation_during_capture_does_not_publish_other_pixels(self):
        def navigate(**kwargs):
            self.page.url = "https://other.test"
            return b"other"

        self.page.screenshot.side_effect = navigate
        with self.assertRaises(RuntimeError):
            await self.tab.publish()
        self.client.send.assert_not_awaited()

    async def test_rejected_inputs_never_press(self):
        for index, fields in enumerate(
            (
                dict(routine=1),
                dict(approval="admin"),
                dict(epoch=2),
                dict(turn=2),
                dict(seq=0),
                dict(seq=True),
                dict(window="other"),
                dict(event="target_window"),
                dict(action=None),
                dict(action=CLICK | dict(button="right")),
                dict(action=CLICK | dict(x=1.1)),
                dict(action={"op": "key", "key": "return"}),
                dict(action=DRAG | dict(end=dict(x=-1, y=0))),
            )
        ):
            with self.subTest(fields=fields):
                await self.tab.dispatch(self.proposal | fields | dict(id=str(index)))
        self.tab.observe(dict(event="status", playback="hold"))
        await self.tab.dispatch(self.proposal)
        self.tab.observe(dict(event="invalidate"))
        self.tab.observe(dict(event="release"))
        await self.tab.dispatch(self.proposal | dict(id="released"))
        self.tab.observe(dict(event="invalidate"))
        self.page.evaluate.return_value = False
        await self.tab.dispatch(self.proposal | dict(id="outside"))
        self.page.mouse.down.assert_not_awaited()
        for call in self.client.send.await_args_list:
            self.assertEqual(call.kwargs["delivery"], "none")

    async def test_interruption_during_drag_always_releases_and_never_claims_success(self):
        def interrupt():
            self.client.turn += 1

        self.page.mouse.down.side_effect = interrupt
        await self.tab.dispatch(self.proposal | dict(action=DRAG))
        self.page.mouse.move.assert_awaited_once_with(640, 205)
        self.page.mouse.up.assert_awaited_once()
        self.client.send.assert_not_awaited()
