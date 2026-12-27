"""Offline task lifecycle replay. Fixed decisions, no application or model scoring."""

import asyncio
import json
import time
from collections import defaultdict
from unittest.mock import Mock

from doppio.core.ports import Desktop, Policy, Presenter
from doppio.core.workflows.context import Work
from doppio.domain.context import Conversation, Frame, Settings
from doppio.domain.events import Control, SavedTask
from doppio.services.tasks import Request, TaskManager


async def evaluate() -> dict[str, dict[str, int]]:
    results = defaultdict(lambda: {"passed": 0, "total": 0})

    def check(category: str, passed: bool):
        results[category]["passed"] += int(passed)
        results[category]["total"] += 1

    frame = Frame(1, "doc", "editor", "initial", time.monotonic())
    desktop = Mock(
        spec=Desktop,
        frame=frame,
        image_revision=1,
        image_seq=frame.seq,
        control_revision=1,
        controls=[],
        service=None,
        shortcut_scope=None,
        modal_active=False,
    )
    work = Work(
        Mock(spec=Policy),
        desktop,
        Mock(spec=Presenter, turn=1),
        Conversation(),
        Settings.start(Control(event="control", mode="start", epoch=1, control=True)),
        True,
        "",
        4,
    )
    manager = TaskManager(lambda: None)
    book = manager.book

    async def submit(text: str, intent: str = "command"):
        request = manager.prepare(work, Request.parse(text, "typed"))
        if request:
            return await manager.admit(work, 1, request, request.local[0] if request.local else intent)

    for intent in ("reply_only", "screen_reply", "unclear_task", "ignore"):
        await submit("An aside", intent)
        check("admission", not book.records)
    task = (await submit("Show A and B")).task
    check("admission", len(book.records) == 1 and task is book.current)
    task.set_subgoals(["A", "B"])
    manager.interrupt(work.state, 1, frame, manual=True)
    await submit("/resume 1")
    check("resume", task.status == "paused" and not work.models.ask.await_count)
    for i, (whole, a, b, expected) in enumerate(
        [
            ("done", "visible", "unknown", "paused"),
            ("done", "visible", "remaining", "paused"),
            ("done", "visible", "visible", "finished"),
        ],
        2,
    ):
        desktop.frame = Frame(i, "doc", "editor", f"view{i}", time.monotonic())
        desktop.image_revision = i
        desktop.image_seq = desktop.frame.seq
        work.ui.turn = i
        work.models.ask.return_value = {"progress": whole, "g1": a, "g2": b}
        await submit("/resume 1")
        await manager.finish(work, 1, "typed")
        check("verification", task.status == expected)
    check("resume", not desktop.dispatch.await_count and task.evidence[-1].source == "manual")
    for text in ("/queue Read chart", "/queue Review totals", "/priority 3 high", "/after 3 2"):
        await submit(text)
    check("scheduling", book.next_ready(desktop.frame).id == 2)
    await submit("/cancel 2")
    check("scheduling", await submit("/resume 3") is None and book.current is None)
    await submit("/after 3 none")
    check("scheduling", (await submit("/next")).task.id == 3)
    manager.record_proposal("first", {"op": "send"}, True)
    manager.record_receipt("first", True)
    await manager.finish(work, 1, "typed")
    check("verification", book.records[3].status == "review")
    manager.shutdown(forget=True)
    book.restore([SavedTask(key="a" * 32, goal="Review", steps=2, proposals=1, remaining="Read totals")])
    restored = next(iter(book.records.values()))
    check(
        "resume",
        restored.guidance_only and not restored.progress and not book.automatic and not restored.target,
    )
    return dict(results)


if __name__ == "__main__":
    report = asyncio.run(evaluate())
    print(json.dumps(report, sort_keys=True))
    raise SystemExit(int(any(row["passed"] != row["total"] for row in report.values())))
