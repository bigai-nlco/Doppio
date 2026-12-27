"""Offline perception replay. No capture, network, policy credentials or host input."""

import asyncio
import json
import math
import statistics
import time

from doppio.core.evidence import Observation as Review
from doppio.core.evidence import intent_evidence
from doppio.domain.decisions import Rejected
from doppio.domain.events import Controls, Observation
from doppio.domain.perception import ControlAvailable, ScanCompleted
from doppio.services.perception import PerceptionService, PerceptionView


async def replay(rounds: int = 50) -> dict:
    if not 1 <= rounds <= 1000:
        raise ValueError("Expected 1 to 1000 rounds")
    delays = []
    early = missed = stale = unnecessary = 0
    buttons = [dict(id=f"{i:016x}", label="item", role="AXButton", enabled=True) for i in range(50)]
    loop = asyncio.get_running_loop()
    source = PerceptionService()
    reader = PerceptionView(source)

    def publish(seq, image="", window="w", **kw):
        source.observe(
            Observation(event="frame", epoch=1, app="app", window=window, seq=seq, image=image, **kw)
        )

    def scan(seq, items=(), **kw):
        source.labels(Controls(event="controls", epoch=1, window="w", seq=seq, items=list(items), **kw))

    for _ in range(rounds):
        source.reset()
        publish(1, "one")
        scan(1, buttons)
        start = reader.snapshot()
        waiting = asyncio.create_task(
            reader.wait_for(ScanCompleted(), after=start, deadline=loop.time() + 1)
        )
        await asyncio.sleep(0)
        publish(2)
        scan(2, reversed(buttons))
        await asyncio.sleep(0)
        unnecessary += int(intent_evidence(start) != intent_evidence(reader.snapshot()))
        early += int(waiting.done())
        binding = Review.capture(reader, reader.frame)
        for seq in range(3, 9):
            publish(seq, str(seq))
            await asyncio.sleep(0)
        scan(8, buttons[:1], partial=True)
        await asyncio.sleep(0)
        early += int(waiting.done())
        scan(8, incomplete=True)
        publish(9)
        await asyncio.sleep(0)
        early += int(waiting.done())
        sent = time.perf_counter_ns()
        scan(9, buttons)
        try:
            result = await waiting
            delays.append((time.perf_counter_ns() - sent) / 1000)
            missed += int(result.frame.seq != 9 or not result.controls_complete)
        except (TimeoutError, Rejected):
            missed += 1
        stale += int(binding.current(reader))
        # Inference saw a transient workspace that a final-frame check alone misses.
        before = reader.snapshot()
        publish(10, windows=[dict(key="a" * 16, name="App", front=True)])
        publish(11)
        stale += int(intent_evidence(before) == intent_evidence(reader.snapshot()))
        for switch in (True, False):
            prior = reader.snapshot()
            target = asyncio.create_task(
                reader.wait_for(
                    ControlAvailable(buttons[0]["id"]), after=prior, deadline=loop.time() + 1
                )
            )
            await asyncio.sleep(0)
            if switch:
                publish(12, "two", "other")
                publish(13, "one")
                scan(13, buttons)
            else:
                source.revoke()
            try:
                await target
            except Rejected:
                pass
            except TimeoutError:
                missed += 1
            else:
                stale += 1
    return dict(
        rounds=rounds,
        scan_samples=len(delays),
        premature_returns=early,
        missed_signals=missed,
        stale_accepted=stale,
        unnecessary_intent_invalidations=unnecessary,
        scan_to_ready_us_p50=round(statistics.median(delays), 2) if delays else None,
        scan_to_ready_us_p95=round(sorted(delays)[math.ceil(len(delays) * 0.95) - 1], 2)
        if delays
        else None,
        passed=not (early or missed or stale or unnecessary),
    )


if __name__ == "__main__":
    report = asyncio.run(replay())
    print(json.dumps(report, sort_keys=True))
    raise SystemExit(0 if report["passed"] else 1)
