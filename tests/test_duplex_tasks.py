"""Turn-level common tasks. Delay real controller boundaries instead of sleeping on ASR timing."""

import asyncio
import base64
import unittest
from unittest.mock import AsyncMock, Mock

from doppio.runtime import LiveSession as Session
from tests.test_backend import config, plan


class DuplexTasks(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.log = []
        self.decisions = asyncio.Queue()
        self.release = asyncio.Event()
        self.synth = asyncio.Event()
        self.started = asyncio.Event()
        self.voices = []
        self.model = AsyncMock()
        self.model.config = config()
        self.model.metric = Mock()
        self.model.select.side_effect = lambda proposal, *a: proposal.alternatives[0]
        self.model.chat.return_value = "Progress report"

        async def vote(state, questions, *args, **kwargs):
            if "intent" in questions:
                return await self.decisions.get()
            return {"useful": "yes", "safe": "allow"}

        self.model.ask.side_effect = vote

        async def reason(*args, **kw):
            if not self.started.is_set():
                self.started.set()
                await self.release.wait()
                return plan("key", key="left")
            return plan("key", key="right")

        self.model.reason.side_effect = reason

        async def synth(text):
            self.voices.append(text)
            yield b"\x01\x00" * 128
            await self.synth.wait()
            yield b"\x02\x00" * 128

        self.session = Session(self.model, self.log.append, voice=Mock(synthesize=synth))
        self.addAsyncCleanup(self.session.close)
        self.send("control", mode="start", control=True, voice=True)
        self.send("frame", app="fixture", window="A", seq=1, image="first")
        self.send("say", text="Move the cursor left")
        self.work = self.session.jobs["work"]
        await asyncio.wait_for(self.started.wait(), 1)

    def send(self, event, **kw):
        self.session.accept(dict(event=event, epoch=1, **kw))

    def events(self, kind):
        return [e for e in self.log if e["event"] == kind]

    def phases(self):
        return [e["phase"] for e in self.events("playback")]

    async def drain(self):
        for _ in range(24):
            await asyncio.sleep(0)

    async def begin_speaking(self):
        self.session.reply("Earlier progress", spoken=True)
        await self.drain()
        self.assertEqual(len(self.events("pcm")), 1)

    async def interrupt(self, effect, intent="command", text="Synthetic second instruction"):
        self.session.heard("start", "")
        self.decisions.put_nowait(dict(intent=intent, task_effect=effect))
        self.session.heard("final", text)
        await self.drain()

    async def finish(self, key="left"):
        self.release.set()
        await self.drain()
        self.assertEqual([a["action"]["key"] for a in self.events("action")], [key])
        self.send("receipt", id=self.events("action")[0]["id"], result="ok")
        await self.drain()
        self.assertEqual(len(self.session.history), 1)
        self.assertFalse(self.events("error"))

    async def test_invalid_noise_preserves_work_and_resumes_exact_pcm(self):
        await self.begin_speaking()
        self.session.heard("start", "")
        self.synth.set()
        await self.drain()
        self.assertIn("pause", self.phases())
        self.assertEqual(len(self.events("pcm")), 1)
        self.session.heard("final", "")
        await self.drain()
        self.assertEqual(self.phases()[-1], "resume")
        self.assertEqual(self.voices, ["Earlier progress"])
        self.assertEqual(
            b"".join(base64.b64decode(m["pcm"]) for m in self.events("pcm")),
            b"\x01\x00" * 128 + b"\x02\x00" * 128,
        )
        self.assertFalse(self.events("question"))
        self.model.ask.assert_not_called()
        await self.finish()

    async def test_backchannel_while_decision_pending_allows_progress(self):
        self.session.heard("start", "")
        self.session.heard("final", "Understood")
        self.release.set()
        await self.drain()
        self.assertEqual(len(self.events("action")), 1)
        self.decisions.put_nowait(dict(intent="ignore", task_effect="keep"))
        await self.drain()
        self.assertIs(self.session.jobs["work"], self.work)
        await self.finish()

    async def test_progress_answer_does_not_replace_task(self):
        await self.begin_speaking()
        await self.interrupt("keep", "chat", "How is it going?")
        self.synth.set()
        await self.drain()
        self.assertEqual(self.voices, ["Earlier progress", "Progress report"])
        self.assertIn("resume", self.phases())
        self.assertFalse(self.work.cancelled())
        await self.finish()

    async def test_pause_resume_no_replanning(self):
        await self.interrupt("pause", text="Wait for me")
        self.release.set()
        await self.drain()
        self.assertFalse(self.events("action"))
        self.assertFalse(self.work.done())
        await self.interrupt("resume", text="Please continue")
        await self.finish()
        self.assertEqual(self.model.reason.await_count, 1)

    async def test_correction_uses_new_goal_and_retains_context(self):
        await self.interrupt("amend", text="Move right instead")
        await self.finish("right")
        self.assertTrue(self.work.cancelled())
        self.assertTrue(self.session.spans[0]["interrupted"])

    async def test_replacement_retires_an_unanswered_question(self):
        self.session.state.ask("Old request", "Which item?", None)
        self.session.state.memory = "pending operation"
        self.session.state.creation = "Garden"
        await self.interrupt("replace")
        await self.finish("right")
        self.assertIsNone(self.session.state.clarification)
        self.assertEqual(self.session.state.creation, "Garden")
        state = self.model.reason.await_args.args[0]
        self.assertNotIn("pending_question", state)
        self.assertFalse(state["memory"])

    async def test_cancel_drops_every_late_block(self):
        await self.begin_speaking()
        await self.interrupt("cancel", "cancel", "Cancel this task")
        self.synth.set()
        self.release.set()
        await self.drain()
        self.assertTrue(self.work.cancelled())
        self.assertFalse(self.events("action"))
        self.assertEqual(len(self.events("pcm")), 1)
        self.assertTrue(self.session.active)

    async def test_older_verdict_cannot_restart_playback_during_next_utterance(self):
        await self.begin_speaking()
        self.session.heard("start", "")
        self.session.heard("final", "I see")
        await self.drain()
        self.session.heard("start", "")
        self.decisions.put_nowait(dict(intent="ignore", task_effect="keep"))
        self.synth.set()
        await self.drain()
        self.assertEqual(len(self.events("pcm")), 1)
        self.assertNotIn("resume", self.phases())
        self.session.heard("final", "")
        await self.drain()
        self.assertEqual(len(self.events("pcm")), 2)
        await self.finish()

    async def test_inflight_receipt_survives_speech(self):
        self.release.set()
        await self.drain()
        self.session.heard("start", "")
        self.send("receipt", id=self.events("action")[0]["id"], result="ok")
        await self.drain()
        self.session.heard("final", "")
        self.assertEqual(len(self.session.history), 1)
        self.assertEqual(len(self.events("action")), 1)

    async def test_device_tail_after_producer_finishes(self):
        self.synth.set()
        self.session.reply("Progress", spoken=True)
        await self.drain()
        self.assertTrue(self.events("pcm_end"))
        await self.finish()
        self.session.heard("start", "")
        self.session.heard("final", "")
        await self.drain()
        self.assertEqual(self.phases()[-2:], ["pause", "resume"])
        self.assertEqual(self.voices, ["Progress"])

    async def test_mute_discards_speech_but_keeps_writer(self):
        await self.begin_speaking()
        await self.interrupt("mute", text="Only silence the explanation")
        self.assertIn("discard", self.phases())
        self.synth.set()
        await self.drain()
        self.assertEqual(len(self.events("pcm")), 1)
        await self.finish()

    async def test_paused_task_is_not_resumed_by_empty_or_background_audio(self):
        await self.begin_speaking()
        await self.interrupt("pause")
        self.release.set()
        self.synth.set()
        self.session.heard("start", "")
        self.session.heard("final", "")
        await self.interrupt("keep", "ignore")
        self.assertEqual(len(self.events("pcm")), 1)
        self.assertFalse(self.events("action"))
        await self.interrupt("resume")
        self.assertEqual(len(self.events("pcm")), 2)
        await self.finish()

    async def test_timeout_cannot_cancel_or_replace(self):
        async def timeout(*args, **kwargs):
            raise TimeoutError

        self.model.ask.side_effect = timeout
        await self.begin_speaking()
        self.session.heard("start", "")
        self.session.heard("final", "More audio")
        await self.drain()
        self.assertIs(self.session.jobs["work"], self.work)
        self.assertEqual(self.phases()[-1], "resume")
        await self.finish()

    async def test_takeover_invalidates_pending_verdict(self):
        self.session.heard("start", "")
        self.session.heard("final", "Change goal")
        await self.drain()
        self.send("takeover", serial=1)
        self.decisions.put_nowait(dict(intent="command", task_effect="replace"))
        self.release.set()
        await self.drain()
        self.assertFalse(self.events("action"))
        self.assertNotIn("resume", self.phases())
        self.assertTrue(self.work.cancelled())

    async def test_pause_then_wrong_window_never_posts(self):
        await self.interrupt("pause")
        self.release.set()
        await self.drain()
        self.send("frame", app="other", window="B", seq=2, image="next")
        await self.interrupt("resume")
        self.assertFalse(self.events("action"))
        self.assertTrue(self.work.done())

    async def test_queued_goal_waits_for_receipt_and_reacquires(self):
        await self.interrupt("queue")
        self.decisions.put_nowait(dict(intent="command"))
        await self.finish()
        self.assertEqual([m["action"]["key"] for m in self.events("action")], ["left", "right"])
        self.assertEqual(len(self.session.pending), 1)

    async def test_pause_before_first_chunk_and_asr_revision(self):
        self.session.heard("start", "")
        self.session.reply("During recognition", spoken=True)
        self.session.heard("partial", "early")
        self.session.heard("resume", "")
        await self.drain()
        self.assertFalse(self.events("pcm"))
        self.session.heard("final", "")
        await self.drain()
        self.assertEqual(len(self.events("pcm")), 1)
        await self.finish()

    async def test_stop_session_ends_every_channel(self):
        await self.begin_speaking()
        await self.interrupt("keep", "stop", "Stop listening entirely")
        self.synth.set()
        self.release.set()
        await self.drain()
        self.assertFalse(self.session.active)
        self.assertFalse(self.events("action"))
        self.assertEqual(len(self.events("pcm")), 1)
