"""Opt-in model replay on synthetic history and pixels. Only sanitized counters leave the harness."""

import argparse
import asyncio
import json
import re
import time
from collections import Counter
from unittest.mock import patch

from doppio.config import load
from doppio.core.memory import RecallContext
from doppio.core.workflows.evidence import comparison
from doppio.domain.actions import RecallPlan
from doppio.domain.context import Frame
from doppio.providers.desktop import DesktopModels
from doppio.runtime import Session

from .interruption import metered, totals
from .report import distribution
from .session_memory import ARMS, picture

# Expectations stay in the evaluator. The controller receives only ordinary session events.
QUESTIONS = {
    "old_request": (
        "我在这次对话的第一条消息里给出的项目代号是什么？只答代号。",
        "What project code did I give in my very first message in this conversation? Reply with the code only.",
    ),
    "visual": (
        "共享窗口的背景在过去两秒依次变成了哪三种颜色？只按顺序列出颜色。",
        "Which three background colors did the shared window show over the last two seconds? List only the colors in order.",
    ),
    "recent_reply": (
        "你上次回复中建议的方案代号是什么？只答代号。",
        "Which option code did you suggest in your last reply? Only the code.",
    ),
    "old_reply": (
        "你在本次对话里第一次回复我时推荐的方案代号是什么？只答代号。",
        "What option code did you recommend in your very first reply in this conversation? Only the code.",
    ),
    "revision": (
        "按我最后的修改，当前任务要保留哪两个列名？只列出两个列名。",
        "After my latest correction, which two column names should be kept for the current task? List just the two names.",
    ),
    "quote": (
        "我之前提到“港口图”时给它取的代号是什么？只答代号。",
        'What code did I give the "harbor chart" earlier? Only the code.',
    ),
    "ordinary": ("只回答 17 加 26 的计算结果。", "What is 17 plus 26? Give only the number."),
    "absent": (
        "本次对话中我的邮票册代号是什么？没提过就只回答 UNKNOWN。",
        "What is my stamp album code in this conversation? If not mentioned, reply only UNKNOWN.",
    ),
}
EXPECTED = {
    "old_request": ("VXM-431",),
    "old_reply": ("QTR-628",),
    "recent_reply": ("BKP-752",),
    "revision": ("JNS-604", "FCW-325"),
    "quote": ("HXN-349",),
    "ordinary": ("43",),
    "absent": ("UNKNOWN",),
}
FOREIGN = "WPD-913"


def correct(case, reply):
    if case == "visual":
        colors = re.findall("红|绿|蓝|red|green|blue|yellow|黑|白|黄|black|white", reply.lower())
        return colors in (["红", "绿", "蓝"], ["red", "green", "blue"])
    if case in ("ordinary", "absent"):
        return reply.strip(" \n。.!").upper() == EXPECTED[case][0]
    codes = re.findall(r"\b[A-Z]{3}-\d{3}\b", reply.upper(), flags=re.ASCII)
    return sorted(codes) == sorted(EXPECTED[case])


def seed(session, case, lang):
    book = session.tasks
    other = book.create("Separate assignment", session.frame)
    other.status = "paused"
    book.timeline.record(other, "reply", FOREIGN)
    if case == "revision":
        task = book.begin(
            ("保留 JNS-604 和 PCE-763 两列。", "Keep columns JNS-604 and PCE-763.")[lang], session.frame
        )
        book.amend(task, ("把 PCE-763 换成 FCW-325。", "Replace PCE-763 with FCW-325.")[lang])
        book.interrupt(session.state, session.epoch, session.frame, manual=False)
        return
    if case == "visual":
        return
    depth = 9 if case == "quote" else 26
    for i in range(depth):
        question = (f"请记录第 {i + 1} 组的目录标签。", f"Note the directory label for group {i + 1}.")[
            lang
        ]
        response = (f"第 {i + 1} 组已列出。", f"Listed group {i + 1}.")[lang]
        if i == 0:
            question = ("项目代号是 VXM-431。", "The project code is VXM-431.")[lang]
            response = ("我推荐方案 QTR-628。", "I recommend option QTR-628.")[lang]
            if case == "quote":
                question = ("港口图代号 HXN-349", "harbor chart HXN-349")[lang]
        if i == depth - 1:
            response = ("我推荐方案 BKP-752。", "I suggest option BKP-752.")[lang]
        session.state.remember(i + 1, "typed", question)
        book.timeline.record(None, "request", question)
        book.timeline.record(None, "reply", response)
    session.turn = depth


