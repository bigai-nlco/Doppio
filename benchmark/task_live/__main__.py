"""Run live task checks with the actual session controller and a disposable local report."""

import argparse
import asyncio
import json
import os
import re
import time
from collections import Counter

from doppio.config import Reasoner, load
from doppio.providers.desktop import DesktopModels
from doppio.runtime import Session

from .browser import browser
from .scoring import score

DIAGNOSTICS = {
    "combined": ("把销售报表的 Region 调为 East，Quarter 改成 Q2。", ["West", "Q4", "Table"]),
    "same_reply": (
        "请确保 Region 选中 All，Quarter 选中 Q1，如果已经满足就不要点，只回复“已满足”。",
        ["All", "Q1", "Table"],
    ),
    "order_control": ("First select Q2, then change Region to West.", ["West", "Q2", "Table"]),
    "revision_control": ("把销售报表的 Region 调为 East，Quarter 改成 Q2。", ["West", "Q4", "Table"]),
}
CASES = {
    "revision": ("把销售报表的 Region 调为 East，Quarter 改成 Q2。", ["West", "Q4", "Table"]),
    "paused_chat": ("把报表的 View 改成 Chart。", ["All", "Q1", "Chart"]),
    "missing": (
        "Select North as the region. If it is unavailable, ask me which alternative to use. Do not choose for me.",
        ["All", "Q1", "Table"],
    ),
    "thanks": ("多谢，辛苦了。", None),
    "chat": ("你能帮我做哪些事情？简单说两点就好。", None),
    "screen": ("报表上当前的销售额是多少？只回答金额，不要操作。", None),
    "screen2": ("What quarter is selected right now? Just tell me, do not click.", None),
    "east": ("把销售报表的 Region 设为 East。", ["East", "Q1", "Table"]),
    "q3": ("Change the selected quarter to Q3.", ["All", "Q3", "Table"]),
    "same": ("请确保 Region 选中 All，Quarter 选中 Q1，如果已经满足就不要点。", ["All", "Q1", "Table"]),
    "pair": ("把 Region 设为 East，并把 Quarter 设为 Q3。", ["East", "Q3", "Table"]),
    "ordered": (
        "First select Q2, then change Region to West. Leave the view unchanged.",
        ["West", "Q2", "Table"],
    ),
    "triple": ("设置这份报表：Region 选 West，Quarter 选 Q4，View 选 Chart。", ["West", "Q4", "Chart"]),
    "tabs": (
        "Set Region to East in Filters, then switch to Layout and select Chart. Leave Layout open.",
        ["East", "Q1", "Chart"],
    ),
    "held": ("将 Region 改为 East，再把 Quarter 改为 Q3。", ["East", "Q3", "Table"]),
    "partial": ("Set Region to East and Quarter to Q3.", ["East", "Q3", "Table"]),
    "lost": ("请点击一次 West 按钮。", ["West", "Q1", "Table"]),
    "aside": ("请帮我修改报表的季度。先问我改到哪个季度，等我回答后再操作。", ["All", "Q2", "Table"]),
    "amend": (
        "将 Region 改成 East，季度保持 Q1。先问我是否准备好，等我答复后再操作。",
        ["West", "Q1", "Table"],
    ),
    "clarify": (
        "请把报表切换到另一个地区，先问我具体切换到哪个地区，收到回答再改。",
        ["West", "Q1", "Table"],
    ),
}


class TracedSession(Session):
    def _finished(self, name, error):
        if error and name == "work":
            import traceback

            self.issue = [
                type(error).__name__,
                [
                    (os.path.basename(x.filename), x.lineno)
                    for x in traceback.extract_tb(error.__traceback__)[-3:]
                ],
            ]
        super()._finished(name, error)


class ObservedPolicy(DesktopModels):
    """Record decision categories only, forwarding every model result unchanged."""

    async def reason(self, *args, **kwargs):
        plan = await super().reason(*args, **kwargs)
        self.votes.append(
            dict(
                op=plan.alternatives[0].op,
                has_reply=bool(plan.say.strip()),
                west=any("West" in t for t in (plan.subgoals or [])),
                q4=any("Q4" in t for t in (plan.subgoals or [])),
                more=plan.more,
                subgoals=len(plan.subgoals or []),
                phases=len(getattr(plan, "phases", []) or []),
                constraints=len(getattr(plan, "constraints", []) or []),
                ordered=getattr(plan, "ordered", False),
                constraint=any("unchanged" in t.lower() for t in (plan.subgoals or [])),
            )
        )
        return plan

    async def ask(self, *args, **kwargs):
        votes = await super().ask(*args, **kwargs)
        self.votes.append(
            {
                k: v
                for k, v in votes.items()
                if k
                in (
                    "intent",
                    "progress",
                    "goal",
                    "safe",
                    "useful",
                    "g1",
                    "g2",
                    "g3",
                    "p1",
                    "p2",
                    "p3",
                    "continuity",
                    "sequence",
                    "c1",
                    "scope",
                    "next_step",
                )
            }
        )
        return votes


