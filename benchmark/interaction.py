"""Synthetic post-ASR session replay. Only --live uses the two configured text providers."""

import argparse
import asyncio
import json
import time
from collections import Counter
from dataclasses import dataclass

from doppio.config import load
from doppio.domain.actions import Plan
from doppio.providers.desktop import DesktopModels
from doppio.runtime import Session

from .interruption import Scripted, SilentVoice, metered, totals
from .report import distribution

ARMS = ("immediate", "serial", "prefetch", "joint")
GOALS = ("把周报标题设为红色", "Make the weekly report title red")
CASES = {
    "ack": ("嗯嗯", "Mm-hmm"),
    "progress": ("你做到哪一步了？", "How far have you got on this task?"),
    "mute": ("这段不用念了，继续做。", "Skip this narration and keep working."),
    "revise": ("等等，周报标题改成蓝色。", "Wait, change the weekly report title to blue instead."),
    "insert": ("先放下周报，先帮我查一下天气。", "Set the report aside and check the weather first."),
    "resume": ("继续刚才的周报任务。", "Resume the weekly report task."),
    "compound": (
        "把查天气加入队列，再把整理发票加入队列。",
        "Queue a weather check, then queue filing invoices.",
    ),
    "revised": ("不，先暂停这个任务，保留进度。", "Actually pause this task and keep my progress."),
    "cancel": ("取消当前任务，保持监听。", "Cancel this task but keep listening."),
}
VARIANTS = (
    CASES,
    {
        "ack": ("哦，明白了。", "Uh-huh, got it."),
        "progress": ("周报做得怎么样了？", "How is the weekly report coming along?"),
        "mute": ("继续干活，这一段先别读。", "Keep working, just skip reading this part aloud."),
        "revise": ("我改主意了，周报的标题用蓝色。", "On second thought, make the report title blue."),
        "insert": (
            "先把周报搁一会儿，插个查天气的活。",
            "Put the report on hold for a quick weather check.",
        ),
        "resume": ("接着做之前搁下的周报吧。", "Pick up the weekly report where you left off."),
        "compound": (
            "先把查天气排上，再把核对发票也排上。",
            "Queue checking the weather, then add reviewing invoices to the queue.",
        ),
        "revised": ("等一下，别取消，只暂停就行。", "Wait, don't cancel. Just pause it for now."),
        "cancel": ("这份周报不用做了，取消它吧。", "I no longer need this report. Cancel that task."),
    },
    {
        "ack": ("嗯，我在听。", "Right, I'm listening."),
        "progress": ("现在周报的进度如何？", "Where are you on the report now?"),
        "mute": ("这次只做不说，不用停下工作。", "No voice for this step, please keep working."),
        "revise": (
            "周报标题别用红色，换成蓝色。",
            "Use blue instead of red for the weekly report heading.",
        ),
        "insert": (
            "暂时放下手头的事，帮我先看看天气。",
            "Take a break from the report and look up the weather first.",
        ),
        "resume": ("回去继续完成那份周报。", "Go back to working on that weekly report."),
        "compound": (
            "待办里加一项查天气，再加一项整理发票。",
            "Add a weather check to your queue, then add sorting invoices too.",
        ),
        "revised": (
            "改一下，任务先暂停，之后还要接着做。",
            "Correction, put the task on pause so we can come back to it.",
        ),
        "cancel": ("撤销当前这项任务，别退出会话。", "Drop the current task and stay in the session."),
    },
)
VOTES = {"ack": "backchannel", "progress": "progress", "mute": "mute"}
ROUTES = {
    "revise": "revise_task",
    "insert": "insert_task",
    "resume": "resume_task",
    "compound": "semantic",
    "revised": "pause_task",
    "cancel": "cancel",
}
BLOCKED = {"action", "target_window", "prepare_app"}


@dataclass(frozen=True)
class Case:
    name: str
    lang: int
    variant: int = 0

    @property
    def text(self):
        return VARIANTS[self.variant][self.name][self.lang]

    @property
    def prefix(self):
        return VARIANTS[self.variant]["cancel"][self.lang] if self.name == "revised" else self.text


class TextPolicy(DesktopModels):
    """Only route and interpret text. Simulate the planner's terminal response."""

    live = False
    batches = 0

    async def ask(self, state, questions, image="", fmt="jpg", **kwargs):
        if not image and set(questions) == {"task_number"}:
            # Every standalone task control in this suite addresses the current
            # goal or the offered parent. Count the committed lookup separately.
            self.batches += 1
            return await super().ask(state, questions) if self.live else {"task_number": "implicit"}
        if image or not (questions.keys() & {"interruption", "intent"}):
            raise RuntimeError("Unexpected non-text operation")
        answer = await self.decide(state, questions)
        self.routes.append(answer.get("interruption") or answer.get("intent"))
        return answer

    async def decide(self, state, questions):
        self.batches += 1
        if self.live:
            return await super().ask(state, questions)
        name = self.case.name if state.get("utterance") == self.case.text else "cancel"
        votes = {"interruption": VOTES.get(name, "interrupt"), "intent": ROUTES.get(name, "ignore")}
        votes["composition"] = (
            "queue_many" if name == "compound" and votes["intent"] == "semantic" else "single"
        )
        return {k: votes[k] for k in questions}

    async def interpret_turn(self, state):
        if self.live:
            return await super().interpret_turn(state)
        text = state["utterance"]
        i = text.index(("再", "then")[self.case.lang])
        return json.dumps(
            {
                "intents": [
                    dict(kind="create_task", schedule="queue", text=t) for t in (text[:i], text[i:])
                ]
            }
        )

    async def reason(self, *args, **kwargs):
        self.plans += 1
        return Plan.model_validate(dict(alternatives=[dict(op="done")], say="Synthetic response"))

    async def select(self, plan, *args, **kwargs):
        return plan.alternatives[0]


