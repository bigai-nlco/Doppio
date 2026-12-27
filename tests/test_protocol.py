"""Offline pipe compatibility tests adapted from Freefall tests/test_protocol_spec.py.

See mac/Resources/Freefall-LICENSE.txt. No capture, real providers or OS input.
"""

import ast
import asyncio
import json
import re
import unittest
from copy import deepcopy
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

from jsonschema import Draft202012Validator
from pydantic import ValidationError

from doppio.core.selection import select
from doppio.domain.actions import Plan
from doppio.domain.events import Controls
from doppio.domain.perception import ChangeKind, ModalState, ScanStatus
from doppio.runtime import Session
from doppio.services.playback import play
from protocol.compatibility import incompatible
from protocol.contract import ADAPTERS, OUTBOUND, ROOT, SPEC, render
from protocol.exchange import service_records
from tests.test_backend import config, plan

DOC = json.loads(SPEC.read_text(encoding="utf-8"))
DEFS = DOC["$defs"]
EXAMPLES = json.loads((ROOT / "fixtures/messages.json").read_text(encoding="utf-8"))
CASES = json.loads((ROOT / "fixtures/scenarios.json").read_text(encoding="utf-8"))


def events(side):
    return DEFS[side]["discriminator"]["mapping"]


def emitted():
    """Inventory actual calls, including the raw launch error and the playback callback."""
    for path in (ROOT.parent / "doppio").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            first = node.args[0]
            names = set()
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "emit"
                or (
                    path.name == "playback.py"
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "emit"
                )
            ):
                kind = ast.literal_eval(first)
                names.update(("event", "epoch", "turn"))
                for kw in node.keywords:
                    if kw.arg:
                        names.add(kw.arg)
                    else:
                        # Includes optional routine and takeover fields in **({...} if ... else {}).
                        for obj in ast.walk(kw.value):
                            if isinstance(obj, ast.Dict):
                                names.update(ast.literal_eval(k) for k in obj.keys)
            elif (
                isinstance(node.func, ast.Name)
                and node.func.id == "write"
                and isinstance(first, ast.Dict)
            ):
                fields = {ast.literal_eval(k): v for k, v in zip(first.keys, first.values, strict=True)}
                kind = ast.literal_eval(fields["event"])
                names = set(fields)
            else:
                continue
            yield kind, names, f"{path.name}:{node.lineno}"