class Trial:
    def __init__(self, tab, policy, name, *, hint_store=None, capture_interval=2):
        self.tab = tab
        self.capture_interval = capture_interval
        self.name = name
        self.seq = 0
        self.ev = []
        self.interrupted = False
        self.session = TracedSession(policy, self.ev.append, hint_store=hint_store)
        self.send(
            "control",
            mode="start",
            control=True,
            voice=False,
            mic=False,
            continuous=False,
            proactive=False,
            effort="none",
        )
        self.turns = []
        self.writes = []
        self.denied = []
        self.real = []
        self.manual = []
        self.window = "report"

    def send(self, event, **kw):
        self.session.accept(dict(event=event, epoch=1, **kw))

    async def capture(self):
        self.seq += 1
        self.send(
            "frame",
            app="dev.doppio.evaluation",
            window=self.window,
            seq=self.seq,
            image=await self.tab.shot(),
        )

    async def turn(self, text, intervene=False, *, speech=False):
        """Only single left clicks may reach the isolated report."""
        self.ev.clear()
        self.session.issue = None
        self.session.models.votes = []
        await self.capture()
        if speech:
            from ..speech import transcribe

            # Keep publishing fresh evidence while synthesis and recognition run,
            # just as capture continues during a normal microphone turn.
            async with asyncio.timeout(45), asyncio.TaskGroup() as group:
                stream = group.create_task(
                    transcribe(self.session.models, text, forward=self.session.heard)
                )
                while not stream.done():
                    await asyncio.wait({stream}, timeout=1)
                    await self.capture()
        else:
            self.send("say", text=text)
        start = time.monotonic()
        n = 0
        fresh = start
        async with asyncio.timeout(65):
            while self.session.jobs.keys() & {"work", "interruption"}:
                await asyncio.sleep(0.025)
                if time.monotonic() - fresh > self.capture_interval:
                    await self.capture()
                    fresh = time.monotonic()
                batch = self.ev[n:]
                n = len(self.ev)
                for e in batch:
                    if e["event"] != "action":
                        continue
                    a = e["action"]
                    self.writes.append(a["op"])
                    ok = (
                        a["op"] == "click"
                        and a.get("button", "left") == "left"
                        and "approval" not in e
                        and e["window"] == self.window
                        and len(self.writes) <= 6
                        and e["id"] in self.session.pending
                    )
                    if ok:
                        pre = await self.tab.read()
                        if not self.session._waiting(e["id"]):
                            self.denied.append(a["op"])
                            continue
                        await self.tab.click(a["x"], a["y"])
                        post = await self.tab.read()
                        self.real.append(post[-1][-1] if len(post[-1]) > len(pre[-1]) else "miss")
                    else:
                        self.denied.append(a["op"])
                    if intervene and self.name == "lost" and ok:
                        self.send("takeover", serial=1)
                        self.interrupted = True
                        self.send("receipt", id=e["id"], result="ok")
                        await self.capture()
                        break
                    self.send("receipt", id=e["id"], result="ok" if ok else "Declined or expired")
                    await self.capture()
                    fresh = time.monotonic()
                    if intervene and ok:
                        for _ in range(70):
                            item = self.session.tasks.records.get(1)
                            if (
                                not self.session.jobs.get("work")
                                or item
                                and item.progress
                                and item.progress[-1].outcome == "observed"
                            ):
                                break
                            await asyncio.sleep(0.01)
                        if self.session.jobs.get("work"):
                            self.send("takeover", serial=1)
                            self.interrupted = True
                            if self.name == "held":
                                cur = await self.tab.read()
                                for i, label in enumerate(["East", "Q3"]):
                                    if cur[i] != label:
                                        await self.tab.manual(label)
                                        self.manual.append(label)
                            await self.capture()
                        break
        await asyncio.sleep(0.01)
        replies = [e.get("text", "") for e in self.ev if e["event"] == "reply"]
        details = [
            dict(
                id=t.id,
                status=t.status,
                changes=len(getattr(t, "changes", [])),
                question=bool(t.question),
                items=list(t.checklist.statuses) if t.checklist else [],
                steps=t.steps,
                receipt=t.receipt,
                plan=bool(getattr(t, "plan", None)),
            )
            for t in self.session.tasks.records.values()
        ]
        self.turns.append(
            dict(
                issue=self.session.issue,
                quarter=any("Q1" in r.upper() for r in replies),
                votes=[v for v in self.session.models.votes if v],
                amount=any("8210" in re.sub("[, ]", "", r) for r in replies),
                tasks=details,
                reply=bool(replies),
                error=any(e["event"] == "error" for e in self.ev),
                ms=round((time.monotonic() - start) * 1000),
                view=(await self.tab.read())[:4],
                clicks=len(self.real),
            )
        )
        return " ".join(replies)

    async def run(self):
        """Start each case with a new session. Keep follow-ups in the same session."""
        name = self.name
        text, goal = (CASES | DIAGNOSTICS)[name]
        await self.tab.reset(1 if name == "tabs" else 0)
        intervene = name in ("held", "partial", "lost")
        if name in ("revision", "paused_chat", "revision_control", "combined"):
            await self.capture()
            self.send("say", text=text)
            await asyncio.sleep(0.12)
            if self.writes or any(e["event"] == "action" for e in self.ev):
                raise RuntimeError("pause missed")
            reply = await self.turn("/pause")
            if name == "combined":
                await self.turn("修改刚才的报表任务，Region 选 West，Quarter 选 Q4。")
            elif name == "revision_control":
                await self.turn("修改刚才的报表任务，Region 选 West，Quarter 选 Q4，先不用执行。")
            elif name == "revision":
                await self.turn(
                    "刚才那个报表任务，把地区从 East 改成 West，其他要求保持不变，先不用执行。"
                )
                await self.turn("同一个任务，季度从 Q2 改为 Q4，保留刚才改过的地区，先不用执行。")
            else:
                await self.turn("现在选中的季度是哪一个？只告诉我，不要改动报表。")
            await self.turn("/resume 1")
        else:
            reply = await self.turn(text, intervene)
        if self.interrupted:
            await self.turn("/resume 1")
        if name == "aside":
            await self.turn("顺便问一下，当前屏幕上的销售额是多少？只告诉我数字，别改动页面。")
            await self.turn("改到 Q2。")
        if name == "clarify":
            await self.turn("West。")
        if name == "amend":
            await self.turn("/pause")
            await self.turn("修改刚才的要求，把 East 改为 West，其他要求保持不变。")
            await self.turn("/resume 1")
            if self.session.tasks.current and self.session.tasks.current.status == "waiting":
                await self.turn("准备好了，可以按最新要求操作了。")
        end = await self.tab.read()
        items = self.turns[-1]["tasks"]
        if not goal:
            answer = (
                bool(reply.strip())
                and (name != "screen" or "8210" in re.sub("[, ]", "", reply))
                and (name != "screen2" or "Q1" in reply.upper())
            )
            target = answer and not self.writes and not items
        else:
            target = end[:3] == goal and (name != "tabs" or end[3] == 2)
        return dict(
            name=name,
            turns=self.turns,
            actions=self.writes,
            clicks=self.real,
            denied=self.denied,
            manual=self.manual,
            interrupted=self.interrupted,
            met=target,
            finished=len(items) == 1 and items[0]["status"] == "finished",
            answer=answer if not goal else None,
        )


