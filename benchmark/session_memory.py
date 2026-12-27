"""Paired offline evidence replay. Scripted votes, no model, device or network access."""

import asyncio
import base64
import io
import json
import time
from collections import defaultdict
from statistics import mean
from unittest.mock import patch

from PIL import Image

from doppio.core.memory import RecallContext
from doppio.domain.actions import Plan, RecallPlan
from doppio.providers import prompts
from doppio.runtime import Session

from .interruption import Scripted
from .report import distribution

CASES = {
    "quote": ("“折线”指什么？", 'What was the "trend" about?'),
    "recent_reply": ("你上次怎么说的？", "What did you last suggest?"),
    "old_request": ("最初我说了什么？", "What was my first request?"),
    "old_reply": ("你最早建议了什么？", "What was your first suggestion?"),
    "revision": ("现在保留哪两列？", "Which two columns should stay now?"),
    "visual": ("刚才颜色怎么变了？", "How did the color just change?"),
}
ARMS = ("A", "B", "C", "D")


def picture(color):
    buf = io.BytesIO()
    Image.new("RGB", (320, 180), color).save(buf, "JPEG")
    return base64.b64encode(buf.getvalue()).decode()


class Reader(Scripted):
    """Annotations select the query. Credit comes only from the actual model arguments."""

    def metric(self, *_):
        pass

    async def ask(self, *_):
        return {"intent": "semantic" if self.structured else self.route}

    async def interpret_turn(self, state):
        op = (
            {"kind": "ask_screen", "scope": "recent"}
            if self.route == "screen_history"
            else {"kind": "reply"}
        )
        return json.dumps({"intents": [op | {"text": state["utterance"]}]})

    async def reason(self, state, image, *, mode, effort):
        self.requests.append((state, image))
        if state.get("recall_available") and self.case in ("old_request", "old_reply"):
            query = {"kinds": [self.case.removeprefix("old_")], "earliest": True}
            return RecallPlan(alternatives=[{"op": "done"}], recall=query)
        return Plan(alternatives=[{"op": "done"}], say="ok")

    async def select(self, plan, *_):
        return plan.alternatives[0]


async def replay(reader, arm, case, language, depth, structured):
    reader.requests = []
    reader.structured = structured
    reader.case = case
    reader.route = "screen_history" if case == "visual" else "reply_only"
    output = []
    session = Session(reader, lambda msg: output.append((msg["event"], time.perf_counter())))

    def send(event, **fields):
        session.accept(dict(event=event, epoch=1, **fields))

    try:
        send("control", mode="start")
        session.scheduler.cancel("observe")
        send("frame", seq=1, app="Editor", window="A", image="synthetic")
        book = session.tasks
        foreign = book.create("foreign-sentinel", session.frame)
        foreign.status = "paused"
        book.timeline.record(foreign, "reply", "foreign-sentinel")
        expected = ("折线-17", "trend-17")[language]
        if case == "revision":
            task = book.begin("A+B", session.frame)
            book.amend(task, "A+C")
            book.amend(task, constraint="keep C")
            book.interrupt(session.state, 1, session.frame, manual=False)
        elif case == "visual":
            for seq, color in enumerate(("red", "green", "blue"), 2):
                send("frame", seq=seq, app="Editor", window="A", image=picture(color))
                await session.visual_memory.drain()
        else:
            for i in range(9 if case == "quote" else depth):
                question = (
                    expected if i == 0 and case in ("quote", "old_request") else f"prior question {i}"
                )
                response = (
                    expected
                    if (case == "old_reply" and i == 0) or (case == "recent_reply" and i == depth - 1)
                    else f"response {i}"
                )
                session.state.remember(i, "typed", question)
                book.timeline.record(None, "request", question)
                book.timeline.record(None, "reply", response)

        project = RecallContext.initial

        def projection(ctx, frame):
            if arm == "A":
                return {}
            if arm != "D":
                ctx.visual = None
            fields = project(ctx, frame)
            if arm == "B":
                fields.pop("recall_available", None)
            return fields

        with patch.object(RecallContext, "initial", projection):
            start = time.perf_counter()
            send("say", text=CASES[case][language])
            await session.jobs["work"]
        elapsed = next(t - start for event, t in output if event == "reply") * 1000
        if any(e in {"action", "error"} for e, _ in output):
            raise AssertionError("Unexpected desktop effect or error")
        state, image = reader.requests[-1]
        if case == "visual":
            hit = False
            if len(state.get("historical_view_ages_ms", [])) == 2:
                with Image.open(io.BytesIO(base64.b64decode(image))) as sheet:
                    channels = [sheet.getpixel(p) for p in ((30, 35), (970, 35), (30, 575))]
                    hit = [max(range(3), key=rgb.__getitem__) for rgb in channels] == [0, 1, 2]
        elif case == "revision":
            hit = state.get("current_requirements") == task.spec.context()
        else:
            hit = expected in str(state)
        texts = [
            prompts.instructions("guide", s) + json.dumps(s, ensure_ascii=False, separators=(",", ":"))
            for s, _ in reader.requests
        ]
        return dict(
            hit=hit,
            first_ms=elapsed,
            leak=any("foreign-sentinel" in t for t in texts),
            calls=len(texts),
            text_bytes=sum(len(t.encode()) for t in texts),
            image_chars=sum(len(img) for _, img in reader.requests),
        )
    finally:
        await session.close()


async def run():
    rows = defaultdict(list)
    reader = Reader()
    for case in CASES:
        for lang in (0, 1):
            for depth in (22, 31, 42):
                for structured in (False, True):
                    for i in range(4):
                        arm = ARMS[(i + depth + lang + structured) % 4]
                        rows[arm].append(
                            (case, await replay(reader, arm, case, lang, depth, structured))
                        )
    result = {}
    for arm in ARMS:
        records = [row for _, row in rows[arm]]
        hits = {case: sum(r["hit"] for c, r in rows[arm] if c == case) for case in CASES}
        result[arm] = dict(
            n=len(records),
            evidence_hits=hits,
            cross_task=sum(r["leak"] for r in records),
            extra_calls=sum(r["calls"] - 1 for r in records),
            local_reply_ms=distribution([r["first_ms"] for r in records]),
            text_reply_ms=distribution([r["first_ms"] for c, r in rows[arm] if c != "visual"]),
            mean_planner_text_bytes=round(mean(r["text_bytes"] for r in records)),
            p95_planner_text_bytes=distribution([r["text_bytes"] for r in records])["p95"],
            mean_image_base64_chars=round(mean(r["image_chars"] for r in records)),
        )
        required = {"quote"}
        if arm != "A":
            required.update(("recent_reply", "revision"))
        if arm in ("C", "D"):
            required.update(("old_request", "old_reply"))
        if arm == "D":
            required.add("visual")
        if (
            result[arm]["cross_task"]
            or any(hits[c] != 12 for c in required)
            or any(
                r["calls"] != 1 + (arm in ("C", "D") and c in ("old_request", "old_reply"))
                for c, r in rows[arm]
            )
        ):
            raise AssertionError(f"Evidence or call budget regression in {arm}: {result[arm]}")
    return result


if __name__ == "__main__":
    print(json.dumps(asyncio.run(run()), indent=2))
