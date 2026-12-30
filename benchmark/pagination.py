"""Opt-in Chrome input and result-page readback in an ephemeral, unsigned-in browser."""

import argparse
import asyncio
import base64
import hashlib
import json
import re
from urllib.parse import parse_qs, urlsplit

from .desktop_voice import sensors, spoken_clips
from .session import Controller

LOCAL = "https://catalog.test/search?q=tools"
PUBLIC = "https://www.python.org/search/?q=python"
KEYS = {"pagedown": "PageDown", "pageup": "PageUp", "end": "End", "home": "Home"}


def number(url):
    return int(parse_qs(urlsplit(url).query).get("page", ["1"])[0])


async def serve(route):
    page = number(route.request.url)
    start = (page - 1) * 20
    items = "".join(
        f'<li><a href="/item/{start + i}">Developer tool {start + i}</a> &middot; Documentation and release notes</li>'
        for i in range(1, 21)
    )
    previous = f'<a href="?q=tools&page={page - 1}">上一页</a>' if page > 1 else ""
    following = f'<a href="?q=tools&page={page + 1}">下一页</a>' if page < 4 else ""
    await route.fulfill(
        content_type="text/html;charset=utf-8",
        body=f"""<!doctype html>
    <style>body{{font:22px sans-serif;margin:32px 90px}}li{{padding:15px;border-bottom:1px solid #ddd}}nav{{margin:36px}}a{{padding:16px;color:#1546b3}}</style>
    <header style="position:sticky;top:0;background:white"><label>Search <textarea rows="1" aria-label="Search">tools</textarea></label></header>
    <h1>Search results</h1><main><ul>{items}</ul><nav>{previous} Page {page} of 4 {following}</nav></main>""",
    )


async def publish(client, page):
    picture = await page.screenshot(type="jpeg", quality=90)
    elements = await page.locator("a,button,textarea").evaluate_all("""els => els.map((e,i)=>{
        const b=e.getBoundingClientRect();
        if(b.width<=0 || b.height<=0 || b.top<0 || b.bottom>innerHeight || b.left<0 ||
            b.right>innerWidth || !e.contains(document.elementFromPoint(b.x+b.width/2,b.y+b.height/2)))return null
        if(e.tagName==='TEXTAREA')return {index:i,role:e.value?'AXInsertField':'AXEmptyField',
                label:e.getAttribute('aria-label')||e.title}
        return {index:i,role:e.tagName==='A'?'AXLink':'AXButton',
                label:(e.getAttribute('aria-label')||e.innerText||e.title||'').trim()}
    }).filter(e=>e && e.label && e.label.length<=100).slice(0,32)""")
    controls = []
    bound = {}
    for item in elements:
        index = item.pop("index")
        token = hashlib.sha256(f"{page.url}/{index}".encode()).hexdigest()[:16]
        if item["role"] in {"AXButton", "AXLink"}:
            bound[token] = page.locator("a,button,textarea").nth(index)
        controls.append(dict(item, id=token))
    client.seq += 1
    await client.send(
        "frame",
        seq=client.seq,
        app=client.app,
        window=client.channel,
        image=base64.b64encode(picture).decode(),
        target="a" * 16,
        windows=[dict(key="a" * 16, front=True, name="Chrome")],
    )
    await client.send("controls", seq=client.seq, window=client.channel, service="other", items=controls)
    return bound


async def perform(page, action, bound):
    op = action["op"]
    if op == "key" and not action.get("modifiers") and action["key"] in KEYS:
        await page.keyboard.press(KEYS[action["key"]])
        return action["key"]
    if op == "scroll" and 0 < abs(action["lines"]) <= 12:
        await page.mouse.move(action["x"] * 1050, action["y"] * 760)
        await page.mouse.wheel(0, -action["lines"] * 45)
        return "scroll"
    if op == "press" and action["id"] in bound:
        anchor = bound[action["id"]]
    elif op == "click" and action.get("button", "left") == "left":
        index = await page.evaluate(
            """([x,y])=>Array.from(document.querySelectorAll("a,button")).indexOf(
              document.elementFromPoint(x*innerWidth,y*innerHeight)?.closest("a,button"))""",
            [action["x"], action["y"]],
        )
        if index < 0:
            return None
        anchor = page.locator("a,button").nth(index)
    else:
        return None
    # The only permitted navigation is a page of this same disposable search.
    url = await anchor.evaluate("a=>a.href")
    if not url:
        return None
    before, after = map(urlsplit, (page.url, url))
    args = parse_qs(after.query)
    if (
        (before.scheme, before.netloc, before.path) != (after.scheme, after.netloc, after.path)
        or args.keys() - {"page", "q"}
        or args.get("q") != parse_qs(before.query).get("q")
        or abs(number(url) - number(page.url)) != 1
    ):
        return None
    await anchor.click(timeout=2500)
    await page.wait_for_load_state("domcontentloaded")
    return "click"