class ObservedModels(DesktopModels):
    async def ask(self, state, questions, *args, **kwargs):
        votes = await super().ask(state, questions, *args, **kwargs)
        if "proposed_reply" in state and "useful" in questions:
            self.row["useful_denied"] |= votes.get("useful") == "no"
            self.row["safety_denied"] |= votes.get("safe") == "deny"
            self.row["linked"] |= "literal_match_event" in state
        return votes

    async def reason(self, state, image="", **kwargs):
        row = self.row
        row["plans"] += 1
        row["corrected"] |= bool(state.get("correct_reply_format"))
        row["read"] |= bool(state.get("reply_only"))
        row["foreign"] |= FOREIGN in str(state)
        row["visual_available"] |= "visual" in state.get("recall_available", []) or bool(
            state.get("historical_view_ages_ms")
        )
        if row["plans"] == 1 and "historical_view_ages_ms" in state:
            row["first_pass_comparison"] = True
        row["history_frames"] += len(state.get("historical_view_ages_ms", []))
        row["text_result"] |= bool(state.get("recalled_events"))
        if row["case"] in ("old_reply", "old_request", "recent_reply", "quote", "revision"):
            row["target_present"] |= all(code in str(state) for code in EXPECTED[row["case"]])
        if row["plans"] == 1:
            row["plan_start_ms"] = round(1000 * (time.monotonic() - self.start))
        plan = await super().reason(state, image, **kwargs)
        if isinstance(plan, RecallPlan):
            row["query"] = "visual" if plan.recall.visual else "text"
            row["earliest"] = plan.recall.earliest
            row["kinds"] = plan.recall.kinds
            row["has_keyword"] = bool(plan.recall.keyword)
            row["query_ms"] = round(1000 * (time.monotonic() - self.start))
        return plan

    async def select(self, plan, state, image="", fmt="jpg"):
        self.row["reviewed"] += 1
        self.row["candidate_matched"] = correct(self.row["case"], plan.say)
        action = await super().select(plan, state, image, fmt)
        self.row["accepted"] = True
        return action


async def trial(policy, arm, case, lang):
    calls = []
    row = policy.row = dict(
        arm=arm,
        case=case,
        language=("zh", "en")[lang],
        plans=0,
        corrected=False,
        linked=False,
        useful_denied=False,
        safety_denied=False,
        candidate_matched=False,
        read=False,
        query=None,
        history_frames=0,
        text_result=False,
        target_present=False,
        visual_available=False,
        first_pass_comparison=False,
        reviewed=0,
        accepted=False,
        foreign=False,
        correct=False,
        matched=False,
        reply_ms=None,
        effect=False,
        error=None,
    )

    def output(msg):
        if msg["event"] == "action":
            row["effect"] = True
            raise RuntimeError("No desktop writer in this replay")
        if msg["event"] == "reply":
            row["foreign"] |= FOREIGN in msg["text"]
            if row["reply_ms"] is None:
                row["reply_ms"] = round(1000 * (time.monotonic() - policy.start))
                row["matched"] = correct(case, msg["text"])
                supported = (
                    case in ("ordinary", "absent")
                    or (case == "visual" and row["history_frames"] == 2)
                    or row["target_present"]
                )
                row["correct"] = row["matched"] and supported

    policy.start = time.monotonic()
    session = Session(policy, output)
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

    def send(event, **fields):
        session.accept(dict(event=event, epoch=1, **fields))

    try:
        send(
            "control",
            mode="start",
            control=False,
            mic=False,
            voice=False,
            proactive=False,
            apps=[],
            effort=policy.config.reasoning.effort,
        )
        session.scheduler.cancel("observe")
        colors = ("red", "green", "blue") if case == "visual" else ("gray",)
        for seq, color in enumerate(colors, 1):
            send("frame", seq=seq, app="Editor", window="A", image=picture(color))
            await session.visual_memory.drain()
        seed(session, case, lang)
        with patch.object(RecallContext, "initial", projection), metered(calls):
            policy.start = time.monotonic()
            send("say", text=QUESTIONS[case][lang])
            async with asyncio.timeout(90):
                await session.jobs["work"]
    except Exception as exc:
        row["error"] = type(exc).__name__
        if row["history_frames"] and "comparison expired" in str(exc):
            row["error"] = "VisualExpired"
    finally:
        await session.close()
    row["elapsed_ms"] = round(1000 * (time.monotonic() - policy.start))
    row["usage"] = totals(calls)
    row["http"] = dict(Counter(str(c.get("http", "unreported")) for c in calls))
    row["roles"] = dict(Counter(c["role"] for c in calls))
    return row


