"""Opt-in browser use. Policy receives only public pixels and bounded visible controls."""

import asyncio
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from .fixture import Feedback, Fixture
from .runner import Controller

STEPS = (
    "用 Chrome 搜索 2048 在线游戏，先停在搜索结果页。",
    "打开最上面的那个链接。",
    "点一下 New Game 开始新的一局，等我的指令。",
    "这个游戏的规则是什么？只讲规则，先别动。",
    "现在这局交给你了，请你自己判断每一步并连续操作，尽量多得分。",
)


class Board(Fixture):
    async def command(self, action, **kw):
        state = await self.host("board", action=action, **kw)
        if state.get("failed"):
            raise AssertionError("Browser rejected operation")
        return state

    async def apply(self, data):
        if data["op"] not in {"search", "search_window", "press", "click", "scroll"}:
            raise AssertionError("Unexpected browser input")
        return await super().apply(data)


async def control(client, request, stats, tag):
    session = client.session
    session.heard("start", "")
    uid = session.interruptions.utterance
    session.heard("final", request)
    await asyncio.gather(*(v for k, v in session.jobs.items() if k.startswith("vote:")))
    if request:
        stats.setdefault("interjections", []).append(dict(utterance_id=uid, control=tag))
    if session.turn != stats["turn"] or "work" not in session.jobs:
        raise AssertionError("Task displaced")


async def play(client, stats, *, limit=5, instruction=STEPS[-1]):
    gaps = []
    previous = 0
    fixture, session = client.fixture, client.session
    await fixture.observe(client.send)
    start = time.monotonic()
    session.heard("start", "")
    stats["utterance_id"] = session.interruptions.utterance
    session.heard("final", instruction)
    stats["turn"] = session.turn
    leased = False
    noise = False
    resumed = False
    while True:
        try:
            event = await asyncio.wait_for(client.events.get(), 0.12)
        except TimeoutError:
            fixture.heartbeat(client.send)
            continue
        kind = event["event"]
        if event["turn"] < stats["turn"]:
            continue
        if kind in {"question", "target_window", "idle", "error", "release"}:
            stats["blocked"] = kind
            raise AssertionError("Premature termination")
        if kind != "action":
            continue
        op = event["action"]["op"]
        fixture.feedback.operations.append(op)
        if (
            event["turn"] != stats["turn"]
            or event["window"] != fixture.window
            or not fixture.image_seq <= event["seq"] <= fixture.seq
            or event.get("approval")
            or not session.desktop.running.is_set()
        ):
            raise AssertionError("Wrong binding")
        if not leased:
            if (
                not event.get("routine")
                or op != "play"
                or not event["action"]["autonomous"]
                or event["action"]["directions"]
            ):
                raise AssertionError("Expected one scoped lease")
            leased = True
            client.send("receipt", id=event["id"], result="ok")
            fixture.heartbeat(client.send)
            continue
        if op != "move" or event.get("routine"):
            raise AssertionError("Unexpected delegated effect")
        stats.setdefault("first_move_ms", round(1000 * (time.monotonic() - start)))
        posted = time.monotonic_ns()
        counters = await fixture.command("move", direction=event["action"]["direction"])
        interval = {
            "index": counters["keys"],
            "sent_ms": round(posted / 1e6 - start * 1000, 2),
            "host_ms": round((time.monotonic_ns() - posted) / 1e6, 2),
            "changed": counters["changed"] > stats.get("changed", 0),
        }
        stats.setdefault("input_samples", []).append(interval)
        if interval["changed"]:
            if previous:
                gaps.append(round((posted - previous) / 1e6, 2))
                stats["effective_gaps_ms"] = gaps
            previous = posted
        stats.update(counters)
        stats["effective_ratio"] = round(counters["changed"] / counters["keys"], 3)
        if counters["changed"]:
            stats.setdefault("first_change_ms", round(1000 * (time.monotonic() - start)))
        if not noise:
            await control(client, "", stats, "noise")
            noise = stats["noise_preserved"] = session.desktop.running.is_set()
        pause = limit == 5 and counters["changed"] >= 2 and not resumed
        if pause:
            await control(client, "暂停当前任务，等我说继续。", stats, "pause")
            if session.desktop.running.is_set():
                raise AssertionError("Pause ignored")
        client.send("receipt", id=event["id"], result="ok", posted_at_ns=posted)
        interval["receipt_ms"] = round((time.monotonic() - start) * 1000, 2)
        await fixture.observe(client.send)
        interval["observed_ms"] = round((time.monotonic() - start) * 1000, 2)
        if pause:
            # Keep publishing evidence while paused, so lack of frames cannot mask a key.
            for _ in range(5):
                await asyncio.sleep(0.12)
                fixture.heartbeat(client.send)
            while not client.events.empty():
                if client.events.get_nowait()["event"] in {"action", "error", "release", "idle"}:
                    raise AssertionError("Work continued or ended during pause")
            await control(client, "继续刚才的任务。", stats, "resume")
            if not session.desktop.running.is_set():
                raise AssertionError("Resume ignored")
            resumed = stats["resumed"] = True
        if counters["changed"] >= limit and counters["score"] > 0:
            client.send("takeover", serial=1)
            await asyncio.sleep(0.3)
            while not client.events.empty():
                if client.events.get_nowait()["event"] == "action":
                    raise AssertionError("Input after takeover")
            if (
                "work" in session.jobs
                or session.state.delegation
                or (not resumed and limit == 5)
                or not noise
                or counters != await fixture.command("state")
            ):
                raise AssertionError("Task not revoked")
            stats["takeover"] = True
            stats["stop_reason"] = "operator_takeover"
            return
        if counters["keys"] >= max(14, limit * 2):
            raise AssertionError("Insufficient game progress")


async def evaluate(host, policy):
    rows = []
    with TemporaryDirectory(prefix="doppio-board-") as temp:
        fixture = Board(host, Path(temp))
        client = Controller(fixture, policy, Path(temp) / "metrics.jsonl")
        try:
            for i, request in enumerate(STEPS):
                fixture.feedback = Feedback()
                stats = dict(step=i + 1, failures=[], actions=fixture.feedback.operations)
                rows.append(stats)
                started = time.monotonic()
                try:
                    async with asyncio.timeout(85 if i == 4 else 50):
                        if i == 0:
                            await fixture.command("reset")
                        if i == 4:
                            await play(client, stats)
                        else:
                            await client.step(request, stats)
                            state = await fixture.command("state")
                            stats.update(state)
                            feedback = fixture.feedback
                            if (
                                state["searches"] != 1
                                or state["clicks"] != min(2, i)
                                or state["restarts"] != int(i >= 2)
                                or state["ready"] != (i >= 1)
                                or state["keys"]
                                or feedback.questions
                                or feedback.errors
                                or (i == 3 and not feedback.replies)
                            ):
                                raise AssertionError("Checkpoint failed")
                except (TimeoutError, AssertionError, ValueError, KeyError) as exc:
                    stats["failures"].append(stats.get("blocked", type(exc).__name__))
                    break
                finally:
                    stats["elapsed_ms"] = round((time.monotonic() - started) * 1000)
        finally:
            await client.session.close()
            client.attach_metrics(rows + [r for s in rows for r in s.get("interjections", [])])
    return dict(
        task="browser.autonomous_2048",
        steps=rows,
        skipped=len(STEPS) - len(rows),
        passed=len(rows) == len(STEPS) and all(not s["failures"] for s in rows),
    )
