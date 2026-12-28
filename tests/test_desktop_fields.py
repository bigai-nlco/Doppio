"""Regression checks for switching into a web editor and acting on current controls."""

import asyncio
import base64
import io
import time
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image, ImageDraw
from pydantic import ValidationError

from doppio.actions import Open, Plan, Press
from doppio.adapters.desktop import NativeDesktop
from doppio.core.perception import editor_comparison
from doppio.core.selection import select
from doppio.core.shortcuts import DirectChoices
from doppio.core.workflows.editing import (
    editor_review_frame,
    fields_arrived,
    focus_empty_field,
    refresh_named_entry,
)
from doppio.core.workflows.navigation import (
    in_place,
    launch_destination,
    open_editor,
    ready_page,
    verify_editor,
)
from doppio.domain.context import ControlBinding, Conversation, Frame, Settings
from doppio.domain.decisions import FieldNotPosted, MissingTarget, Rejected, UnverifiedReaction
from doppio.domain.events import Control, Controls, Observation, Receipt
from doppio.domain.tasks import TaskBook

EMPTY = {"role": "AXEmptyField", "id": "2" * 16, "label": "Summary"}
BUTTON = {"role": "AXButton", "id": "3" * 16, "label": "New message"}


def fill(fields):
    return Plan.model_validate({"alternatives": [{"op": "fill", "fields": fields}]})


