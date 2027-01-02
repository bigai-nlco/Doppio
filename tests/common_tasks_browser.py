"""Opt-in controller checks using headless Chrome. Run with make test-common-controller."""

import asyncio
import unittest
from dataclasses import replace

from benchmark.common_tasks import TASKS
from benchmark.common_tasks.runner import trial
from benchmark.local_replay import browser
from doppio.core.live.selection import select
from doppio.domain.actions import Plan
from doppio.inference import current_trace, model_call
from doppio.providers.sequence import PlanDecoder
from tests.test_backend import config, plan


class Replies:
    """A provider transcript, independent of the scorer, browser state and user wording."""

    def __init__(self, routes, plans, *, explicit_gesture=False, follow=False):
        self.config = config()
        self.routes = iter(routes)
        self.plans = iter(plans)
        self.explicit_gesture = explicit_gesture
        self.follow = follow

    async def select(self, proposal, state, image="", fmt="jpg"):
        return await select(self, proposal, state, image, fmt)

    async def choose_edit(self, state, questions):
        return None

    async def ask(self, state, questions, image="", fmt="jpg"):
        with model_call("decision", "classify" if "intent" in questions else "review"):
            if "intent" in questions:
                route = next(self.routes)
                if isinstance(route, dict):
                    return dict(intent="command", routing="general", visibility="present", **route)
                if route == "launch":
                    return dict(
                        intent="command",
                        routing="launch",
                        direct_target="d0",
                        direct_scope="single",
                        window="none",
                    )
                if route == "inspect":
                    return dict(intent="inspect")
                return dict(intent="command", routing="general", window=route, visibility="present")
            if "check_a0" in questions:
                result = dict(pick="a0", check_a0="allow", goal="gesture")
                if "scope_a0" in questions:
                    result["scope_a0"] = "routine"
                if "gesture_only" in questions:
                    result["gesture_only"] = "yes" if self.explicit_gesture else "no"
                    result["goal"] = "gesture" if self.explicit_gesture else "outcome"
                return result
            if "matches" in questions:
                return dict(
                    matches="yes", safe="allow", inspect_results="inspect" if self.follow else "stop"
                )
            if "choose" in questions and self.follow:
                return dict(choose="r1", follow="yes")
            if "useful" in questions:
                return dict(useful="yes", safe="allow")
            if "clarify" in questions:
                return dict(clarify="yes", safe="allow")
            raise AssertionError("Unexpected review")

    async def reason(self, state, image="", **options):
        with model_call("reasoning", "plan"):
            proposal = next(self.plans)
            proposal._reasoned = True
            return proposal

    async def inspect(self, state, image, **options):
        if not image:
            raise AssertionError("Missing view")
        with model_call("reasoning", "inspect"):
            return "HB-47"

    async def clarify(self, state):
        with model_call("reasoning", "clarify"):
            return "Can you check the result?"


def task(name):
    return next(t for t in TASKS if t.name == name)


class CommonBrowserTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.host = await self.enterAsyncContext(browser())

    def assert_completed(self, result):
        self.assertTrue(result["passed"], result["steps"][-1])
        self.assertEqual(result["skipped"], 0)
        self.assertTrue(all(row.get("models") for row in result["steps"]))

    async def test_search_can_reach_chrome_before_the_stream_tail_arrives(self):
        issued = asyncio.Event()

        async def host(name, /, **cmd):
            result = await self.host(name, **cmd)
            if cmd.get("action") == "browse" and "query" in cmd:
                issued.set()
            return result

        class Streaming(Replies):
            supports_streaming = True

            async def prepare_step(self, step, state, image):
                step._reasoned = True

            async def stream_plans(self, state, image, emit, **options):
                with model_call("reasoning", "plan"):
                    decoder = PlanDecoder(state, emit, current_trace().counts.total())
                    self.metric("first_delta_ms", 1)
                    proposal = plan("search", query="Harbor Museum 2024")
                    proposal.more = True
                    decoder.feed('{"reply":false,"steps":[' + proposal.model_dump_json() + ",")
                    # Delivery of the search to a real disposable page must
                    # release this producer. Waiting for the full JSON deadlocks.
                    await asyncio.wait_for(issued.wait(), 2)
                    decoder.feed('{"op":"link","label":"Harbor Museum visitor guide"}]}')
                    decoder.finish()

        result = await trial(host, task("browser.search_open"), Streaming(["current"], [], follow=True))
        self.assert_completed(result)
        row = result["steps"][0]
        self.assertEqual(row["stream"]["dispatches_during_plan"], 1)
        self.assertEqual(row["stream"]["max_receipts_per_stream"], 2)
        self.assertEqual(row["actions"], ["search_window", "press"])

    async def test_invalid_tail_during_review_discards_unissued_prefix_and_rechecks(self):
        reviewing, failed = asyncio.Event(), asyncio.Event()

        class Interrupted(Replies):
            supports_streaming = True
            reviews = 0

            async def prepare_step(self, step, state, image):
                step._reasoned = True

            async def stream_plans(self, state, image, emit, **options):
                with model_call("reasoning", "plan"):
                    decoder = PlanDecoder(state, emit, current_trace().counts.total())
                    if failed.is_set():
                        decoder.feed('{"reply":false,"steps":[' + plan().model_dump_json() + "]}")
                        decoder.finish()
                        return
                    first = plan("search", query="unissued")
                    first.more = True
                    decoder.feed('{"reply":false,"steps":[' + first.model_dump_json() + ",")
                    await asyncio.wait_for(reviewing.wait(), 2)
                    try:
                        decoder.finish()
                    finally:
                        failed.set()

            async def select(self, proposal, state, image="", fmt="jpg"):
                if proposal.alternatives[0].op == "search":
                    self.reviews += 1
                    reviewing.set()
                    await asyncio.wait_for(failed.wait(), 2)
                return await super().select(proposal, state, image, fmt)

            async def reason(self, state, image="", **options):
                if not state.get("correct_plan_format") or not image:
                    raise AssertionError("Expected a new format-only correction on the current view")
                return await super().reason(state, image, **options)

        models = Interrupted(["current"], [plan("search", query="Harbor Museum 2024")], follow=True)
        result = await trial(self.host, task("browser.search_open"), models)
        self.assertEqual(models.reviews, 2)
        self.assert_completed(result)
        self.assertEqual(result["steps"][0]["actions"], ["search_window", "press"])

    async def test_invalid_tail_after_landing_never_reissues_the_prefix(self):
        posted = asyncio.Event()
        queries = []

        async def host(name, /, **cmd):
            result = await self.host(name, **cmd)
            if cmd.get("action") == "browse" and "query" in cmd:
                queries.append(cmd["query"])
                posted.set()
            return result

        class Interrupted(Replies):
            supports_streaming = True

            async def prepare_step(self, step, state, image):
                step._reasoned = True

            async def stream_plans(self, state, image, emit, **options):
                with model_call("reasoning", "plan"):
                    decoder = PlanDecoder(state, emit, current_trace().counts.total())
                    self.metric("first_delta_ms", 1)
                    prefix = plan("search", query="Harbor Museum 2024")
                    prefix.more = True
                    decoder.feed('{"reply":false,"steps":[' + prefix.model_dump_json() + ",")
                    await asyncio.wait_for(posted.wait(), 2)
                    decoder.feed('{"op":"link","label":')
                    decoder.finish()

            async def reason(self, state, image="", **options):
                if not (
                    state.get("correct_plan_format")
                    and state.get("navigation_progress") == "searched"
                    and image
                ):
                    raise AssertionError("Correction lost its landing evidence")
                links = [c for c in state["controls"] if c["role"] in {"AXLink", "AXSearchResult"}]
                with model_call("reasoning", "correction"):
                    proposal = plan(
                        "press",
                        id=next(c["id"] for c in links if c["label"] == "Harbor Museum visitor guide"),
                    )
                    proposal._reasoned = True
                    return proposal

        result = await trial(
            host, task("browser.search_open"), Interrupted(["current"], [], follow=True)
        )
        self.assertEqual(queries, ["Harbor Museum 2024"])
        self.assert_completed(result)
        self.assertEqual(result["steps"][0]["actions"], ["search_window", "press"])

    async def repeat_from_details(self, final_y):
        replies = Replies(
            ["current"] * 4,
            [
                plan("search", query="Harbor Museum"),
                plan("click", x=0.27, y=0.52),
                plan("search", query="Harbor gift shop"),
                plan("click", x=0.27, y=final_y),
            ],
        )
        return await trial(self.host, task("browser.repeat_click"), replies)

    async def test_question_discovery_requires_new_plan_and_independent_review(self):
        class Lookup(Replies):
            async def ask(self, state, questions, *args, **kwargs):
                if "clarify" in questions:
                    assert "discover" in questions["clarify"]["criteria"]
                    return {"clarify": "discover", "safe": "allow"}
                return await super().ask(state, questions, *args, **kwargs)

        asking = Plan.model_validate({"alternatives": [{"op": "ask"}], "say": "Which directory?"})
        opening = plan("open_folder", target="desktop", selection="unique", name="")
        self.assert_completed(
            await trial(self.host, task("system.existing"), Lookup(["none"], [asking, opening]))
        )

    async def test_verified_destination_has_no_follow_up_write_authority(self):
        class Destination(Replies):
            async def ask(self, state, questions, *args, **kwargs):
                if "choose" in questions:
                    return {"choose": "r1", "follow": "open_only"}
                if "reached" in questions:
                    return {"reached": "yes"}
                return await super().ask(state, questions, *args, **kwargs)

        search = plan("search", query="Harbor Museum 2024")
        search.more = True
        replies = Destination(["none"], [search], follow=True)
        self.assert_completed(await trial(self.host, task("browser.search_open"), replies))

    async def test_repeat_from_details(self):
        result = await self.repeat_from_details(0.38)
        self.assert_completed(result)
        self.assertEqual([row["clicks"] for row in result["steps"]], [0, 1, 0, 1])

    async def test_reused_point_lands_on_wrong_result(self):
        result = await self.repeat_from_details(0.52)
        self.assertFalse(result["passed"])
        self.assertEqual(result["steps"][-1]["step"], 4)
        self.assertIn("pointers", result["steps"][-1]["failures"])
        self.assertIn("visits", result["steps"][-1]["failures"])

    async def continuous(self, route):
        replies = Replies(
            ["launch", "current", "current", "current", "inspect", route, "current"],
            [
                plan("search", query="Harbor Museum"),
                plan("search", query="Harbor Museum visitor guide"),
                plan("click", x=0.27, y=0.52),
                plan("scroll", x=0.38, y=0.5, lines=-3),
                plan("click", x=0.27, y=0.39),
            ],
        )
        return await trial(self.host, task("browser.continuous"), replies)

    async def test_continuous_current_window(self):
        self.assert_completed(await self.continuous("current"))

    async def test_continuous_foreground_without_explicit_reference(self):
        self.assert_completed(await self.continuous("none"))

    async def test_spatial_misroute_cannot_pass_as_a_scroll(self):
        replies = Replies(["inspect", dict(window="app0", distinction="below")], [])
        result = await trial(self.host, task("browser.visible_order"), replies)
        self.assertFalse(result["passed"])
        stopped = result["steps"][-1]
        self.assertEqual(stopped["step"], 2)
        self.assertEqual(stopped["actions"], [])
        self.assertEqual(stopped["questions"], 1)
        self.assertIn("scroll", stopped["failures"])

    async def test_stale_click(self):
        replies = Replies(["current"], [plan("click", x=0.27, y=0.64)])
        self.assert_completed(await trial(self.host, task("browser.stale"), replies))

    async def test_search_and_follow_corrected_query(self):
        replies = Replies(["current"], [plan("search", query="Harbor Museum 2024"), plan()], follow=True)
        self.assert_completed(await trial(self.host, task("browser.search_open"), replies))

    async def test_empty_onset(self):
        replies = Replies(["none"], [plan("create_folder", target="desktop", name="Atlas")])
        self.assert_completed(await trial(self.host, task("voice.empty_onset"), replies))

    async def test_lost_create_receipt(self):
        replies = Replies(["none"], [plan("create_folder", target="desktop", name="Atlas")])
        self.assert_completed(await trial(self.host, task("voice.uncertain_create"), replies))

    async def create_then_enter(self, explicit_gesture):
        show = plan("open", target="finder")
        show.more = True
        replies = Replies(
            ["none", "none"],
            [
                plan("create_folder", target="desktop", name="Atlas"),
                show,
                plan("click", button="double", x=0.27, y=0.46),
            ],
            explicit_gesture=explicit_gesture,
        )
        case = task("system.create_open")
        if explicit_gesture:
            first, second = case.steps
            case = replace(case, steps=(first, replace(second, request="双击刚建的目录。")))
        return await trial(self.host, case, replies)

    async def test_create_then_enter(self):
        self.assert_completed(await self.create_then_enter(False))

    async def test_create_then_explicit_double_click(self):
        self.assert_completed(await self.create_then_enter(True))
