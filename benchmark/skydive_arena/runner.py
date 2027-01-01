"""Check one Chinese SkyDive-Arena D round offline. Only --live uses configured providers."""

import argparse
import asyncio
import json
import re
from contextlib import asynccontextmanager, nullcontext

from benchmark.session import Controller
from doppio.config import load

from . import ARENA, verify_assets
from .adapter import VIEWPORT, play
from .smoke import loopback

GAMES = {"d1": ("courier", 4), "d2": ("festival", 3)}
RATIO = r"[0-9]+/[0-9]+"
METRICS = {
    "d1": {"派送正确": RATIO, "分拣正确": RATIO, "改单次数": int},
    "d2": {"约束满足": RATIO, "已排艺人": RATIO, "海报失误": int, "调灯": "[✓✗]", "超时": "[是否]"},
}


@asynccontextmanager
async def arena(game):
    """Open the official offline entry point in a disposable Chrome context."""
    from playwright.async_api import async_playwright

    verify_assets()
    name, level = GAMES[game]

    async with async_playwright() as runtime:
        browser = await runtime.chromium.launch(
            channel="chrome",
            headless=True,
            chromium_sandbox=True,
            args=["--disable-sync", "--host-resolver-rules=MAP * ~NOTFOUND"],
        )
        try:
            page = await browser.new_page(
                viewport=VIEWPORT, locale="zh-CN", offline=True, service_workers="block"
            )
            page.set_default_timeout(10_000)
            await page.goto(f"{(ARENA / 'index.html').as_uri()}?lang=zh#{name}")
            await page.locator("#choose").click()
            settings = dict(
                role="agent", mode="single", level=level, edition="advanced", seedMode="official"
            )
            for field, value in settings.items():
                await page.locator(f'#{field} [data-value="{value}"]').click()
            await page.locator("#save").click()
            await page.locator("#agentGuide").click()
            prompt = await page.locator("#prompt").input_value()
            await page.locator("#close").click()
            if not prompt.strip():
                raise ValueError("Missing Arena prompt")
            yield page, prompt
        finally:
            await browser.close()


def summary(game, report, audible):
    """Validate one export, retaining no history, answers or per-event data."""
    name, level = GAMES[game]
    expected = dict(
        version="0.5",
        id=name,
        role="agent",
        mode="single",
        lang="zh",
        seed="live-01",
        edition="advanced",
        level=level,
    )
    if type(report.get("level")) is not int or any(report.get(k) != v for k, v in expected.items()):
        raise ValueError("Wrong Arena round")
    score, passed, voided = report["score"], report["pass"], report["voided"]
    if (
        type(score) is not int
        or not 0 <= score <= 1000
        or type(passed) is not bool
        or type(voided) is not bool
        or (voided and passed)
    ):
        raise ValueError("Invalid Arena result")
    if voided:
        return {"game": game, "status": "voided"}
    if not audible:
        return {"game": game, "status": "incomplete", "reason": "no audible page audio"}
    metrics = {}
    for field, pattern in METRICS[game].items():
        value = report["metrics"].get(field)
        valid = (
            (type(value) is int and value >= 0)
            if pattern is int
            else (isinstance(value, str) and re.fullmatch(pattern, value))
        )
        if not valid:
            raise ValueError("Invalid Arena metric")
        metrics[field] = value
    return {
        "game": game,
        "status": "scored",
        "score": score,
        "pass": passed,
        "voided": voided,
        "metrics": metrics,
    }


async def export(page, game, audible):
    async with page.expect_download() as pending:
        await page.locator("#download").click()
    download = await pending.value
    try:
        path = await download.path()
        return summary(game, json.loads(path.read_bytes()), audible)
    finally:
        await download.delete()


async def run(game, *, live=False):
    phase = "provider configuration"
    try:
        if live and not load().decision.images:
            return dict(game=game, status="incomplete", reason="Arena requires decision.images: true")
        phase = "browser or resources"
        async with arena(game) as (page, prompt):
            phase = "controller or recognition startup"
            async with (
                nullcontext() if live else loopback() as probe,
                Controller(source=True, env=None if live else probe.env) as client,
            ):
                phase = "session or round timeout"
                audible, speech_turns = await play(page, prompt, client)
            phase = "official export"
            result = await export(page, game, audible)
            if live:
                return result | {"speech_turns": speech_turns}
            return probe.report(result)
    except Exception:
        # Provider and Playwright errors can contain private content.
        return {"game": game, "status": "incomplete", "reason": phase}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--game", choices=GAMES, required=True)
    parser.add_argument(
        "--live", action="store_true", help="Send game data to providers. May incur charges."
    )
    args = parser.parse_args()
    result = asyncio.run(run(args.game, live=args.live))
    print(json.dumps(dict(mode="live" if args.live else "offline", **result), ensure_ascii=False))
    return {"checked": 0, "scored": 0, "voided": 2, "incomplete": 1}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