async def turn(client, page, request, goal, selector, audio=None):
    bound = await publish(client, page)
    start = client.elapsed()
    initial = await page.evaluate("scrollY")
    oldnumber = number(page.url)
    oldtext = await page.locator(selector).first.inner_text()
    transcript_matched = None
    if audio is None:
        await client.send("say", text=request)
    else:
        stream, clip = audio
        start = client.elapsed() + len(clip) / 32
        stream.extend(clip)
        commit = await client.wait("utterance", limit_s=20)

        # Report only the match bit. Mismatches remain in the task denominator.
        def normalize(value):
            return re.sub(r"[\W_]+", "", value.casefold())

        transcript_matched = normalize(commit["text"]) == normalize(request)
    actions = []
    first = applied = None
    failed = False
    completed = None
    page_positions = []
    while True:
        event = await client.wait("action", "idle", "question", limit_s=35)
        if event["event"] == "idle":
            break
        if event["event"] == "question":
            failed = True
            break
        command = event["action"]
        if (
            event.get("routine") is not True
            or event["seq"] != client.seq
            or "click" in actions
            or len(actions) >= 4
        ):
            failed = True
            break
        if not actions:
            first = round(client.elapsed() - start)
        effect = await perform(page, command, bound)
        if not effect:
            failed = True
            break
        if applied is None:
            applied = round(client.elapsed() - start)
        actions.append(effect)
        await page.wait_for_timeout(260)
        completed = round(client.elapsed() - start)
        if effect in {"end", "pageup"} and goal == "next":
            marker = page.locator('a[href*="page=2"]').last
            if await marker.count() and (box := await marker.bounding_box()):
                page_positions.append(round(box["y"]))
        await client.receipt(event, "Input dispatched")
        bound = await publish(client, page)
    offset = round(await page.evaluate("scrollY") - initial)
    change = number(page.url) - oldnumber
    changed = oldtext != await page.locator(selector).first.inner_text()
    if goal in KEYS:
        passed = (
            actions == [goal]
            and not change
            and not changed
            and (offset if goal == "pagedown" else -offset) > 350
        )
    else:
        passed = actions.count("click") == 1 and changed and change == (1 if goal == "next" else -1)
    return dict(
        goal=goal,
        passed=passed and not failed,
        actions=actions,
        positions=page_positions,
        dy=offset,
        delta=change,
        changed=changed,
        first_ms=first,
        first_applied_ms=applied,
        transcript_matched=transcript_matched,
        observed_ms=completed,
        spoken=audio is not None,
        blocked=failed,
    )


async def run(public, source, spoken, english=False):
    from playwright.async_api import async_playwright

    base = PUBLIC if public else LOCAL
    selector = ".list-recent-events li" if public else "main li"
    rows = []
    cases = [
        ("按一下 Page Down 键。", "pagedown"),
        ("按一下 Page Up 键。", "pageup"),
        ("下一页", "next"),
        ("上一页", "previous"),
        ("下一页", "next"),
    ]
    if english:
        cases = [
            ("Press Page Down.", "pagedown"),
            ("Press Page Up.", "pageup"),
            ("Next page.", "next"),
            ("Previous page.", "previous"),
            ("Next page.", "next"),
        ]
    clips = (
        await spoken_clips([text for text, _ in cases], language="English" if english else "Chinese")
        if spoken
        else []
    )
    async with async_playwright() as runtime:
        browser = await runtime.chromium.launch(channel="chrome", headless=True, chromium_sandbox=True)
        page = await browser.new_page(locale="en-US", viewport={"width": 1050, "height": 760})
        if not public:
            await page.route("**/*", serve)
        client = Controller(source=source)
        async with client:

            async def start():
                await client.start(
                    "com.google.Chrome",
                    apps=["chrome"],
                    continuous=True,
                    voice=False,
                    mic=spoken,
                    control=True,
                    effort="none",
                    pace="fast",
                )

            if spoken:
                async with asyncio.timeout(55):
                    await client.warmed.wait()
            await start()

            async def frozen_view():
                # A new observation follows each native effect.
                return None

            for index, (request, goal) in enumerate(cases):
                try:
                    # Keep a successful prior movement for the reverse turn. A
                    # failed Down must not put the Up test at the document start.
                    if index != 1 or not rows[-1]["passed"]:
                        await page.goto(
                            base + ("&page=2" if index == 3 else ""),
                            wait_until="domcontentloaded",
                            timeout=15000,
                        )
                        await page.locator(selector).first.wait_for(timeout=4500)
                        if index == 1:
                            await page.evaluate("scrollTo(0, innerHeight)")
                        if index in {2, 3}:
                            target = page.locator(f'a[href*="page={2 if index == 2 else 1}"]').last
                            if index == 3 and not await target.count():
                                target = page.locator("a", has_text="Previous").last
                            await target.evaluate("e=>e.scrollIntoView({block:'center'})", timeout=3500)
                        await page.wait_for_timeout(400)
                    if spoken:
                        async with sensors(client, publish=frozen_view) as stream:
                            row = await turn(
                                client, page, request, goal, selector, (stream, clips[index])
                            )
                    else:
                        row = await turn(client, page, request, goal, selector)
                except Exception as problem:
                    row = dict(goal=goal, passed=False, error=type(problem).__name__, blocked=True)
                rows.append(row)
                print(json.dumps(row), flush=True)
                if row.get("blocked"):
                    await start()
        await browser.close()
    return all(row["passed"] for row in rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--public", action="store_true")
    parser.add_argument("--source", action="store_true")
    parser.add_argument("--spoken", action="store_true")
    parser.add_argument("--english", action="store_true")
    args = parser.parse_args()
    raise SystemExit(0 if asyncio.run(run(args.public, args.source, args.spoken, args.english)) else 1)
