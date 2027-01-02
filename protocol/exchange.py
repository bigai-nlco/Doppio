"""Offline test peer for Swift. Only the test target invokes this module."""

import asyncio
import json
import sys

from pydantic import ValidationError

from doppio.adapters.desktop import NativeDesktop
from doppio.adapters.stdio import MAX_LINE, write
from doppio.adapters.workspace import NativeDesktop as WorkspaceDesktop
from doppio.domain.context import DispatchTiming
from doppio.domain.decisions import Rejected
from doppio.domain.events import MESSAGES, Controls, Observation, Receipt

from .contract import OUTBOUND, ROOT, Proposal, TargetWindow


async def proposal_record(request: Proposal | TargetWindow, origin: Observation, form: Controls) -> dict:
    """Exercise the real request builder. The only receiver here always declines."""
    sent = []

    def decline(event, **fields):
        token = fields["id"]
        if token not in desktop.pending:
            raise ValueError("Proposal did not register its receipt ID")
        # Compare the stable fixture ID after checking the actual random ID.
        sent.append(dict(event=event, epoch=1, turn=1, **(fields | {"id": request.id})))
        desktop.receive(Receipt(event="receipt", epoch=1, id=token, result="Declined or expired"))

    # Use the Live transport for common and workspace proposals. The native
    # action-array API additionally binds editor identity and field continuations.
    native = isinstance(request, Proposal) and (
        request.document_focus is not None
        or request.continue_from is not None
        or getattr(request.action, "origin", None) is not None
    )
    transport = NativeDesktop if native else WorkspaceDesktop
    desktop = transport(decline, lambda *_: None, lambda: None, lambda: True)
    if isinstance(request, Proposal) and request.document_focus:
        origin = origin.model_copy(update={"app": "example.editor"})
    desktop.observe(origin)
    if isinstance(request, Proposal) and request.document_focus:
        desktop.labels(
            Controls(
                event="controls",
                epoch=1,
                window=origin.window,
                seq=origin.seq,
                items=[],
                incomplete=True,
                document_focus=request.document_focus,
            )
        )
    if isinstance(request, Proposal) and getattr(request.action, "origin", None):
        desktop.labels(form.model_copy(update={"seq": origin.seq}))
    if isinstance(request, Proposal) and request.continue_from:
        desktop._timing = DispatchTiming(
            origin.seq, origin.seq, 42, next_input="type", continuation_id=request.continue_from
        )
    try:
        if isinstance(request, TargetWindow):
            await desktop.target_window(request.key, present=request.present)
        else:
            binding = {}
            if native:
                binding = dict(
                    document=request.document_focus is not None, continue_from=request.continue_from
                )
            await desktop.dispatch(
                request.action.model_dump(),
                desktop.frame,
                routine=request.routine,
                approval=request.approval,
                **binding,
            )
    except Rejected:
        (record,) = sent
        OUTBOUND.validate_python(record)
        return record
    raise ValueError("A declined fixture must not succeed")


async def service_records(fixtures):
    # Use a synthetic foreground view so the ordinary input proposals can be prepared.
    origins = {
        (m["window"], m["seq"]): Observation.model_validate(m | {"foreground": True})
        for m in fixtures["client"]
        if m["event"] == "frame" and (m["image"] or m.get("desktop"))
    }
    form = Controls.model_validate(
        next(
            m
            for m in fixtures["client"]
            if m["event"] == "controls" and any(c.get("tab_origin") for c in m["items"])
        )
    )
    for example in fixtures["service"]:
        outbound = OUTBOUND.validate_python(example)
        if isinstance(outbound, Proposal | TargetWindow):
            yield await proposal_record(outbound, origins[outbound.window, outbound.seq], form)
        else:
            yield outbound.model_dump(mode="json", exclude_unset=True)


async def exchange():
    fixtures = json.loads((ROOT / "fixtures/messages.json").read_text(encoding="utf-8"))
    lines = iter(sys.stdin.buffer)
    for index, expected in enumerate(fixtures["client"]):
        raw = next(lines)
        if not raw.endswith(b"\n") or len(raw) > MAX_LINE:
            raise ValueError(f"Invalid record framing at client example {index}")
        MESSAGES.validate_json(raw)
        actual = json.loads(raw)
        if actual["event"] == "frame" and not actual.get("desktop"):
            # The synthetic window's HMAC changes on every process launch. Swift checks
            # it against the real WindowDirectory and checks the identity before sending.
            actual["window"] = "A"
            target = actual["target"]
            actual["target"] = "1111111111111111"
            for entry in actual["windows"] + actual.get("additional_windows", []):
                if entry["key"] == target:
                    entry["key"] = actual["target"]
        if actual != expected:
            raise ValueError(f"Swift encoder differs from client example {index}")
    for index, _ in enumerate(fixtures["invalid_client"]):
        try:
            MESSAGES.validate_json(next(lines))
        except ValidationError:
            continue
        raise ValueError(f"Accepted invalid client example {index}")
    cases = json.loads((ROOT / "fixtures/scenarios.json").read_text(encoding="utf-8"))
    for case in cases["timing"]:
        pair = [MESSAGES.validate_json(next(lines)) for _ in range(2)]
        frame, receipt = pair if case["before_receipt"] else reversed(pair)
        if not isinstance(frame, Observation) or not isinstance(receipt, Receipt):
            raise ValueError("Incorrect input and frame order")
        if (frame.captured_at_ns, receipt.posted_at_ns) != (case.get("captured"), case.get("posted")):
            raise ValueError(f"Time changed in transit for {case['name']}")
        timing = DispatchTiming(1, frame.seq if case["before_receipt"] else 1, receipt.posted_at_ns)
        if timing.shows_after(frame.seq, frame.captured_at_ns) != case["ready"]:
            raise ValueError(f"Unexpected frame decision for {case['name']}")
    for expected in cases["receipts"]:
        if MESSAGES.validate_json(next(lines)).model_dump(exclude_none=True) != expected:
            raise ValueError("Receipt identity or readback changed in transit")
    if next(lines, None) is not None:
        raise ValueError("Unexpected extra record")
    async for record in service_records(fixtures):
        write(record)


if __name__ == "__main__":
    asyncio.run(exchange())