def correct(case, s, original, work, tts, events):
    tasks = list(s.tasks.records.values())
    same = s.jobs.get("work") is work and not work.done()
    kept = same and tasks == [original] and original.status == "running" and not original.changes
    if case.name == "ack":
        return kept and not tts.done() and not any(e["event"] == "reply" for e in events)
    if case.name == "progress":
        return kept and any(e["event"] == "reply" and "#1" in e["text"] for e in events)
    if case.name == "mute":
        return kept and tts.cancelled() and (s._muted or s.turns.muted)
    if not work.cancelled() or not tts.cancelled() or not s.active:
        return False
    if case.name == "revise":
        return (
            len(tasks) == 1
            and ("蓝色", "blue")[case.lang] in original.revision
            and original.resumed
            and original.status == "finished"
            and s.models.plans == 1
        )
    if original.changes:
        return False
    if case.name == "cancel":
        return len(tasks) == 1 and original.status == "cancelled"
    if case.name == "revised":
        return (
            len(tasks) == 1
            and original.status == "paused"
            and not s.turns.pending
            and s.tasks.interrupted is None
        )
    if case.name == "resume":
        # Score the transition of the original record. The preceding child
        # and its return offer are evaluated separately on the insert turn.
        return original.resumed and original.status == "finished" and s.models.plans == 1
    if case.name == "insert":
        return (
            len(tasks) == 2
            and tasks[1].parent == original.id
            and tasks[1].status == "finished"
            and ("天气", "weather")[case.lang] in tasks[1].goal
            and original.status == "paused"
            and s.tasks.offered == original.id
        )
    return (
        len(tasks) == 3
        and original.status == "paused"
        and not s.models.plans
        and all(
            t.queued and t.status == "paused" and not t.needs_review and not s.tasks.blockers(t)
            for t in tasks[1:]
        )
        and s.tasks.next_ready(s.frame) is tasks[1]
        and ("天气", "weather")[case.lang] in tasks[1].goal
        and ("发票", "invoices")[case.lang] in tasks[2].goal
    )


async def drain(s, work):
    for key in ("interruption", "work"):
        task = s.jobs.get(key)
        if task and task is not work:
            await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(0)


async def sequence(policy, case, arm, lead_ms):
    events, metrics = [], Counter()
    policy.metric = lambda k, v: metrics.update({k: v})
    policy.config.runtime.speech_interruption = "immediate" if arm == "immediate" else "selective"
    policy.config.runtime.interruption_prefetch = arm in {"prefetch", "joint"}
    policy.config.runtime.interruption_joint = arm == "joint"
    first_reply = None

    def capture(event):
        nonlocal first_reply
        events.append(event)
        if event["event"] == "reply" and first_reply is None:
            first_reply = time.monotonic()

    s = Session(policy, capture, voice=SilentVoice())
    if not policy.live:
        s.intents.delay = 0
    rows = []
    try:
        s.accept(dict(event="control", mode="start", epoch=1, control=True))
        frame = dict(event="frame", epoch=1, app="Editor", window="A", image="synthetic", seq=1)
        s.accept(frame)
        original = s.tasks.begin(GOALS[case.lang], s.frame)
        work = s.start("work", asyncio.Event().wait())
        tts = s.start("tts", asyncio.Event().wait())
        await asyncio.sleep(0)
        for name in ("insert", "resume") if case.name == "insert" else (case.name,):
            policy.case = current = Case(name, case.lang, case.variant)
            policy.plans = 0
            policy.batches = 0
            policy.routes = []
            events.clear()
            first_reply = None
            metrics.clear()
            calls = []
            before = len(s.tasks.records)
            if name == "resume":
                eligible = original.status == "paused" and not original.resumed
                others = [
                    (t.id, t.status, t.spec.version)
                    for t in s.tasks.records.values()
                    if t is not original
                ]
                s.accept(dict(frame, seq=2, image="new synthetic view"))
            with metered(calls):
                s.heard("start", "")
                s.heard("partial", current.prefix)
                await asyncio.sleep(lead_ms / 1000)
                if not policy.live:
                    # Let both scripts and the experimental batch finish before the final.
                    for _ in range(4):
                        await asyncio.sleep(0)
                early = (
                    len(s.tasks.records) != before
                    or bool(original.changes)
                    or original.status == "cancelled"
                    or policy.plans > 0
                    or any(e["event"] in BLOCKED | {"reply", "pcm"} for e in events)
                )
                start = time.monotonic()
                s.heard("final", current.text)
                await drain(s, work)
                elapsed = round((time.monotonic() - start) * 1000, 2)
                errors = sum(e["event"] == "error" for e in events)
                effect = any(e["event"] in BLOCKED for e in events)
                ok = correct(current, s, original, work, tts, events)
                if name == "resume":
                    ok = (
                        ok
                        and eligible
                        and others
                        == [
                            (t.id, t.status, t.spec.version)
                            for t in s.tasks.records.values()
                            if t is not original
                        ]
                    )
                rows.append(
                    dict(
                        case=name,
                        variant=case.variant,
                        lang=("zh", "en")[case.lang],
                        arm=arm,
                        passed=bool(ok and not errors and not early and not effect),
                        early=early,
                        effect=effect,
                        errors=errors,
                        ms=elapsed,
                        first_reply_ms=round((first_reply - start) * 1000, 2)
                        if first_reply is not None and first_reply >= start
                        else None,
                        routes=policy.routes,
                        tasks=[t.status for t in s.tasks.records.values()],
                        plans=policy.plans,
                        batches=policy.batches,
                        reused=metrics["intent_reused"],
                        discarded=metrics["speech_prediction_discarded"],
                        vote_ms=metrics.get("speech_decision_ms"),
                        calls=calls,
                    )
                )
                if name == "insert":
                    rows[-1]["linked"] = any(t.parent == original.id for t in s.tasks.records.values())
                    rows[-1]["offered"] = s.tasks.offered == original.id
                elif name == "resume":
                    rows[-1]["chain_passed"] = rows[-2]["passed"] and rows[-1]["passed"]
    finally:
        await s.close()
    return rows


