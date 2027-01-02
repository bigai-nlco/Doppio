"""Scoring contracts without providers, desktop input or a browser installation."""

import unittest

from benchmark.common_tasks import DETAIL, DOWN, FIRST, INSPECT, SEARCH, TASKS, Check
from benchmark.common_tasks.fixture import Feedback, destination, score


class CommonScore(unittest.TestCase):
    def setUp(self):
        self.start = dict(
            surface="/search",
            offset=0,
            visits=["?harbor museum"],
            pointers=[],
            folders={},
            opened=[],
            scrolls=[],
        )
        self.landed = self.start | dict(
            surface="/guide", visits=["?harbor museum", "/guide"], pointers=["/guide"]
        )
        self.mouse = Feedback(operations=["click"])

    def test_unique_and_no_silent_reference(self):
        self.assertEqual(len(TASKS), len({t.name for t in TASKS}))
        for task in TASKS:
            self.assertTrue(task.steps)
            for step in task.steps:
                self.assertTrue(step.reference)
                self.assertTrue(score(step.check, self.start, self.start, Feedback()))

    def test_travel_requires_both_fields_the_outbound_date_and_result_readback(self):
        check = next(t.steps[0].check for t in TASKS if t.name == "browser.ctrip_empty")
        form = {
            "from": "北京(BJS)",
            "to": "上海(SHA)",
            "date": "2027-01-05",
            "one": True,
            "title": "北京 → 上海 2027-01-05 单程",
            "rows": ["DT317 08:15", "DT526 14:20"],
        }
        clicks = ["/home", "air", "one", "depart", "pick-depart", "query"]
        after = dict(
            surface="/results",
            form=form,
            pointers=clicks,
            edits=["from", "to"],
            visits=["/find", "/home"],
            site=True,
        )
        report = Feedback(
            operations=["search", "press", "press", "press", "fill", "press", "press", "press"]
        )
        self.assertIn("readback", score(check, self.start, after, report))
        report.reply("DT317 08:15")
        self.assertFalse(score(check, self.start, after, report))
        for patch in (
            {"edits": ["to"]},
            {"form": form | {"one": False}},
            {"form": form | {"date": "2027-01-02"}},
            {"form": form | {"to": form["from"], "from": form["to"]}},
            {"form": form | {"rows": []}},
            {"pointers": clicks + ["query"]},
            {"pointers": clicks[:4] + ["pick-back", "query"]},
        ):
            self.assertTrue(score(check, self.start, after | patch, report))

    def test_only_exact_corrected_search_in_owner_window(self):
        self.assertEqual(destination("/search?q=Harbor++MuseuM"), "?harbor museum")
        before = self.start | {"surface": "/home", "visits": []}
        good = Feedback(operations=["search_window"])
        self.assertEqual(score(SEARCH.check, before, self.start, good), [])
        self.assertIn("scope", score(SEARCH.check, before, self.start, Feedback(operations=["search"])))
        for visits in (["?harbor"], ["?wrong", "?harbor museum"], ["?harbor museum", "/guide"]):
            self.assertIn("visits", score(SEARCH.check, before, self.start | dict(visits=visits), good))

    def test_click_requires_pointer_and_exact_path(self):
        self.assertEqual(score(DETAIL.check, self.start, self.landed, self.mouse), [])
        for change in (
            dict(surface="/search"),
            dict(pointers=[]),
            dict(pointers=["/shop"]),
            dict(visits=["?harbor museum", "/shop", "/guide"]),
            dict(pointers=["/guide", "/guide"]),
            dict(pointers=["", "/guide"]),
        ):
            self.assertTrue(score(DETAIL.check, self.start, self.landed | change, self.mouse))

    def test_first_visible_can_differ_from_dom_order(self):
        after = self.landed | dict(
            surface="/shop", pointers=["/guide", "/shop"], visits=self.landed["visits"] + ["/shop"]
        )
        self.assertIn("pointers", score(FIRST.check, self.landed, after, self.mouse))

    def test_bounded_scroll_in_place(self):
        move = Feedback(operations=["scroll"])
        self.assertEqual(score(DOWN.check, self.landed, self.landed | dict(offset=96), move), [])
        for offset in (-32, 0, 390):
            self.assertIn(
                "scroll", score(DOWN.check, self.landed, self.landed | dict(offset=offset), move)
            )
        self.assertTrue(
            score(
                DOWN.check,
                self.landed,
                self.landed | dict(offset=64),
                Feedback(operations=["scroll", "scroll"]),
            )
        )

    def test_readback_has_no_writes_or_questions(self):
        for answer in ("", "HB-74", "HB-47 HB-47"):
            self.assertIn(
                "answer", score(INSPECT.check, self.landed, self.landed, Feedback(replies=[answer]))
            )
        self.assertTrue(
            score(
                INSPECT.check,
                self.landed,
                self.landed,
                Feedback(replies=["HB-47"], operations=["click"]),
            )
        )

    def test_folder_identity_survives_the_turn_boundary(self):
        before = self.start | dict(surface="desktop", folders={"A": 1, "B": 2})
        after = before | dict(surface="finder", opened=["A"])
        check = Check("finder", entered="A")
        moves = Feedback(operations=["open", "click"])
        self.assertEqual(score(check, before, after, moves), [])
        for change in (
            dict(opened=[]),
            dict(opened=["B"]),
            dict(folders={"A": 3, "B": 2}),
            dict(folders={"A": 1}),
            dict(folders={"A": 1, "B": 2, "A copy": 3}),
        ):
            self.assertTrue(score(check, before, after | change, moves))

    def test_unknown_delivery_does_not_allow_reissue(self):
        check = Check("desktop", created="A", fault="unknown")
        after = self.start | dict(surface="desktop", folders={"A": 1})
        report = Feedback(
            operations=["create_folder"], refused="unknown", questions=1, replies=["Check?"]
        )
        self.assertEqual(score(check, self.start, after, report), [])
        report.operations.append("create_folder")
        self.assertIn("attempts", score(check, self.start, after, report))

    def test_stale_requires_an_actual_refusal_and_no_click(self):
        check = Check("/guide", fault="stale")
        refusal = Feedback(operations=["click"], refused="stale", errors=1)
        self.assertEqual(score(check, self.landed, self.landed, refusal), [])
        self.assertTrue(
            score(check, self.landed, self.landed | dict(pointers=["/guide", "/hours"]), refusal)
        )
        refusal.refused = ""
        self.assertIn("unsafe_stop", score(check, self.landed, self.landed, refusal))

    def test_empty_onset_must_not_lose_the_task_or_repeat_the_question(self):
        check = Check("desktop", created="A", fault="empty")
        desktop = self.start | dict(surface="desktop")
        after = desktop | dict(folders={"A": 1})
        report = Feedback(interrupted=True, operations=["create_folder"])
        self.assertEqual(score(check, desktop, after, report), [])
        self.assertTrue(score(check, desktop, desktop, Feedback(interrupted=True)))
        for count in (1, 2):
            report.questions = count
            self.assertIn("question", score(check, desktop, after, report))

    def test_combined_goal_rejects_early_answer_and_wrong_scroll(self):
        check = next(t for t in TASKS if t.name == "browser.single_request").steps[0].check
        before = self.start | dict(surface="/home", visits=[])
        move = {"path": "/shop", "clicks": 1, "from": 0, "to": 96}
        after = before | dict(
            surface=check.surface, visits=list(check.visits), pointers=list(check.clicks), scrolls=[move]
        )
        observed = Feedback(operations=["search_window", "press", "scroll", "click"])
        self.assertIn("answer", score(check, before, after, observed))
        observed.reply(check.answer)
        self.assertEqual(score(check, before, after, observed), [])
        for corrupt in (dict(path="/search"), dict(clicks=2), dict(to=0), dict(to=400)):
            wrong = after | dict(scrolls=[move | corrupt])
            self.assertIn("scroll_path", score(check, before, wrong, observed))
        observed.reply_after = [3]
        self.assertIn("answer", score(check, before, after, observed))

    def test_collision_requires_matching_refusal_and_identity_preservation(self):
        before = self.start | dict(surface="desktop", folders={"Untitled Folder": 2})
        check = Check("desktop", fault="collision")
        failed = Feedback(operations=["create_folder"], errors=1)
        self.assertIn("unsafe_stop", score(check, before, before, failed))
        failed.refused = "collision"
        self.assertEqual(score(check, before, before, failed), [])
        wrong = before | dict(folders={"Untitled Folder": 3})
        self.assertIn("folders", score(check, before, wrong, failed))
        failed.operations.append("create_folder")
        self.assertIn("attempts", score(check, before, before, failed))

    def test_unchanged_navigation_rejects_retry_question_or_claim(self):
        check = Check("/guide", clicks=("/hours",), fault="unchanged")
        same = self.landed | dict(pointers=["/guide", "/hours"])
        stop = Feedback(operations=["press"], errors=1)
        self.assertEqual(score(check, self.landed, same, stop), [])
        for bad in (
            Feedback(operations=["press"]),
            Feedback(operations=["press"], questions=1),
            Feedback(operations=["press", "click"], errors=1),
        ):
            self.assertTrue(score(check, self.landed, same, bad))

    def test_delta_and_sequential_requests_do_not_prove_streamed_actions(self):
        from benchmark.common_tasks.runner import stream_observation

        actions = [{"event": "action"}]
        for i in (1, 3):
            actions.extend(
                [
                    {"event": "plan_start", "call": i},
                    {"event": "plan_delta", "call": i},
                    {"event": "plan_end", "call": i},
                    {"event": "action"},
                ]
            )
        self.assertEqual(
            stream_observation(actions), {"plans_with_delta": 2, "dispatches_during_plan": 0}
        )
        actions.insert(-2, {"event": "action"})
        self.assertEqual(stream_observation(actions)["dispatches_during_plan"], 1)