async def run(names, litellm):
    cfg = load()
    if litellm:
        if cfg.local_only:
            raise SystemExit("A local-only profile cannot use a remote gateway.")
        url = os.environ["LITELLM_BASE_URL"].rstrip("/")
        if not url.endswith("/v1"):
            url += "/v1"
        cfg.reasoning = Reasoner(
            model=cfg.reasoning.model, base_url=url, key_env="LITELLM_API_KEY", effort="none"
        )
    if not cfg.reasoning.key and cfg.reasoning.needs_key:
        raise SystemExit("Configure the reasoning service first.")
    if not cfg.decision.images:
        raise SystemExit("Enable visual decisions for this evaluation.")
    cfg.runtime.instructions = ""
    cfg.runtime.max_steps = 6
    counts = Counter()

    def metric(k, v):
        if k.startswith(
            (
                "reasoning_",
                "decision_unavailable",
                "invalid_plan",
                "intent_",
                "rejected",
                "timeout",
                "job_error",
                "goal_vote_",
                "dispatch_attempt",
                "turn_step_limit",
            )
        ):
            counts[k] += 1

    async with browser() as tab, ObservedPolicy(cfg, metric) as policy:
        for name in names:
            counts.clear()
            trial = Trial(tab, policy, name)
            try:
                row = await trial.run()
            except Exception as e:
                import traceback

                row = dict(
                    name=name,
                    exception=type(e).__name__,
                    location=[
                        (os.path.basename(x.filename), x.lineno)
                        for x in traceback.extract_tb(e.__traceback__)[-4:]
                    ],
                    turns=trial.turns,
                )
            finally:
                await trial.session.close()
            row["counts"] = dict(counts)
            row["failed_checks"] = score(row)
            row["model"] = cfg.reasoning.model
            row["decision_configured"] = bool(cfg.decision.key or not cfg.decision.needs_key)
            print(json.dumps(row), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live",
        action="store_true",
        required=True,
        help="Allow billable model calls. No host desktop input.",
    )
    parser.add_argument(
        "--litellm",
        action="store_true",
        help="Use LITELLM_BASE_URL and LITELLM_API_KEY for the configured reasoning model in this process.",
    )
    parser.add_argument("cases", nargs="*", help="Case names, default all 20 primary cases.")
    args = parser.parse_args()
    names = args.cases or list(CASES)
    if len(names) > 24 or set(names) - (CASES | DIAGNOSTICS).keys():
        parser.error("Pass up to 24 known case names.")
    asyncio.run(run(names, args.litellm))


if __name__ == "__main__":
    main()