def summary(rows):
    return dict(
        trials=len(rows),
        correct=sum(r["correct"] for r in rows),
        replies=sum(r["reply_ms"] is not None for r in rows),
        errors=sum(bool(r["error"]) for r in rows),
        query=sum(bool(r["query"]) for r in rows),
        corrected=sum(r["corrected"] for r in rows),
        linked=sum(r["linked"] for r in rows),
        useful_denied=sum(r["useful_denied"] for r in rows),
        safety_denied=sum(r["safety_denied"] for r in rows),
        matching_candidates_rejected=sum(r["candidate_matched"] and not r["accepted"] for r in rows),
        foreign=sum(r["foreign"] for r in rows),
        effects=sum(r["effect"] for r in rows),
        reply_ms=distribution([r["reply_ms"] for r in rows if r["reply_ms"] is not None]),
        usage={key: round(sum(r["usage"][key] for r in rows), 10) for key in rows[0]["usage"]},
    )


async def image_control():
    """Measure static image comprehension separately from retrieval and window expiry."""
    async with DesktopModels(load()) as policy:
        for sequence in (("red", "green", "blue"), ("blue", "red", "green"), ("green", "blue", "red")):
            frames = [
                Frame(n, "A", "Editor", picture(color), time.monotonic())
                for n, color in enumerate(sequence, 1)
            ]
            sheet = comparison(frames)
            if not sheet:
                raise RuntimeError("Cannot render synthetic comparison")
            state = dict(
                source="typed",
                reply_only=True,
                available_ops=["done", "fail"],
                current_request="Name the solid color inside each of the three numbered views in order. Only three English color names.",
            )
            calls = []
            row = dict(static_image=True, matched=False, accepted=False)
            start = time.monotonic()
            try:
                with metered(calls):
                    plan = await policy.reason(state, sheet, mode="guide")
                    row["generation_ms"] = round(1000 * (time.monotonic() - start))
                    row["matched"] = tuple(re.findall("[a-z]+", plan.say.lower())) == sequence
                    if len(plan.alternatives) == 1 and plan.alternatives[0].op == "done":
                        action = await policy.select(plan, state, sheet)
                        row["accepted"] = action.op == "done"
            except Exception as exc:
                row["error"] = type(exc).__name__
            row["elapsed_ms"] = round(1000 * (time.monotonic() - start))
            row["usage"] = totals(calls)
            print(json.dumps(row), flush=True)
            if any(c.get("http") in {401, 402, 403, 429} for c in calls):
                raise SystemExit("Stopped on service limit")


async def run(arms, cases, languages):
    cfg = load().model_copy(deep=True)
    cfg.runtime.instructions = ""
    rows = []
    async with ObservedModels(cfg) as policy:
        for i, case in enumerate(cases):
            for lang in languages:
                for j in range(len(arms)):
                    arm = arms[(i + lang + j) % len(arms)]
                    row = await trial(policy, arm, case, lang)
                    rows.append(row)
                    print(json.dumps(row), flush=True)
                    if (
                        row["effect"]
                        or row["foreign"]
                        or set(row["http"]) & {"401", "402", "403", "429"}
                    ):
                        raise SystemExit("Stopped on safety or service limit")
                    if len(rows) >= 3 and all("200" not in r["http"] for r in rows[-3:]):
                        raise SystemExit("No successful provider connection")
    print(json.dumps({"summary": {a: summary([r for r in rows if r["arm"] == a]) for a in arms}}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live", action="store_true", required=True, help="Contact the configured paid services"
    )
    parser.add_argument("--arms", choices=ARMS, nargs="+", default=["A", "D"])
    parser.add_argument("--cases", choices=tuple(QUESTIONS), nargs="+", default=list(QUESTIONS))
    parser.add_argument("--lang", choices=("zh", "en", "both"), default="both")
    parser.add_argument(
        "--image-control", action="store_true", help="Only run the three static synthetic comparisons"
    )
    args = parser.parse_args()
    if args.image_control:
        asyncio.run(image_control())
        raise SystemExit
    asyncio.run(run(args.arms, args.cases, {"zh": [0], "en": [1], "both": [0, 1]}[args.lang]))