class FieldContract(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.entry = {"id": EMPTY["id"], "text": "Orange"}
        self.state = dict(
            current_request="Set the summary to Orange",
            source="speech",
            controls=[EMPTY],
            available_ops=["fill"],
            continuous=True,
        )

    def test_one_to_four_plain_text_fields(self):
        for entries in (
            [],
            [self.entry] * 2,
            [dict(self.entry, text="a\nb")],
            [dict(self.entry, text="")],
            [dict(self.entry, send=True)],
            [dict(self.entry, id=str(i) * 16) for i in range(5)],
        ):
            with self.assertRaises(ValidationError):
                fill(entries)
        self.assertEqual(len(fill([self.entry]).alternatives[0].fields), 1)

    async def test_insert_at_a_rich_editor_caret_is_separate_from_filling_an_empty_field(self):
        action = {"op": "insert", **self.entry}
        candidate = Plan.model_validate({"alternatives": [action]})
        for invalid in [
            dict(action, text="\n"),
            dict(action, id="unknown"),
            dict(action, overwrite=True),
        ]:
            with self.assertRaises(ValidationError):
                Plan.model_validate({"alternatives": [invalid]})
        with self.assertRaises(ValidationError):
            Plan.model_validate({"alternatives": [action, action]})
        policy = AsyncMock()
        field = dict(EMPTY, role="AXInsertField")
        state = self.state | {"controls": [field], "available_ops": ["insert"]}
        for bad in (
            {"controls": [EMPTY]},
            {"controls": [field, field]},
            {"source": "proactive"},
            {"controls": []},
            {"available_ops": ["type", "fill"]},
        ):
            with self.assertRaises(Rejected):
                await select(policy, candidate, state | bad)
        policy.ask.assert_not_awaited()
        verdict = {"matches": "yes", "safe": "allow", "scope_a0": "routine"}
        policy.ask.return_value = verdict
        self.assertIs(await select(policy, candidate, state), candidate._routine)
        self.assertIn("insert_at_caret", policy.ask.await_args.args[0])
        policy.ask.return_value = verdict | {"safe": "deny"}
        with self.assertRaises(Rejected):
            await select(policy, candidate, state)
        self.assertIsNone(candidate._routine)

    async def test_only_current_empty_controls_and_two_reviews(self):
        policy = AsyncMock()
        proposal = fill([self.entry])
        for update in [
            {"controls": []},
            {"controls": [EMPTY, EMPTY]},
            {"controls": [dict(EMPTY, role="AXButton")]},
            {"source": "content"},
            {"source": "proactive"},
            {"available_ops": []},
        ]:
            with self.assertRaises(Rejected):
                await select(policy, proposal, self.state | update)
        policy.ask.assert_not_awaited()
        verdict = {"matches": "yes", "safe": "allow", "scope_a0": "routine"}
        policy.ask.return_value = verdict
        action = await select(policy, proposal, self.state, "unrelated pixels")
        self.assertIs(action, proposal._routine)
        self.assertEqual(len(policy.ask.await_args.args), 2)
        policy.ask.return_value = verdict | {"scope_a0": "confirm"}
        await select(policy, proposal, self.state)
        self.assertIsNone(proposal._routine)
        for denial in ({"matches": "no"}, {"safe": "deny"}):
            policy.ask.return_value = verdict | denial
            with self.assertRaises(Rejected):
                await select(policy, proposal, self.state)

    def test_context_is_bounded_and_cancel_drops_every_answer(self):
        state = Conversation()
        for i in range(6):
            state.ask(str(i), "Which?", state.clarification)
        self.assertEqual([q["request"] for q in state.clarification["earlier"]], ["2", "3", "4"])
        state.destination = "notes"
        state.forget()
        self.assertFalse(state.destination or state.clarification)

    async def test_in_place_selection_rejects_a_tab_change(self):
        work = Mock()
        work.desktop.service = "gmail"
        work.desktop.controls = [BUTTON, EMPTY]
        work.desktop.visible_controls = AsyncMock()
        work.models.ask = AsyncMock(return_value={"activate": "b0"})
        action = Open(op="open", target="gmail_compose")
        self.assertEqual(await in_place(work, "New message", action), Press(op="press", id=BUTTON["id"]))
        self.assertNotIn(EMPTY["label"], str(work.models.ask.await_args))
        work.desktop.service = None
        with self.assertRaises(MissingTarget):
            await in_place(work, "New message", action)
        work.desktop.service = "gmail"

        async def switch(*args):
            work.desktop.service = None
            return {"activate": "b0"}

        work.models.ask.side_effect = switch
        with self.assertRaises(Rejected):
            await in_place(work, "New message", action)
        work.desktop.dispatch.assert_not_called()

    def editor_setup(self):
        work = Mock(task=None)
        work.settings = Settings.start(Control(event="control", mode="start", epoch=1, apps=["gmail"]))
        work.state = Conversation()
        work.desktop.service = "gmail"
        work.desktop.editor = False
        work.desktop.controls = [BUTTON]
        work.desktop.visible_controls = AsyncMock()
        work.desktop.dispatch = AsyncMock(return_value="clicked")
        work.desktop.next_frame = AsyncMock(side_effect=TimeoutError)
        work.models.ask = AsyncMock(return_value={"activate": "b0"})
        before = Frame(1, "w", "com.google.Chrome", "inbox", 0)
        work.desktop.frame = before

        async def repaint(*args, **kwargs):
            work.desktop.frame = Frame(2, "w", before.app, "changed", 1)
            return work.desktop.frame

        work.desktop.settle = AsyncMock(side_effect=repaint)
        return work, Open(op="open", target="gmail_compose"), before

    async def test_selection_evidence_cannot_verify_an_unrelated_click_or_style(self):
        selected = "Nonempty text selection observed. Check the selected words."
        styled = "Style shortcut posted to a nonempty selection. Verify the result."
        click = {"op": "click", "button": "double", "x": 0.3, "y": 0.5}
        key = {"op": "key", "key": "u", "modifiers": ["cmd"]}
        for action, info, timestamp, expected in (
            (click, selected, 71, {"double_click_posted", "selection_nonempty"}),
            (click, "posted", 71, {"double_click_posted"}),
            (click, selected, None, set()),
            (dict(click, button="left"), selected, 71, set()),
            (key, styled, 71, {"style_shortcut_posted"}),
            (dict(key, key="f"), styled, 71, set()),
        ):
            metrics = set()
            desktop = NativeDesktop(
                Mock(), lambda name, value, seen=metrics: seen.add(name), Mock(), lambda: True
            )

            def respond(event, *, id, desktop=desktop, info=info, stamp=timestamp, **kw):
                desktop.receive(
                    Receipt(event="receipt", epoch=1, id=id, result="ok", info=info, posted_at_ns=stamp)
                )

            desktop.emit = respond
            desktop.observe(
                Observation(
                    event="frame", epoch=1, app="com.google.Chrome", window="w", seq=1, image="x"
                )
            )
            await desktop.dispatch(action, desktop.frame, routine=True)
            names = {"double_click_posted", "selection_nonempty", "style_shortcut_posted"}
            self.assertEqual(metrics & names, expected)

    async def test_only_explicit_preflight_failure_allows_focus_recovery(self):
        action = fill([self.entry]).alternatives[0].model_dump()
        for result, timestamp, routine, count, recoverable in (
            ("Field changed or unavailable", None, True, 1, True),
            ("Field changed or unavailable", 100, True, 1, False),
            ("Field changed or unavailable", None, False, 1, False),
            ("Field changed or unavailable", None, True, 2, False),
            ("Field focus interrupted", None, True, 1, False),
            ("Field length unconfirmed. Inspect before continuing.", None, True, 1, False),
        ):
            desktop = NativeDesktop(Mock(), Mock(), Mock(), lambda: True)

            def refuse(event, *, id, desktop=desktop, result=result, timestamp=timestamp, **kw):
                desktop.receive(
                    Receipt(event="receipt", epoch=1, id=id, result=result, posted_at_ns=timestamp)
                )

            desktop.emit = refuse
            desktop.observe(
                Observation(
                    event="frame", epoch=1, app="com.google.Chrome", window="w", seq=1, image="x"
                )
            )
            with self.assertRaises(Rejected) as raised:
                await desktop.dispatch(
                    action | {"fields": [self.entry] * count}, desktop.frame, routine=routine
                )
            self.assertEqual(isinstance(raised.exception, FieldNotPosted), recoverable)

    def test_late_field_scan_can_only_discard_a_pending_visual_step(self):
        work, _, frame = self.editor_setup()
        state = self.state | {"active_service": "other", "available_ops": ["click", "type"]}
        work.desktop.service = "other"
        plan = Plan.model_validate({"alternatives": [{"op": "click", "x": 0.3, "y": 0.6}]})
        self.assertFalse(fields_arrived(work, state, plan, frame))
        work.desktop.controls = [EMPTY]
        self.assertFalse(fields_arrived(work, state, plan, frame))
        work.desktop.editor = True
        self.assertTrue(fields_arrived(work, state, plan, frame))
        for change in (
            {"active_service": "gmail"},
            {"available_ops": ["fill", "click"]},
            {"source": "proactive"},
            {"continuous": False},
        ):
            self.assertFalse(fields_arrived(work, state | change, plan, frame))
        self.assertFalse(fields_arrived(work, state, fill([self.entry]), frame))
        work.desktop.frame = replace(frame, window="new")
        self.assertFalse(fields_arrived(work, state, plan, frame))
        work.desktop.dispatch.assert_not_called()

    async def test_direct_dictation_refreshes_the_nomination_only_on_the_same_document(self):
        work, _, before = self.editor_setup()
        node = dict(EMPTY, role="AXInsertField")
        binding = ControlBinding(node["id"], node["role"], node["label"], "other", False)
        before = replace(before, target="doc", received=time.monotonic(), bindings=(binding,))
        fresh = replace(before, seq=2, image="repaint")
        direct = DirectChoices.snapshot("Type Orange", before, {"chrome"}, [node])
        direct.action = Plan.model_validate(
            {"alternatives": [dict(self.entry, op="insert")]}
        ).alternatives[0]
        work.desktop.controls = [node]
        work.desktop.frame = fresh
        new = await direct.for_review(work.desktop)
        self.assertIs(new.frame, fresh)
        self.assertIs(direct.frame, before)
        self.assertIs(new.action, direct.action)
        for update in [
            dict(bindings=(replace(binding, service="another"),)),
            dict(bindings=(replace(binding, id="9" * 16),)),
            dict(bindings=(replace(binding, role="AXEmptyField"),)),
            dict(target="new-doc"),
            dict(controls_incomplete=True),
            dict(surface_seq=2),
        ]:
            work.desktop.frame = replace(fresh, **update)
            self.assertIsNone(await direct.for_review(work.desktop))
        work.desktop.dispatch.assert_not_called()

    async def test_single_field_plan_repaints_before_review_without_carrying_authority(self):
        for role in ("AXInsertField", "AXEmptyField"):
            work, _, before = self.editor_setup()
            node = dict(EMPTY, role=role)
            binding = ControlBinding(node["id"], role, node["label"], "gmail", True)
            before = replace(before, target="same", received=time.monotonic(), bindings=(binding,))
            fresh = replace(before, seq=2, image="new")
            state = self.state | {"controls": [node], "active_service": "gmail"}
            proposal = (
                fill([self.entry])
                if role == "AXEmptyField"
                else Plan.model_validate({"alternatives": [dict(self.entry, op="insert")]})
            )
            work.desktop.frame = fresh
            work.desktop.controls = [node]
            result = await editor_review_frame(work, state, before, proposal)
            self.assertIs(result, fresh)
            self.assertIsNone(proposal._routine)
            for other in [dict(current_request="Change the summary"), dict(pending_question=True)]:
                self.assertIsNone(await editor_review_frame(work, state | other, before, proposal))
            self.assertIsNone(
                await editor_review_frame(work, state, replace(before, app="native"), proposal)
            )
            self.assertIsNone(
                await editor_review_frame(work, state, replace(before, bindings=()), proposal)
            )
            for change in [
                dict(target="other"),
                dict(surface_seq=2),
                dict(foreground=False),
                dict(controls_incomplete=True),
                dict(incomplete_seq=1),
                dict(bindings=()),
                dict(bindings=(replace(binding, label="Other"),)),
                dict(bindings=(replace(binding, editor=False),)),
                dict(bindings=(binding, replace(binding, id="b" * 16))),
            ]:
                work.desktop.frame = replace(fresh, **change)
                with self.assertRaises(MissingTarget):
                    await editor_review_frame(work, state, before, proposal)
            work.desktop.frame = fresh
            work.desktop.controls = [dict(node, enabled=False)]
            with self.assertRaises(MissingTarget):
                await editor_review_frame(work, state, before, proposal)
            work.desktop.dispatch.assert_not_called()
            work.models.select.assert_not_called()

    async def test_named_edit_refresh_requires_same_field_and_new_authority(self):
        for case in ("ok", "more", "stale", "replaced", "newpage", "denied", "takeover"):
            with self.subTest(case=case):
                await self.check_refresh(case)

    async def check_refresh(self, case):
        work, _, before = self.editor_setup()
        node = dict(EMPTY, role="AXInsertField")
        action = Plan.model_validate({"alternatives": [{"op": "insert", **self.entry}]}).alternatives[0]
        state = self.state | {"controls": [node], "active_service": "gmail", "available_ops": ["insert"]}
        fresh = Frame(2, "w", before.app, "blink", 1)

        async def update(seq, window):
            work.desktop.frame = before if case == "stale" else fresh
            work.desktop.controls = [dict(node, id="a" * 16)] if case == "replaced" else [node]
            return work.desktop.frame

        def review(proposal, state, image):
            self.assertEqual(proposal.more, case == "more")
            self.assertEqual(image, fresh.image)
            if case == "takeover":
                raise asyncio.CancelledError()
            if case == "newpage":
                work.desktop.service = "other"
            if case != "denied":
                proposal._routine = action
            return action

        work.desktop.next_frame = AsyncMock(side_effect=update)
        work.models.select = AsyncMock(side_effect=review)
        attempt = refresh_named_entry(work, state, action, before, more=case == "more")
        if case in {"ok", "more"}:
            self.assertIs(await attempt, fresh)
            work.models.select.assert_awaited_once()
        else:
            with self.assertRaises(asyncio.CancelledError if case == "takeover" else Rejected):
                await attempt
        work.desktop.dispatch.assert_not_called()

    async def test_unchanged_form_after_preflight_refusal_never_guesses_tab_order(self):
        for case in ("ok", "refused", "lost_anchor", "changed_field"):
            with self.subTest(case=case):
                work, _, before = self.editor_setup()
                work.visual_decisions = True
                before = replace(before, target="a" * 16)
                work.desktop.frame = before
                work.desktop.controls = [BUTTON, EMPTY]
                action = fill([self.entry]).alternatives[0]
                state = self.state | {
                    "controls": [BUTTON, EMPTY],
                    "active_service": "gmail",
                    "available_ops": ["fill", "key"],
                }

                async def update(*args, work=work, before=before, case=case):
                    work.desktop.frame = replace(before, seq=2)
                    if case == "lost_anchor":
                        work.desktop.controls = [EMPTY]
                    if case == "changed_field":
                        work.desktop.controls = [BUTTON, dict(EMPTY, id="4" * 16)]
                    return work.desktop.frame

                def approve(plan, *_):
                    plan._routine = plan.alternatives[0]
                    return plan._routine

                work.desktop.next_frame = AsyncMock(side_effect=update)
                work.models.select = AsyncMock(side_effect=approve)
                if case == "refused":
                    work.desktop.dispatch.side_effect = FieldNotPosted("Not posted")
                attempt = focus_empty_field(work, state, action, before)
                if case == "ok":
                    await attempt
                else:
                    with self.assertRaises(Rejected):
                        await attempt
                work.models.ask.assert_not_awaited()
                if case in ("ok", "refused"):
                    work.desktop.dispatch.assert_awaited_once_with(
                        action.model_dump(), work.desktop.frame, routine=True
                    )
                else:
                    work.desktop.dispatch.assert_not_awaited()

    async def test_already_focused_recovery_needs_fresh_matching_field_without_tab(self):
        for case in ("ok", "disagree", "changed", "filled", "duplicate", "denied", "refused"):
            with self.subTest(case=case):
                work, _, before = self.editor_setup()
                work.visual_decisions = True
                work.desktop.controls = [EMPTY]
                work.models.ask.return_value = {
                    "focus": "current",
                    "effect": "focus_only" if case == "disagree" else "stay",
                }
                fresh = Frame(2, "w", before.app, "caret", 1)
                action = fill([self.entry]).alternatives[0]

                async def refresh(*args, work=work, fresh=fresh, case=case):
                    work.desktop.frame = fresh
                    if case == "changed":
                        work.desktop.controls = [dict(EMPTY, id="a" * 16)]
                    if case == "filled":
                        work.desktop.controls = [dict(EMPTY, role="AXFocusedField")]
                    if case == "duplicate":
                        work.desktop.controls = [EMPTY, dict(EMPTY, id="b" * 16)]
                    return fresh

                def choose(proposal, *_args, case=case):
                    chosen = proposal.alternatives[0]
                    if case != "denied":
                        proposal._routine = chosen
                    return chosen

                work.desktop.next_frame = AsyncMock(side_effect=refresh)
                work.models.select = AsyncMock(side_effect=choose)
                if case == "refused":
                    work.desktop.dispatch.side_effect = FieldNotPosted("No input")
                state = self.state | {"active_service": "gmail", "available_ops": ["key", "fill"]}
                attempt = focus_empty_field(work, state, action, before)
                if case == "ok":
                    await attempt
                else:
                    with self.assertRaises(Rejected):
                        await attempt
                if case in {"ok", "refused"}:
                    work.desktop.dispatch.assert_awaited_once_with(
                        action.model_dump(), fresh, routine=True
                    )
                else:
                    work.desktop.dispatch.assert_not_awaited()

    async def test_focus_recovery_requires_an_unambiguous_empty_field_and_two_votes(self):
        for case in (
            "next",
            "previous",
            "uncertain",
            "suggestion",
            "denied",
            "changed",
            "filled",
            "duplicate",
            "unbound",
            "stale",
            "rejected",
            "block_tab",
            "block_fill",
        ):
            with self.subTest(case=case):
                work, _, before = self.editor_setup()
                work.desktop.service = "other"
                work.visual_decisions = True
                work.desktop.controls = [EMPTY, BUTTON]
                work.models.ask.return_value = {
                    "focus": "stop"
                    if case == "uncertain"
                    else "previous"
                    if case == "previous"
                    else "next",
                    "effect": "stop" if case == "suggestion" else "focus_only",
                }
                target = dict(EMPTY, id="4" * 16)
                if case in {"block_tab", "block_fill"}:
                    before = work.desktop.frame = replace(before, received=time.monotonic())
                    work.task = TaskBook().begin("Fill the summary", before)
                    work.task.amend("", "Leave the other fields unchanged")
                    work.models.ask.side_effect = [
                        work.models.ask.return_value,
                        {"constraint_check": "outside" if case == "block_tab" else "within"},
                        {"constraint_check": "outside"},
                    ]

                async def move(*args, work=work, before=before, target=target, case=case, **kwargs):
                    work.desktop.frame = Frame(2, "w", before.app, "new view", time.monotonic())
                    work.desktop.controls = [target, BUTTON]
                    if case == "changed":
                        work.desktop.service = "gmail"
                    if case == "filled":
                        work.desktop.controls[0] = dict(target, role="AXFocusedField")
                    if case == "duplicate":
                        work.desktop.controls.append(EMPTY)
                    if case == "unbound":
                        work.desktop.controls.remove(BUTTON)
                    return work.desktop.frame

                work.desktop.settle.side_effect = move

                def choose(plan, *args, work=work, target=target, case=case):
                    action = plan.alternatives[0]
                    if case != "denied" and not (case == "rejected" and action.op == "fill"):
                        plan._routine = action
                    if case == "stale" and action.op == "fill":
                        work.desktop.controls[0] = dict(target, id="5" * 16)
                    return action

                work.models.select = AsyncMock(side_effect=choose)
                state = self.state | {
                    "controls": [EMPTY, BUTTON],
                    "active_service": "other",
                    "available_ops": ["key", "fill"],
                }
                attempt = focus_empty_field(work, state, fill([self.entry]).alternatives[0], before)
                if case in ("next", "previous"):
                    await attempt
                    calls = work.desktop.dispatch.await_args_list
                    self.assertEqual(len(calls), 2)
                    self.assertEqual(
                        calls[0].args[0],
                        {
                            "op": "key",
                            "key": "tab",
                            "modifiers": ["shift"] if case == "previous" else [],
                        },
                    )
                    self.assertEqual(
                        calls[1].args[0], {"op": "fill", "fields": [dict(self.entry, id=target["id"])]}
                    )
                    self.assertTrue(all(c.kwargs["routine"] for c in calls))
                else:
                    with self.assertRaises(Rejected):
                        await attempt
                    self.assertEqual(
                        work.desktop.dispatch.await_count,
                        0 if case in ("uncertain", "suggestion", "denied", "block_tab") else 1,
                    )
                    if case in {"block_tab", "block_fill"}:
                        checks = work.models.ask.await_args_list[1:]
                        self.assertEqual(
                            [(c.args[0]["proposal"]["op"], c.args[2]) for c in checks],
                            [("key", before.image)]
                            + ([("fill", "new view")] if case == "block_fill" else []),
                        )

    def track_editor_launch(self, work, source):
        book = TaskBook()
        work.task = book.begin("New message", source)
        work.settings = Settings.start(
            Control(
                event="control", mode="start", epoch=1, apps=["gmail"], continuous=True, control=True
            )
        )

        async def post(action, *args, **kwargs):
            work.task.propose(action, False)
            work.task.acknowledge(True)
            return "posted"

        work.desktop.dispatch.side_effect = post
        return book

    async def test_editor_click_requires_new_evidence_and_never_retries(self):
        for state in ("hover", "old-editor", "editor", "fields", "different-page"):
            work, action, before = self.editor_setup()
            self.assertIn(action.target, work.settings.applications)
            self.track_editor_launch(work, before)
            post = work.desktop.dispatch.side_effect
            work.desktop.editor = state == "old-editor"

            async def dispatch(*args, work=work, state=state, post=post, **kwargs):
                if state in ("editor", "old-editor", "different-page"):
                    work.desktop.editor = True
                if state == "different-page":
                    work.desktop.service = "other"
                if state == "fields":
                    work.desktop.controls = [EMPTY, dict(EMPTY, label="Details", id="4" * 16)]
                return await post(*args, **kwargs)

            work.desktop.dispatch.side_effect = dispatch
            attempt = launch_destination(work, "New message", action, before)
            if state in ("editor", "fields"):
                await attempt
                self.assertEqual(work.state.destination, action.target)
                self.assertEqual(work.task.completion, "visual")
            else:
                with self.assertRaises(UnverifiedReaction):
                    await attempt
                self.assertFalse(work.state.destination)
                self.assertIsNone(work.task.completion)
            work.desktop.dispatch.assert_awaited_once_with(
                {"op": "press", "id": BUTTON["id"]}, before, routine=True
            )

    async def test_unknown_browser_or_missing_button_cannot_spawn_an_editor_tab(self):
        for service, controls in [(None, [BUTTON]), ("gmail", [])]:
            work, action, before = self.editor_setup()
            work.desktop.service = service
            work.desktop.controls = controls
            with self.assertRaises(MissingTarget):
                await open_editor(work, "New message", action, before)
            work.desktop.dispatch.assert_not_awaited()

    async def test_from_another_app_open_parent_then_click_once(self):
        work, action, before = self.editor_setup()
        source = Frame(0, "p", "com.apple.Preview", "document", 0)
        work.desktop.frame = source
        work.desktop.service = None
        work.desktop.controls = []

        async def change(frame, **kwargs):
            if frame == source:
                work.desktop.frame = before
                work.desktop.controls = [BUTTON]
                work.desktop.service = "gmail"
            else:
                work.desktop.frame = Frame(2, "w", before.app, "editor", 1)
                work.desktop.editor = True
            return work.desktop.frame

        work.desktop.settle.side_effect = change
        book = self.track_editor_launch(work, source)
        await launch_destination(work, "New message", action, source)
        self.assertEqual(work.task.completion, "visual")
        book.finish(work.state, failed=False)
        self.assertEqual(work.task.status, "finished")
        self.assertEqual(
            [c.args[0] for c in work.desktop.dispatch.await_args_list],
            [{"op": "open", "target": "gmail"}, {"op": "press", "id": BUTTON["id"]}],
        )

    async def test_service_labels_are_scoped_to_the_image(self):
        desktop = NativeDesktop(Mock(), Mock(), Mock(), lambda: True)
        desktop.frame = Frame(3, "w", "com.google.Chrome", "view", 0)
        desktop.image_seq = 3
        msg = Controls(event="controls", epoch=1, seq=2, window="w", service="gmail", items=[BUTTON])
        desktop.labels(msg)
        self.assertIsNone(desktop.service)
        desktop.labels(msg.model_copy(update={"seq": 3}))
        self.assertEqual(desktop.service, "gmail")
        desktop.reset()
        self.assertIsNone(desktop.service)
        self.assertFalse(desktop.controls)

    async def test_editor_route_does_not_release_field_waiters_until_a_fresh_scan(self):
        desktop = NativeDesktop(Mock(), Mock(), Mock(), lambda: True)
        desktop.observe(
            Observation(
                event="frame", epoch=1, app="com.google.Chrome", window="w", seq=3, image="current"
            )
        )
        editor = Controls(
            event="controls", epoch=1, seq=3, window="w", service="gmail", editor=True, items=[]
        )
        desktop.labels(editor)
        await asyncio.wait_for(desktop.visible_controls(route_only=True), 0.1)
        self.assertTrue(desktop.editor)
        self.assertFalse(desktop.controls)
        pending = asyncio.create_task(desktop.visible_controls())
        await asyncio.sleep(0)
        self.assertFalse(pending.done())
        stale = Controls.model_validate(dict(editor.model_dump(), items=[EMPTY], seq=2))
        desktop.labels(stale)
        await asyncio.sleep(0)
        self.assertFalse(pending.done())
        desktop.labels(stale.model_copy(update={"seq": 3}))
        await asyncio.wait_for(pending, timeout=0.1)
        self.assertEqual(desktop.controls, [EMPTY])

    def test_comparison_needs_two_real_same_size_views_and_more_than_a_caret(self):
        def picture(rect):
            im = Image.new("RGB", (320, 256), "white")
            if rect:
                ImageDraw.Draw(im).rectangle(rect, fill="black")
            data = io.BytesIO()
            im.save(data, "PNG")
            return base64.b64encode(data.getvalue()).decode()

        old = picture(None)
        self.assertIsNone(editor_comparison(old, "broken"))
        self.assertIsNone(editor_comparison(old, old))
        self.assertIsNone(editor_comparison(old, picture((6, 7, 6, 24))))
        self.assertTrue(editor_comparison(old, picture((20, 50, 120, 110))))

    async def test_visual_transition_is_read_only_and_bound_to_the_current_editor_view(self):
        for scenario in ("observed", "unrelated", "changed", "uncertain", "old"):
            with self.subTest(scenario=scenario):
                work, _, before = self.editor_setup()
                work.visual_decisions = True
                before = replace(before, target="a" * 16)
                after = replace(before, image="form", seq=3)
                work.desktop.frame = after
                work.desktop.settle = AsyncMock(return_value=after)
                work.models.ask.return_value = {
                    "transition": "unknown" if scenario == "uncertain" else "opened"
                }
                polls = 0

                async def advance(*args, scenario=scenario, work=work, after=after):
                    nonlocal polls
                    polls += 1
                    if polls > 1:
                        raise TimeoutError
                    await asyncio.sleep(0)
                    if scenario == "changed":
                        work.desktop.frame = replace(after, image="different")
                    elif scenario == "unrelated":
                        work.desktop.service = "other"
                    return work.desktop.frame

                work.desktop.next_frame = advance
                with (
                    patch("doppio.core.workflows.navigation.time") as clock,
                    patch(
                        "doppio.core.workflows.navigation.asyncio.to_thread",
                        new_callable=AsyncMock,
                        return_value="pair",
                    ),
                ):
                    clock.monotonic.side_effect = [0, 1, 1.2, 1.4, 1.6]
                    attempt = verify_editor(work, before, "gmail", scenario == "old", set())
                    if scenario == "observed":
                        await attempt
                    else:
                        with self.assertRaises(UnverifiedReaction):
                            await attempt
                    work.desktop.dispatch.assert_not_awaited()
                    self.assertEqual(work.models.ask.await_count, int(scenario != "old"))

    async def test_waiting_page_does_not_use_first_loading_frame(self):
        work = Mock()
        work.desktop.controls = []

        def frame(i, image):
            return Frame(i, "w", "com.google.Chrome", image, i / 10)

        work.desktop.next_frame = AsyncMock(
            side_effect=[frame(2, "loading"), frame(3, "new"), frame(4, "new"), frame(5, "new")]
        )
        self.assertEqual((await ready_page(work, frame(1, "old"))).seq, 5)
        work.desktop.next_frame.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await ready_page(work, frame(1, "old"))