class ProtocolContract(unittest.TestCase):
    def test_checked_in_schema_matches_the_models(self):
        self.assertEqual(SPEC.read_text(encoding="utf-8"), render(), "Run make protocol-schema")
        Draft202012Validator.check_schema(DOC)

    def test_version_guard_distinguishes_optional_additions_from_breaking_edits(self):
        revised = deepcopy(DOC)
        fields = revised["$defs"]["Observation"]["properties"]
        fields["extension"] = {"type": "integer"}
        self.assertEqual(incompatible(DOC, revised), [])
        revised["$defs"]["Observation"]["required"].append("extension")
        fields["capturedAtNS"] = fields.pop("captured_at_ns")
        revised["$defs"]["Receipt"]["properties"]["id"]["type"] = "integer"
        del revised["$defs"]["service"]["discriminator"]["mapping"]["pcm_end"]
        self.assertCountEqual(
            incompatible(DOC, revised),
            ["Observation.required", "Observation.captured_at_ns", "Receipt.id", "service.pcm_end"],
        )

    def test_only_selections_can_reference_prior_task_text(self):
        message = CASES["retained_literal"]
        adapter = ADAPTERS["service"]
        adapter.validate_python(message)
        for change in (
            {"literal_task": False},
            {"literal_task": 0},
            {"action": {"op": "key", "key": "a", "modifiers": []}},
        ):
            with self.assertRaises(ValueError):
                adapter.validate_python(message | change)

    def test_queue_binding_requires_a_fresh_row_and_bounded_span(self):
        message = CASES["queued_task"]
        adapter = ADAPTERS["service"]
        adapter.validate_python(message)
        row = message["items"][0]
        for change in (
            {"queued": message["queued"] | {"start": False}},
            {"queued": message["queued"] | {"end": 6}},
            {"queued": message["queued"] | {"id": 2}},
            {"items": [row | {"steps": 1}]},
            {"items": [row | {"status": "running"}]},
            {"revised": 1},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                adapter.validate_python(message | change)

    def test_clarified_amendment_requires_the_revised_row_and_a_committed_turn(self):
        message = CASES["clarified_task"]
        adapter = ADAPTERS["service"]
        adapter.validate_python(message)
        for change in (
            {"clarifying": True},
            {"amendment": message["amendment"] | {"id": 2}},
            {"amendment": message["amendment"] | {"turn": 4}},
            {"amendment": message["amendment"] | {"turn": False}},
            {"revised": None},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                adapter.validate_python(message | change)

    def test_start_binds_only_a_single_new_running_task(self):
        message = CASES["started_task"]
        adapter = ADAPTERS["service"]
        adapter.validate_python(message)
        (row,) = message["items"]
        for change in (
            {"clarifying": True},
            {"started": message["started"] | {"turn": 4}},
            {"started": message["started"] | {"start": 17}},
            {"started": message["started"] | {"id": 2}},
            {"resumed": 1},
            {"revised": 1},
            {"items": [row | {"status": "paused"}]},
            {"items": [row, row | {"status": "paused"}]},
            {"items": [row, row | {"id": 2}]},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                adapter.validate_python(message | change)

    def test_resume_identifies_one_running_task(self):
        message = CASES["resumed_task"]
        adapter = ADAPTERS["service"]
        adapter.validate_python(message)
        (row,) = message["items"]
        for change in (
            {"resumed": False},
            {"resumed": 2},
            {"revised": 1},
            {"items": [row | {"status": "paused"}]},
            {"items": [row | {"bookmark": "a" * 32}]},
            {"items": [row, row | {"id": 2}]},
        ):
            with self.assertRaises(ValidationError):
                adapter.validate_python(message | change)

    def test_revision_identifies_a_live_task_without_echoing_the_request(self):
        message = CASES["revised_task"]
        adapter = ADAPTERS["service"]
        adapter.validate_python(message)
        for invalid in (False, 0, 2, "1"):
            with self.assertRaises(ValidationError):
                adapter.validate_python(message | {"revised": invalid})
        for change in ({"status": "finished"}, {"bookmark": "a" * 32}):
            with self.assertRaises(ValidationError):
                adapter.validate_python(message | {"items": [message["items"][0] | change]})

    def test_shared_examples_and_rejections(self):
        for side, adapter in ADAPTERS.items():
            known = set(events(side))
            self.assertEqual({m["event"] for m in EXAMPLES[side]}, known)
            validator = Draft202012Validator({**DOC, "oneOf": [{"$ref": f"#/$defs/{side}"}]})
            for index, message in enumerate(EXAMPLES[side]):
                with self.subTest(side=side, valid=index):
                    validator.validate(message)
                    adapter.validate_json(json.dumps(message))
                    for bad in [
                        dict(message, unknown=True),
                        *(
                            {k: v for k, v in message.items() if k != key}
                            for key in DEFS[events(side)[message["event"]].split("/")[-1]]["required"]
                        ),
                    ]:
                        self.assertFalse(validator.is_valid(bad))
                        with self.assertRaises(ValidationError):
                            adapter.validate_python(bad)
            malformed = EXAMPLES["invalid_" + side]
            if side == "service":
                malformed = malformed + EXAMPLES["invalid_envelopes"]
            self.assertTrue(malformed)
            for index, message in enumerate(malformed):
                with self.subTest(side=side, invalid=index):
                    self.assertFalse(validator.is_valid(message))
                    with self.assertRaises(ValidationError):
                        adapter.validate_json(json.dumps(message))

    def test_dispatch_operations_cover_the_gate(self):
        verbs = set(DEFS["Proposal"]["properties"]["action"]["discriminator"]["mapping"])
        self.assertEqual(
            {m["action"]["op"] for m in EXAMPLES["service"] if m["event"] == "action"}, verbs
        )
        gate = (ROOT.parent / "mac/Sources/Doppio/Gate.swift").read_text()
        # The main switch handles reviewed operations. Four delegated verbs have early guards.
        body = gate.split("switch r.op {", 1)[1].split("default:", 1)[0]
        cases = re.findall(r"^\s*case (.*?):", body, re.MULTILINE)
        native = {op for group in cases for op in re.findall(r'"(\w+)"', group)}
        native.update(re.findall(r'\bop == "(move|hit|sample|photo)"', gate))
        self.assertEqual(native, verbs)

    def test_python_receives_and_emits_documented_events(self):
        session = ast.parse((ROOT.parent / "doppio/services/session.py").read_text())
        receive = next(
            n for n in ast.walk(session) if isinstance(n, ast.FunctionDef) and n.name == "accept"
        )
        types = {
            n.attr
            for n in ast.walk(receive)
            if isinstance(n, ast.Attribute)
            and isinstance(n.value, ast.Name)
            and n.value.id == "events"
            and n.attr not in {"Message", "MESSAGES"}
        }
        self.assertEqual(types, {s.split("/")[-1] for s in events("client").values()})
        seen = set()
        for event, fields, location in emitted():
            with self.subTest(event=event, source=location):
                seen.add(event)
                definition = DEFS[events("service")[event].split("/")[-1]]
                self.assertLessEqual(fields, set(definition["properties"]))
                # Overlay window is bound by SessionController.emit after the call.
                self.assertLessEqual(set(definition["required"]), fields)
        self.assertEqual(seen, set(events("service")))


class ProtocolScenarios(unittest.IsolatedAsyncioTestCase):
    async def test_incomplete_scan_is_not_an_empty_scan(self):
        await self.start()
        full, incomplete, heartbeat, empty = CASES["coverage"]
        self.session.accept(full)
        self.assertEqual(self.session.desktop.controls, full["items"])
        for record in [incomplete, heartbeat, full]:
            self.session.accept(record)
            self.assertFalse(self.session.desktop.controls)
            self.assertTrue(self.session.desktop.frame.controls_incomplete)
        self.session.accept(empty)
        self.assertFalse(self.session.desktop.frame.controls_incomplete)

    async def test_partial_scan_cannot_dismiss_a_modal(self):
        await self.start()
        modal, repaint, hints, complete = CASES["modal_rescan"]
        reader = self.session.desktop.perception
        self.session.accept(modal)
        before = reader.snapshot()
        self.session.accept(repaint)
        self.session.accept(hints)
        self.assertEqual(reader.snapshot().scan_status, ScanStatus.PARTIAL)
        self.assertEqual(reader.snapshot().modal_state, ModalState.UNKNOWN)
        self.assertNotIn(ChangeKind.MODAL_DISMISSED, reader.changes_since(before).kinds)
        self.session.accept(complete)
        self.assertIn(ChangeKind.MODAL_DISMISSED, reader.changes_since(before).kinds)
        for extra in (
            dict(incomplete=True),
            dict(seq=None),
            dict(shortcut_scope="timeline"),
            dict(items=modal["items"]),
        ):
            with self.assertRaises(ValidationError):
                Controls.model_validate(hints | extra)

    async def test_native_desktop_builds_the_documented_requests(self):
        records = [record async for record in service_records(EXAMPLES)]
        self.assertEqual(records, EXAMPLES["service"])

    async def start(self, *, more=False):
        model = AsyncMock()
        model.config = config()
        model.metric = Mock()
        model.select.side_effect = lambda p, *_: p.alternatives[0]
        first = Plan.model_validate({"alternatives": [CASES["proposal"]["action"]], "more": more})
        model.reason.side_effect = [first, plan()]
        self.messages = []

        def record(message):
            OUTBOUND.validate_python(message)
            self.messages.append(message)

        self.session = Session(model, record)
        self.addAsyncCleanup(self.session.close)
        self.session.ready()
        self.session.accept(EXAMPLES["client"][0] | {"continuous": False})
        self.session.settings = replace(self.session.settings, pace=0)
        self.frame(1, 100)
        self.session.accept(dict(event="say", epoch=1, text="Test"))
        await self.drain()
        (proposal,) = self.output("action")
        self.token = proposal["id"]
        self.assertEqual(proposal | {"id": "pending"}, CASES["proposal"])
        return model

    def frame(self, seq, captured):
        self.session.accept(
            dict(
                event="frame",
                epoch=1,
                seq=seq,
                window="A",
                app="test",
                image=str(seq),
                captured_at_ns=captured,
            )
        )

    def receipt(self, msg):
        self.session.accept(msg | {"id": self.token} if msg["id"] == "pending" else msg)

    def output(self, event):
        return [m for m in self.messages if m["event"] == event]

    async def drain(self):
        for _ in range(8):
            await asyncio.sleep(0)

    async def test_shared_timing(self):
        for case in CASES["timing"]:
            with self.subTest(case["name"]):
                model = await self.start(more=True)
                work = self.session.jobs["work"]
                if case["before_receipt"]:
                    self.frame(2, case.get("captured"))
                self.receipt(CASES["receipts"][1] | {"posted_at_ns": case.get("posted")})
                if not case["before_receipt"]:
                    self.frame(2, case.get("captured"))
                if not case["ready"]:
                    await self.drain()
                    self.assertEqual(model.reason.await_count, 1)
                    self.frame(3, 9007199254740995)
                # Image comparison runs off the event loop. Wait for the actual
                # turn and assert which capture reached the second planning call.
                await asyncio.wait_for(work, 2)
                self.assertEqual(model.reason.await_count, 2)
                self.assertEqual(model.reason.await_args.args[1], "2" if case["ready"] else "3")
                self.assertFalse(self.output("error"))
                await self.session.close()

    async def test_barrier_revokes_pending_action_and_late_receipt(self):
        for case in CASES["barriers"]:
            with self.subTest(case["trigger"]["event"]):
                await self.start()
                self.session.accept(case["trigger"])
                self.assertEqual(self.output("invalidate")[-1], case["ack"])
                for receipt in CASES["receipts"]:
                    self.receipt(receipt)
                await self.drain()
                self.assertFalse(self.session.pending)
                self.assertFalse(self.session.history)
                self.assertEqual(len(self.output("action")), 1)
                for packet in [*case["ignore"], *CASES["late"], CASES["current"]]:
                    OUTBOUND.validate_python(packet)
                await self.session.close()

    async def test_only_first_matching_receipt_counts(self):
        await self.start()
        wrong, first, duplicate = CASES["receipts"]
        self.receipt(wrong)
        self.receipt(first | {"epoch": 2})
        await self.drain()
        self.assertTrue(self.session.pending)
        self.receipt(first)
        self.receipt(duplicate)
        await self.drain()
        self.assertEqual([x["receipt"] for x in self.session.history], ["first"])

    async def test_permission_vote_only_marks_eligible_requests(self):
        for case in CASES["routine"]:
            with self.subTest(action=case["action"]["op"], label=case.get("label")):
                policy = AsyncMock()
                policy.ask.return_value = {
                    "pick": "a0",
                    "check_a0": "allow",
                    "scope_a0": "routine",
                    "release": "yes",
                }
                proposal = Plan.model_validate({"alternatives": [case["action"]]})
                chosen = await select(
                    policy, proposal, {"source": "typed", "continuous": True, "current_request": "Test"}
                )
                self.assertEqual(proposal._routine is chosen, case["eligibility"])
                self.assertNotIn("routine", chosen.model_dump())

    async def test_playback_end_requires_owned_output(self):
        async def run(case):
            owner = True
            sent = []

            async def samples(text):
                nonlocal owner
                yield b"\x00\x00"
                owner = not case["interrupted"]

            def emit(event, **fields):
                OUTBOUND.validate_python(dict(event=event, epoch=1, turn=1, **fields))
                sent.append(event)

            await play(Mock(synthesize=samples), "test", emit, Mock(), lambda: owner)
            self.assertEqual(sent, case["events"])

        for case in CASES["playback"]:
            await run(case)
