"""Model-facing structured controls and the native dispatch contract."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

from pydantic import ValidationError

from doppio.core.candidates import OperationTable
from doppio.core.shortcuts import DirectChoices
from doppio.core.tracing import identifiers, prediction
from doppio.core.workflows.direct_edits import literals, named_values, writable_fields
from doppio.domain.actions import Key
from doppio.domain.decisions import question
from doppio.domain.events import Controls
from doppio.providers.choices import Abstained
from doppio.providers.desktop import DesktopModels
from doppio.runtime import Session
from tests.test_backend import config, plan


def item(key, label, role="AXEmptyField", **kw):
    return dict(id=key * 16, label=label, role=role, **kw)


TITLE = item("b", "Title")
BODY = item("c", "Notes", "AXInsertField")
APPROVAL = dict(target="yes", words="yes", scope="only", match="correct", safe="allow")
CHOICE = dict(
    intent="command",
    routing="general",
    window="w0",
    visibility="inspect",
    distinction="front",
    direct_scope="single",
)


class FormSession(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = []
        cfg = config()
        cfg.decision.images = True
        self.models = DesktopModels(cfg, Mock())
        self.models._decision = AsyncMock()
        self.models._reasoning = AsyncMock()
        self.models._reasoning.reason.return_value = plan()
        self.session = Session(self.models, self.events.append)
        self.addAsyncCleanup(self.session.close)
        self.send(
            "control", mode="start", continuous=True, control=True, apps=["chrome", "gmail", "preview"]
        )

    def send(self, event, **data):
        self.session.accept(dict(event=event, epoch=1, **data))

    def view(self, items, seq=1, *, browser=False, editor=False):
        app = "com.google.Chrome" if browser else "example.notes"
        self.send(
            "frame",
            app=app,
            window="one",
            target="a" * 16,
            seq=seq,
            image=f"pixels{seq}",
            windows=[dict(key=x * 16, name="App", front=x == "a") for x in "ad"],
        )
        self.send(
            "controls",
            window="one",
            seq=seq,
            items=items,
            editor=editor,
            service="gmail" if browser else None,
        )

    async def actions(self):
        for _ in range(26):
            await asyncio.sleep(0)
        return [m for m in self.events if m["event"] == "action"]

    def assert_structured(self):
        self.models._reasoning.resolve.assert_not_called()
        self.models._reasoning.reason.assert_not_called()
        for call in self.models._decision.ask.await_args_list:
            self.assertEqual(call.args[2], "")
            for secret in [
                "pixels1",
                "pixels2",
                "a" * 16,
                "b" * 16,
                "c" * 16,
                "To recipients",
                "Password",
            ]:
                self.assertNotIn(secret, str(call))

    async def test_semantic_name_and_literal_use_one_nomination_then_independent_review(self):
        self.view([item("d", "Password"), item("e", "To recipients"), TITLE, item("f", "Location")])
        self.models._decision.ask.side_effect = [
            CHOICE | dict(direct_target="edit", table_field="f0", table_literal="v0"),
            APPROVAL,
        ]
        self.send("say", text="请在标题栏写下“岛屿”")
        (event,) = await self.actions()
        self.assertEqual(event["action"], dict(op="fill", fields=[dict(id=TITLE["id"], text="岛屿")]))
        self.assertTrue(event["routine"])
        first, review = self.models._decision.ask.await_args_list
        self.assertEqual(
            [r["name"] for r in first.args[0]["foreground_form"]["elements"]], ["Title", "Location"]
        )
        self.assertEqual(review.args[0]["proposed_field"], "Title")
        self.assert_structured()

    async def test_same_empty_document_binding_can_survive_an_unrelated_repaint(self):
        self.view([TITLE, BODY], browser=True, editor=True)

        def vote(state, questions, *unused):
            if "words" in questions:
                self.view([TITLE, BODY], seq=2, browser=True, editor=True)
                return APPROVAL
            return CHOICE | dict(direct_target="edit", table_field="f0", table_literal="v0")

        self.models._decision.ask.side_effect = vote
        self.send("say", text='Write "Spark" in Title')
        (event,) = await self.actions()
        self.assertEqual((event["seq"], event["action"]["op"]), (2, "fill"))
        self.assertEqual(self.models._decision.ask.await_count, 2)
        self.assert_structured()

    async def test_heartbeat_during_intent_does_not_retire_a_structured_field_review(self):
        for browser in (True, False):
            self.events.clear()
            base = 1 if browser else 10
            self.view([TITLE], seq=base, browser=browser)

            def vote(state, questions, *unused, base=base, browser=browser):
                if "words" in questions:
                    self.view([TITLE], seq=base + 2, browser=browser)
                    return APPROVAL
                self.send(
                    "frame",
                    window="one",
                    app=self.session.frame.app,
                    target="a" * 16,
                    seq=base + 1,
                    image="",
                    windows=[dict(key=x * 16, name="App", front=x == "a") for x in "ad"],
                )
                return CHOICE | dict(direct_target="edit", table_field="f0", table_literal="v0")

            self.models._decision.ask.reset_mock()
            self.models._decision.ask.side_effect = vote
            self.send("say", text='Write "Spark" in Title')
            (event,) = await self.actions()
            self.assertEqual((event["seq"], event["action"]["op"]), (base + 2, "fill"))
            self.assertEqual(self.models._decision.ask.await_count, 2)
            self.assert_structured()
            self.send("receipt", id=event["id"], result="ok")
            await self.actions()

    async def review_insertion_across_two_repaints(self, final, *, deny=False):
        self.view([TITLE, BODY], browser=True, editor=True)
        reviews = 0

        def vote(state, questions, *unused):
            nonlocal reviews
            if "words" not in questions:
                return CHOICE | dict(direct_target="edit", table_field="f0", table_literal="v0")
            reviews += 1
            fields = [TITLE, BODY] if reviews == 1 else final
            self.view(fields, seq=reviews + 1, browser=True, editor=True)
            return APPROVAL | dict(safe="deny" if deny and reviews == 2 else "allow")

        self.models._decision.ask.side_effect = vote
        self.send("say", text='Write "Spark" in Notes')
        actions = await self.actions()
        self.assertEqual(reviews, 2)
        return actions

    async def test_second_repaint_preserves_the_exact_native_insertion_snapshot(self):
        (event,) = await self.review_insertion_across_two_repaints([TITLE, BODY])
        self.assertEqual(event["action"], dict(op="insert", id=BODY["id"], text="Spark"))
        self.assertEqual(event["seq"], 2)
        self.assertTrue(event["routine"])
        self.assert_structured()

    async def test_second_repaint_rejects_a_replaced_insertion_target(self):
        self.assertFalse(
            await self.review_insertion_across_two_repaints([TITLE, dict(BODY, id="d" * 16)])
        )

    async def test_second_repaint_does_not_overrule_a_denial(self):
        self.assertFalse(await self.review_insertion_across_two_repaints([TITLE, BODY], deny=True))

    async def test_structured_repaint_never_transfers_to_an_equivalent_new_field(self):
        self.view([TITLE, BODY], browser=True, editor=True)

        def vote(state, questions, *unused):
            if "words" in questions:
                self.view([dict(TITLE, id="d" * 16), BODY], seq=2, browser=True, editor=True)
                return APPROVAL
            return CHOICE | dict(direct_target="edit", table_field="f0", table_literal="v0")

        self.models._decision.ask.side_effect = vote
        self.send("say", text='Write "Spark" in Title')
        self.assertFalse(await self.actions())
        self.assertEqual(self.models._decision.ask.await_count, 2)

    async def test_denied_pair_cannot_be_sent_back_for_another_action(self):
        self.view([TITLE])
        self.models._decision.ask.side_effect = [
            CHOICE | dict(direct_target="edit", table_field="f0", table_literal="v0"),
            APPROVAL | dict(words="no"),
        ]
        self.send("say", text='Write "Spark" in Title')
        self.assertFalse(await self.actions())
        self.models._reasoning.reason.assert_not_awaited()
        kinds = [m["event"] for m in self.events]
        self.assertNotIn("question", kinds)
        self.assertNotIn("error", kinds)
        self.assertEqual(kinds.count("reply"), 1)
        self.models._reasoning.resolve.assert_not_awaited()

    async def test_keyboard_review_is_structured_only_for_current_verified_origin(self):
        self.view([dict(TITLE, tab_origin=True), item("d", "City")])
        self.models._decision.ask.side_effect = [
            CHOICE | dict(direct_target="traverse", table_key="back"),
            dict(gesture="yes", safe="allow"),
        ]
        self.send("say", text="Press Shift Tab once")
        (event,) = await self.actions()
        self.assertEqual(
            event["action"], dict(op="key", key="tab", modifiers=["shift"], origin=TITLE["id"])
        )
        self.assertEqual(self.models._decision.ask.await_count, 2)
        self.assert_structured()

    async def test_first_scan_overlaps_intent_but_precedes_review(self):
        self.send(
            "frame", app="com.google.Chrome", window="one", target="a" * 16, seq=1, image="pixels1"
        )

        def vote(state, questions, *unused):
            if "gesture" in questions:
                self.assertIn("Verified", state["focus"])
                return dict(gesture="yes", safe="allow")
            self.assertIn("table_key", questions)
            self.assertIn("pending", state["foreground_form"]["focus"])
            self.send(
                "controls", window="one", seq=1, service="other", items=[dict(BODY, tab_origin=True)]
            )
            return CHOICE | dict(direct_target="traverse", table_key="back")

        self.models._decision.ask.side_effect = vote
        self.send("say", text="Press Shift+Tab once")
        (event,) = await self.actions()
        self.assertEqual(
            event["action"], dict(op="key", key="tab", modifiers=["shift"], origin=BODY["id"])
        )
        self.assertEqual(self.models._decision.ask.await_count, 2)
        self.assert_structured()

    async def test_repaint_at_end_of_intent_uses_the_single_browser_scan_fence(self):
        self.send(
            "frame", app="com.google.Chrome", window="one", target="a" * 16, seq=1, image="pixels1"
        )
        items = [dict(BODY, tab_origin=True)]
        scan = self.session.desktop.visible_controls
        self.session.desktop.visible_controls = AsyncMock(wraps=scan)

        def vote(state, questions, *unused):
            if "gesture" in questions:
                self.assertIn("Verified", state["focus"])
                return dict(gesture="yes", safe="allow")
            self.send("controls", window="one", seq=1, service="other", items=items)
            self.send(
                "frame", app="com.google.Chrome", window="one", target="a" * 16, seq=2, image="pixels2"
            )
            return CHOICE | dict(direct_target="traverse", table_key="tab")

        self.models._decision.ask.side_effect = vote
        self.send("say", text="Press Tab")
        self.assertFalse(await self.actions())
        self.session.desktop.visible_controls.assert_awaited_once()
        self.send("controls", window="one", seq=2, service="other", items=items)
        (event,) = await self.actions()
        self.assertEqual(event["seq"], 2)
        self.assertEqual(event["action"]["origin"], BODY["id"])
        self.session.desktop.visible_controls.assert_awaited_once()
        self.assertEqual(self.models._decision.ask.await_count, 2)
        self.assert_structured()

    async def test_pending_gesture_cannot_guess_focus_or_inherit_an_intervening_change(self):
        for case in ("pending", "incomplete", "switch", "focus"):
            with self.subTest(case=case):
                self.send(
                    "frame", app="example.notes", window="one", target="a" * 16, seq=1, image="pixels"
                )
                direct = DirectChoices.snapshot("Press Tab", self.session.frame, {"chrome"}, [])
                revision = self.session.desktop.control_revision
                direct.collect(CHOICE | dict(direct_target="traverse", table_key="tab"))
                if case == "incomplete":
                    self.send("controls", window="one", seq=1, incomplete=True, items=[])
                if case == "switch":
                    self.send(
                        "frame",
                        app="example.notes",
                        window="two",
                        target="b" * 16,
                        seq=2,
                        image="pixels",
                    )
                if case == "focus":
                    self.send("controls", window="one", seq=1, items=[dict(TITLE, tab_origin=True)])
                if case != "pending":
                    self.view([item("d", "City", tab_origin=True)], seq=3)
                direct.bind_pending_focus(self.session.desktop, "Press Tab", revision)
                self.assertIsNone(await direct.for_review(self.session.desktop))
                self.session.desktop.reset()
        self.models._decision.ask.assert_not_called()

    async def test_leading_transition_still_requires_a_new_explicit_direction_and_review(self):
        self.view([dict(TITLE, tab_origin=True), item("d", "City")])
        self.models._decision.ask.side_effect = [
            CHOICE | dict(direct_target="traverse", table_key="back"),
            dict(gesture="yes", safe="allow"),
        ]
        self.send("say", text="再按一次 Shift+Tab。")
        (event,) = await self.actions()
        self.assertEqual(
            event["action"], dict(op="key", key="tab", modifiers=["shift"], origin=TITLE["id"])
        )
        self.assert_structured()

    def test_transition_does_not_offer_compound_or_unbound_navigation(self):
        controls = [dict(TITLE, tab_origin=True), item("d", "City")]
        self.view(controls)
        for request, items in [
            ("先写名字再按键。", controls),
            ("Then press Tab and type next", controls),
            ("再按一下回车，然后再按 Tab", controls),
            ("Then press Tab", [TITLE]),
            ("“Title” then press Tab", controls),
        ]:
            direct = DirectChoices.snapshot(request, self.session.frame, {"chrome"}, items)
            self.assertFalse(direct and direct.table and direct.table.traversal)
        direct = DirectChoices.snapshot("Then press Tab", self.session.frame, {"chrome"}, controls)
        self.assertTrue(direct.table.tab_origin)
        self.assertFalse(direct.apps or direct.table.fields or direct.table.passages)
        direct.collect(CHOICE | dict(direct_scope="other", direct_target="traverse", table_key="tab"))
        self.assertIsNone(direct.action)

    async def test_keyboard_review_without_origin_requires_visual_evidence(self):
        self.view([TITLE])
        self.models._decision.ask.side_effect = [
            CHOICE | dict(direct_target="traverse", table_key="tab"),
            dict(gesture="yes", safe="deny"),
        ]
        self.send("say", text="Press Tab")
        self.assertFalse(await self.actions())
        self.assertEqual(self.models._decision.ask.await_args.args[2], "pixels1")
        self.models._reasoning.resolve.assert_not_called()
        self.models._reasoning.reason.assert_not_called()

    async def test_focus_move_even_with_same_pixels_invalidates_traversal(self):
        self.view([dict(TITLE, tab_origin=True), item("d", "City")])

        def vote(state, questions, *unused):
            if "gesture" in questions:
                self.send(
                    "controls", window="one", seq=1, items=[TITLE, item("d", "City", tab_origin=True)]
                )
                return dict(gesture="yes", safe="allow")
            return CHOICE | dict(direct_target="traverse", table_key="tab")

        self.models._decision.ask.side_effect = vote
        self.send("say", text="Press Tab")
        self.assertFalse(await self.actions())
        self.models._reasoning.reason.assert_not_awaited()
        kinds = [m["event"] for m in self.events]
        self.assertNotIn("question", kinds)
        self.assertNotIn("error", kinds)
        self.assertEqual(kinds.count("reply"), 1)

    async def test_unchanged_focus_survives_both_repaints_and_reordered_scan(self):
        fields = [dict(TITLE, tab_origin=True), item("d", "City")]
        self.view(fields)

        def vote(state, questions, *unused):
            if "gesture" in questions:
                self.view(fields, seq=3)
                return dict(gesture="yes", safe="allow")
            self.view(fields[::-1], seq=2)
            return CHOICE | dict(direct_target="traverse", table_key="back")

        self.models._decision.ask.side_effect = vote
        self.send("say", text="Press Shift Tab")
        (event,) = await self.actions()
        self.assertEqual(event["seq"], 3)
        self.assertEqual(
            event["action"], dict(op="key", key="tab", modifiers=["shift"], origin=TITLE["id"])
        )
        self.assertEqual(self.models._decision.ask.await_count, 2)
        self.assert_structured()

    async def test_browser_area_traverses_on_a_fresh_scan_without_an_image_vote(self):
        fields = [dict(BODY, tab_origin=True)]
        self.view(fields, browser=True)

        def vote(state, questions, *unused):
            if "gesture" in questions:
                self.view(fields, seq=2, browser=True)
                return dict(gesture="yes", safe="allow")
            return CHOICE | dict(direct_target="traverse", table_key="tab")

        self.models._decision.ask.side_effect = vote
        self.send("say", text="按一次 Tab")
        (event,) = await self.actions()
        self.assertEqual(event["seq"], 2)
        self.assertEqual(event["action"]["origin"], BODY["id"])
        self.assertEqual(self.models._decision.ask.await_count, 2)
        self.assert_structured()

    async def test_changed_then_restored_focus_does_not_revive_a_navigation_vote(self):
        fields = [dict(TITLE, tab_origin=True), item("d", "City")]
        self.view(fields)

        def vote(state, questions, *unused):
            if "gesture" in questions:
                self.view([TITLE, item("d", "City", tab_origin=True)], seq=2)
                self.view(fields, seq=3)
                return dict(gesture="yes", safe="allow")
            return CHOICE | dict(direct_target="traverse", table_key="tab")

        self.models._decision.ask.side_effect = vote
        self.send("say", text="Press Tab")
        self.assertFalse(await self.actions())

    async def test_visual_traversal_cannot_transfer_a_vote_across_repaint(self):
        self.view([TITLE])

        def vote(state, questions, *unused):
            if "gesture" in questions:
                self.view([TITLE], seq=2)
                return dict(gesture="yes", safe="allow")
            return CHOICE | dict(direct_target="traverse", table_key="tab")

        self.models._decision.ask.side_effect = vote
        self.send("say", text="Press Tab")
        self.assertFalse(await self.actions())

    async def test_new_item_requires_distinct_fresh_form_and_two_reviews(self):
        self.view([item("f", "New", "AXButton")], browser=True)
        self.models._decision.ask.side_effect = [
            CHOICE | dict(direct_target="initialize"),
            dict(create="yes", activate="b0"),
            dict(table_field="f0", table_literal="v0"),
            APPROVAL,
        ]
        self.send("say", text='Start a new draft with title "Orchid"')
        (button,) = await self.actions()
        self.assertEqual(button["action"], dict(op="press", id="f" * 16))
        self.send("receipt", id=button["id"], result="ok")
        self.view([item("e", "To recipients"), TITLE, BODY], seq=2, browser=True, editor=True)
        _, entry = await self.actions()
        self.assertEqual(entry["seq"], 2)
        self.assertEqual(entry["action"], dict(op="fill", fields=[dict(id=TITLE["id"], text="Orchid")]))
        self.assertEqual(self.models._decision.ask.await_count, 4)
        self.assert_structured()

    async def test_negative_creation_veto_suppresses_other_pending_votes(self):
        self.view([item("f", "New", "AXButton")], browser=True)
        self.models._decision.ask.side_effect = [
            CHOICE | dict(direct_target="initialize"),
            Abstained({"create": "no"}),
        ]
        self.send("say", text='Start a new draft with title "Orchid"')
        self.assertFalse(await self.actions())
        self.assert_structured()

    async def test_partial_never_starts_reasoner_and_matching_commit_may_resolve(self):
        gate = asyncio.Event()
        self.models._decision.ask.side_effect = Abstained({})
        self.models._reasoning.resolve.return_value = {"answer": "yes"}

        async def resolve():
            with prediction(88, gate):
                self.assertEqual(identifiers()["provisional"], 1)
                result = await self.models.ask(
                    {}, {"answer": question("Is this a command?", {"yes": "yes", "no": "no"})}
                )
                self.assertEqual(identifiers()["provisional"], 0)
                return result

        task = asyncio.create_task(resolve())
        await self.actions()
        self.assertFalse(task.done())
        self.models._reasoning.resolve.assert_not_awaited()
        gate.set()
        self.assertEqual(await task, {"answer": "yes"})
        self.models._reasoning.resolve.assert_awaited_once()

    async def test_superseded_prediction_is_cancelled_before_resolution(self):
        self.models._decision.ask.side_effect = Abstained({})
        with prediction(17, asyncio.Event()):
            task = asyncio.create_task(
                self.models.ask({}, {"answer": question("Choose", {"a": "a", "b": "b"})})
            )
        await self.actions()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.models._reasoning.resolve.assert_not_awaited()

    def test_named_draft_values_preserve_quoted_punctuation_and_control_order(self):
        fields = [item("d", "City"), item("f", "Landmark")]
        result = named_values(
            "Set the landmark to “St. Paul's.” and the city to London. Keep other fields empty.", fields
        )
        self.assertEqual([v["text"] for v in result], ["London", "St. Paul's."])
        self.assertEqual([v["id"] for v in result], ["d" * 16, "f" * 16])
        self.assertEqual(named_values("City: Rome and city: Berlin", fields), [])
        self.assertEqual(named_values("City: “Landmark: Oak”", fields), [])
        translated = named_values(
            "标题设为春雨，介绍填写「傍晚。」。不要改其他字段", [item("a", "标题"), item("b", "介绍")]
        )
        self.assertEqual([v["text"] for v in translated], ["春雨", "傍晚。"])

    async def test_grouped_literals_never_bypass_the_complete_field_review(self):
        self.view([item("a", "Project"), item("b", "Region")])
        self.models._decision.ask.side_effect = [
            {
                "intent": "command",
                "routing": "general",
                "window": "w0",
                "visibility": "inspect",
                "distinction": "front",
            },
            {"matches": "no", "safe": "allow", "scope_a0": "routine"},
        ]
        self.send(
            "say",
            text="Set the project to Granite and the region to Singapore. Leave any other document fields untouched.",
        )
        self.assertFalse(await self.actions())
        self.models._reasoning.reason.assert_not_called()
        review = self.models._decision.ask.await_args
        self.assertEqual(
            [v["text"] for v in review.args[0]["empty_fields_to_fill"]], ["Granite", "Singapore"]
        )

    def test_unique_and_safe_controls_only(self):
        for controls in (
            [TITLE, dict(TITLE, id="d" * 16)],
            [TITLE, dict(BODY, modal=True)],
            [TITLE, dict(BODY, id=TITLE["id"])],
            [item("a", "Credit card"), item("b", "CC")],
        ):
            self.assertFalse(writable_fields(controls, {"fill", "insert"}))
        self.assertIn("晚霞", literals("标题是晚霞。"))
        self.assertIn("Sunrise", literals("Create an item called Sunrise."))
        self.view([TITLE])
        frame = self.session.frame
        self.assertIsNone(
            OperationTable.build("Enter “notes”", frame, [TITLE, dict(TITLE, id="d" * 16)], None)
        )
        self.assertIsNone(
            DirectChoices.snapshot("Enter “notes”", frame, {"chrome"}, [TITLE, dict(TITLE, id="d" * 16)])
        )

    def test_punctuation_options_bind_exact_source_slices_only(self):
        self.view([TITLE])
        for request, raw, sentence in [
            ("Write Rehearsal.", "Rehearsal", "Rehearsal."),
            ("写下下周见。", "下周见", "下周见。"),
        ]:
            table = OperationTable.build(request, self.session.frame, [TITLE], None)
            self.assertEqual(set(table.spans), {raw, sentence})
            names = table.literal_question()["criteria"]
            self.assertEqual(set(names), {"v0", "v1", "none"})
            for i, value in enumerate(table.spans):
                key = f"v{i}"
                self.assertTrue(names[key].endswith(value))
                edit = table.field_edit(dict(table_field="f0", table_literal=key))
                self.assertEqual(edit.fields[0].text, value)
            self.assertIsNone(table.field_edit(dict(table_field="f0", table_literal="none")))
        quoted = OperationTable.build("Write “Harbor.”", self.session.frame, [TITLE], None)
        self.assertEqual(quoted.literal_question()["criteria"]["v0"], "Harbor.")

    def test_protocol_rejects_non_navigation_and_duplicate_focus(self):
        self.assertNotIn("origin", Key(op="key", key="tab").model_dump())
        for k, mods in [("enter", []), ("tab", ["cmd"]), ("tab", ["shift", "shift"])]:
            with self.assertRaises(ValidationError):
                Key(op="key", key=k, modifiers=mods, origin=TITLE["id"])
        for items in [
            [dict(TITLE, tab_origin=True), item("d", "City", tab_origin=True)],
            [dict(BODY, tab_origin=True)],
            [dict(TITLE, tab_origin=True), dict(TITLE, label="Same ID")],
            [dict(TITLE, tab_origin=True, modal=True)],
        ]:
            with self.assertRaises(ValidationError):
                Controls(event="controls", epoch=1, window="one", seq=1, items=items)
        with self.assertRaises(ValidationError):
            Controls(
                event="controls",
                epoch=1,
                window="one",
                seq=1,
                service="gmail",
                editor=True,
                items=[dict(BODY, tab_origin=True)],
            )
