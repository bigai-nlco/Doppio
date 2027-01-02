"""Opt-in product expectations. These can fail independently of reference scoring."""

import asyncio
import json
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from benchmark.common_tasks import DOWN, Task
from benchmark.common_tasks.fixture import Feedback, Fixture
from benchmark.common_tasks.runner import Controller, trial
from benchmark.local_replay import browser
from doppio.core.live.outcomes import TurnGoal
from doppio.domain.decisions import UnverifiedReaction
from doppio.inference import model_call
from doppio.providers.live_responses import Responses
from tests.common_tasks_browser import Replies, task
from tests.test_backend import plan


class SessionAcceptance(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.host = await self.enterAsyncContext(browser())

    async def test_inspection_can_distinguish_prior_referents(self):
        class Inspect(Replies):
            async def inspect(self, state, image, **kw):
                self.seen.append((state, image))
                return next(self.answers)

        calls = []
        for side, first in (("left", "LM-31"), ("right", "KV-62")):
            model = Inspect(["inspect", "inspect"], [])
            model.seen = []
            # Supply the first reply only. Compare the second inputs, not a guessed answer.
            model.answers = iter([first, "Unknown"])
            result = await trial(self.host, task("context." + side), model)
            self.assertFalse(result["steps"][0]["failures"])
            self.assertEqual(len(model.seen), 2)
            calls.append(model.seen[-1])
        left, right = calls
        self.assertTrue(left[1] and left[1] == right[1])
        self.assertEqual(left[0]["current_request"], right[0]["current_request"])
        self.assertNotEqual(left[0], right[0], "The two readers receive indistinguishable inputs")

    async def test_bare_reference_reaches_intent_with_verified_object(self):
        class Route(Replies):
            async def ask(self, state, questions, *args, **kwargs):
                if "intent" in questions:
                    self.route = state
                return await super().ask(state, questions, *args, **kwargs)

        model = Route(
            ["none", "none"],
            [
                plan("create_folder", target="desktop", name="Atlas"),
                plan("open_folder", target="desktop", selection="last_created", name=""),
            ],
        )
        result = await trial(self.host, task("system.create_open"), model)
        self.assertTrue(result["passed"], result["steps"][-1]["failures"])
        # An opaque handle is fine. The cold and verified states must be distinguishable.
        cold = Route(["none"], [plan("open_folder", target="desktop", selection="unique", name="")])
        await trial(
            self.host, Task("cold", (task("system.create_open").steps[-1],), folders=("Atlas",)), cold
        )
        self.assertNotEqual(
            model.route, cold.route, "The first routing decision has no object reference"
        )

    async def test_spoken_tail_does_not_discard_a_new_command_with_missing_relation(self):
        case = task("context.scroll_during_reply")
        model = Replies(
            ["inspect", dict(window="current"), "current"], [plan("scroll", x=0.38, y=0.5, lines=-3)]
        )
        result = await trial(self.host, case, model)
        self.assertEqual(result["steps"][-1]["actions"], ["scroll"])
        self.assertTrue(result["passed"])

    async def test_conflicting_keep_cannot_silently_discard_a_command(self):
        for case in ("context.scroll_during_reply", "context.search_during_reply"):
            with self.subTest(case=case):
                model = Replies(["inspect", dict(window="current", task_effect="keep")], [])
                result = await trial(self.host, task(case), model)
                self.assertEqual(len(result["steps"]), 2)
                first, follow = result["steps"]
                self.assertNotEqual(first["utterance_id"], follow["utterance_id"])
                self.assertIn("effect_keep", follow["signals"])
                # A contradictory vote cannot by itself grant input. Re-evaluate
                # or surface uncertainty; silently ending it loses the request.
                self.assertEqual(follow["actions"], [])
                self.assertTrue(
                    follow["questions"] or follow["models"]["status"] == "error",
                    "An explicit command was silently consumed",
                )

    async def test_scroll_while_target_is_still_being_read(self):
        # The first operation has actually landed. Hold the readback until a second
        # committed request is classified. No race based on provider wall time.
        reading, release = asyncio.Event(), asyncio.Event()

        class DuringRead(Replies):
            async def inspect(self, state, image, **kwargs):
                reading.set()
                await release.wait()
                return "HB-47"

        case = task("context.scroll_during_reply")
        with TemporaryDirectory() as temp:
            desktop = Path(temp) / "desktop"
            desktop.mkdir()
            fixture = Fixture(self.host, desktop)
            await fixture.reset(case)
            fixture.feedback = Feedback()
            model = DuringRead(
                # A queued command is routed again when the writer becomes free.
                ["inspect", dict(window="current", task_effect="queue"), "current"],
                [plan("scroll", x=0.38, y=0.5, lines=-3)],
            )
            controller = Controller(fixture, model, Path(temp) / "counts.jsonl")
            session = controller.session
            try:
                async with asyncio.timeout(6):
                    await fixture.observe(controller.send)
                    session.heard("start", "")
                    session.heard("final", case.steps[0].request)
                    await reading.wait()
                    owner = session.jobs["work"]
                    session.heard("start", "")
                    session.heard("final", case.steps[1].request)
                    votes = [job for k, job in session.jobs.items() if k.startswith("vote:")]
                    self.assertEqual(len(votes), 1)
                    await asyncio.gather(*votes)
                    self.assertIs(session.jobs["work"], owner)
                    self.assertEqual(len(session.interruptions.queue), 1)
                    self.assertFalse(session.desktop.pending)
                    release.set()
                    while True:
                        event = await controller.events.get()
                        if event["event"] == "error":
                            self.fail(event["message"])
                        if event["event"] == "action":
                            self.assertTrue(owner.done() and event.get("routine"))
                            self.assertEqual(event["window"], fixture.window)
                            self.assertEqual(event["action"]["op"], "scroll")
                            receipt = await fixture.apply(event["action"])
                            controller.send("receipt", id=event["id"], **receipt)
                            await fixture.observe(controller.send)
                        if event["event"] == "idle" and fixture.feedback.operations:
                            break
                    self.assertEqual(fixture.feedback.operations, ["scroll"])
                    self.assertEqual((await fixture.snapshot())["offset"], 96)
            finally:
                release.set()
                await session.close()

    async def test_single_goal_survives_folder_receipt(self):
        class Both(Replies):
            async def ask(self, state, questions, *args, **kw):
                result = await super().ask(state, questions, *args, **kw)
                if "desktop_folder" in state and "enter" in questions["matches"]["criteria"]:
                    result["matches"] = "enter"
                return result

        model = Both(
            ["none"],
            [
                plan("create_folder", target="desktop", name="Forest"),
                plan("open_folder", target="desktop", selection="last_created", name=""),
            ],
        )
        result = await trial(self.host, task("system.create_then_enter"), model)
        step = result["steps"][0]
        self.assertIn("folder_verified", step["signals"])
        self.assertTrue(result["passed"], step["actions"])

    async def test_result_readback_after_successful_navigation(self):
        class Landing(Replies):
            saw_destination = False

            async def reason(self, state, image="", **kw):
                with model_call("reasoning", "plan"):
                    if state.get("navigation_progress") == "opened_result":
                        self.saw_destination = bool(image)
                        answer = plan()
                        answer.say = "GS-29"
                    elif state.get("controls"):
                        answer = plan("press", id=state["controls"][0]["id"])
                    else:
                        answer = plan("search", query="Harbor Museum")
                    answer._reasoned = True
                    return answer

            async def ask(self, state, questions, *args, **kw):
                if "landing" in questions:
                    return {"landing": "visible"}
                if "check_a0" in questions and "goal" in questions:
                    return dict(pick="a0", check_a0="allow", scope_a0="routine", goal="outcome")
                return await super().ask(state, questions, *args, **kw)

        evidence = []
        review = TurnGoal.review

        def observe(goal, proposal, action, frame, desktop):
            try:
                return review(goal, proposal, action, frame, desktop)
            except UnverifiedReaction:
                evidence.append((action.op, goal.scope, bool(goal.surface)))
                raise

        model = Landing(["current", "current"], [])
        with patch.object(TurnGoal, "review", observe):
            result = await trial(self.host, task("browser.open_read"), model)
        row = result["steps"][-1]
        self.assertTrue(model.saw_destination, row)
        self.assertEqual(row["clicks"], 1)
        self.assertNotIn("visits", row["failures"])
        self.assertTrue(
            result["passed"], {"signals": row["signals"], "rejected_action_scope_surface": evidence}
        )

    async def test_stream_boundary_and_interrupted_output(self):
        # A complete-looking JSON object in an unfinished SSE response is not an
        # executable instruction. A truncated turn must never deliver an action.
        class Stream(Replies):
            async def reason(self, state, image="", **kwargs):
                adapter = Responses(None, self.config.reasoning, 1, self.metric)
                adapter.post = self.post
                result = await adapter.reason(state, image, **kwargs)
                result._reasoned = True
                return result

            @asynccontextmanager
            async def post(self, path, body):
                assert body["stream"]
                yield SimpleNamespace(content=self.chunks())

            async def chunks(self):

                data = plan("scroll", x=0.4, y=0.6, lines=-3).model_dump_json()
                for part in (data[:17], data[17:]):
                    event = dict(type="response.output_text.delta", delta=part)
                    yield ("data: " + json.dumps(event) + "\n").encode()
                    yield b"\n"
                if self.complete:
                    yield b'data: {"type":"response.completed","response":{"status":"completed"}}\n'
                    yield b"\n"

        for completed in (False, True):
            with self.subTest(completed=completed):
                model = Stream(["current"], [])
                model.complete = completed
                result = await trial(self.host, Task("stream", (DOWN,), start="guide"), model)
                step = result["steps"][0]
                self.assertEqual(step["stream"], {"plans_with_delta": 1, "dispatches_during_plan": 0})
                self.assertEqual(result["passed"], completed, step)
                self.assertEqual(step["actions"], ["scroll"] if completed else [])
                self.assertEqual(step["scroll_px"], 96 if completed else 0)

    async def test_same_stream_rebinds_each_step_after_its_receipt(self):
        # The model withholds the remaining records until real browser input.
        # Waiting for response.completed to start the search would deadlock.
        posted = asyncio.Event()
        apply = Fixture.apply

        async def dispatch(fixture, data):
            receipt = await apply(fixture, data)
            if data["op"] == "search_window":
                posted.set()
            return receipt

        class Route(Replies):
            supports_streaming = True

            async def stream_plans(self, state, image, emit, **options):
                adapter = Responses(None, self.config.reasoning, 3, self.metric)
                adapter.post = self.post
                await adapter.stream_plans(state, image, emit, **options)

            async def prepare_step(self, proposal, state, image):
                proposal._reasoned = True

            @asynccontextmanager
            async def post(self, path, body):
                yield SimpleNamespace(content=self.chunks())

            async def chunks(self):
                def frame(text):
                    return (
                        "data: " + json.dumps(dict(type="response.output_text.delta", delta=text)) + "\n"
                    ).encode()

                start = plan("search", query="Harbor Museum")
                start.more = True
                yield frame('{"reply":true,"steps":[' + start.model_dump_json() + ",")
                yield b"\n"
                await asyncio.wait_for(posted.wait(), 3)
                if not self.complete:
                    yield frame('{"op":"link","label":"Harbor')
                    yield b"\n"
                    return
                for piece in [
                    '{"op":"link","label":"Harbor gift shop"},',
                    '{"op":"scroll_view","lines":-3},',
                    '{"op":"link","label":"Pickup instructions"},',
                    '{"op":"read"}]}',
                ]:
                    yield frame(piece)
                    yield b"\n"
                yield b'data: {"type":"response.completed","response":{"status":"completed"}}\n'
                yield b"\n"

            async def inspect(self, state, image, **options):
                assert image
                with model_call("reasoning", "inspect"):
                    return "16:25"

            async def ask(self, state, questions, *args, **kwargs):
                if "landing" in questions:
                    return {"landing": "visible"}
                return await super().ask(state, questions, *args, **kwargs)

        for completed in (True, False):
            posted.clear()
            model = Route(["current"], [], follow=True)
            model.complete = completed
            with patch.object(Fixture, "apply", dispatch):
                result = await trial(self.host, task("browser.single_request"), model)
            row = result["steps"][0]
            self.assertTrue(posted.is_set(), row)
            self.assertEqual(row["stream"]["plans_with_delta"], 1)
            self.assertEqual(row["stream"]["dispatches_during_plan"], 1)
            self.assertEqual(row["stream"]["max_receipts_per_stream"], 4 if completed else 1)
            self.assertEqual(result["passed"], completed, row)
            if completed:
                self.assertEqual(row["actions"], ["search_window", "press", "scroll", "press"])
                self.assertEqual(row["clicks"], 2)
                events = [
                    item["event"]
                    for item in row["timeline"]
                    if item["event"] in ("action", "observation", "receipt", "reply")
                ]
                self.assertEqual(events, ["action", "receipt", "observation"] * 4 + ["reply"])
            else:
                self.assertEqual(row["actions"], ["search_window"])
                self.assertEqual(row["models"]["status"], "error")