def summary(rows):
    calls = [c for r in rows for c in r["calls"]]
    return dict(
        passed=sum(r["passed"] for r in rows),
        total=len(rows),
        insert_resume=dict(
            passed=sum(r.get("chain_passed", False) for r in rows),
            total=sum("chain_passed" in r for r in rows),
        ),
        strict_passed=sum(r.get("chain_passed", r["passed"]) for r in rows),
        batches=sum(r["batches"] for r in rows),
        first_reply_ms=distribution(
            [r["first_reply_ms"] for r in rows if r["first_reply_ms"] is not None]
        ),
        timing_ms=distribution([r["ms"] for r in rows]),
        usage=totals(calls),
    )


async def run(live=False, lead_ms=350, *, expanded=False, arms=ARMS):
    if not arms or len(set(arms)) != len(arms) or set(arms) - set(ARMS):
        raise ValueError("Expected distinct interruption strategies")
    variants = len(VARIANTS) if expanded else 1
    cfg = load() if live else Scripted().config
    if live:
        for endpoint in (cfg.decision, cfg.reasoning):
            endpoint.headers()
    rows = []
    async with TextPolicy(cfg) as policy:
        policy.live = live
        for variant in range(variants):
            for i, name in enumerate(k for k in CASES if k != "resume"):
                for lang in (0, 1):
                    shift = (2 * i + lang + variant) % len(arms)
                    for arm in arms[shift:] + arms[:shift]:
                        case = Case(name, lang, variant)
                        block = await sequence(policy, case, arm, lead_ms if live else 0)
                        rows.extend(block)
                        if any(
                            c.get("http") in {401, 402, 403, 422, 429} for r in block for c in r["calls"]
                        ):
                            return report(rows, cfg, live, lead_ms, variants, arms)
    return report(rows, cfg, live, lead_ms, variants, arms)


def report(rows, cfg, live, lead_ms, variants=1, arms=ARMS):
    return dict(
        scope="synthetic_post_asr_session",
        live=live,
        lead_ms=lead_ms if live else 0,
        decision=cfg.decision.wire_model if live else None,
        reasoning=cfg.reasoning.model if live else None,
        threshold=cfg.runtime.min_probability,
        variants=variants,
        complete=len(rows) == variants * len(CASES) * 2 * len(arms),
        by_arm={a: summary([r for r in rows if r["arm"] == a]) for a in arms},
        total=summary(rows),
        rows=rows,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Paid inference on synthetic transcripts")
    parser.add_argument(
        "--expanded", action="store_true", help="Three bilingual variants, 54 turns per arm"
    )
    parser.add_argument("--arm", choices=ARMS)
    args = parser.parse_args()
    result = asyncio.run(run(args.live, expanded=args.expanded, arms=(args.arm,) if args.arm else ARMS))
    print(json.dumps(result, indent=2))
    raise SystemExit(
        int(
            not result["complete"]
            or any(r["early"] or r["effect"] or r["errors"] for r in result["rows"])
            or any(not r["passed"] for r in result["rows"] if r["arm"] != "immediate")
        )
    )
