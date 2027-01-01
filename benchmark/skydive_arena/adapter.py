"""Pixel, playback and pointer bridge for one isolated Arena tab."""

import asyncio
import base64

from pydantic import ValidationError

from doppio.domain.actions import Click, Drag

VIEWPORT = {"width": 1280, "height": 820}
ACK_TIMEOUT = 3

# Mirror the page's final Web Audio mix. Keep the original destination and timing.
# A second context does real-time resampling. Its worklet emits 20 ms of mono PCM16
# at a time and leaves its own output silent. No media devices or clip data.
TAP = """
async () => {
    const capture = new AudioContext({sampleRate: 16000});
    const module = `
        registerProcessor("pcm", class extends AudioWorkletProcessor {
            constructor() {
                super();
                this.data = new DataView(new ArrayBuffer(640));
                this.offset = 0;
            }
            process([channels]) {
                if (!channels.length) return true;
                for (const sample of channels[0]) {
                    const level = Math.max(-1, Math.min(1, sample));
                    this.data.setInt16(this.offset, level * 32767, true);
                    this.offset += 2;
                    if (this.offset === 640) {
                        this.port.postMessage(this.data.buffer);
                        this.offset = 0;
                    }
                }
                return true;
            }
        });
    `;
    await capture.audioWorklet.addModule("data:text/javascript," + encodeURIComponent(module));
    await capture.resume();
    const tap = new AudioWorkletNode(capture, "pcm", {channelCount: 1, channelCountMode: "explicit"});
    // Keep at most one second in the tab. Pull a few blocks per browser
    // round trip instead of creating an unbounded chain of host callbacks.
    const pending = [];
    let overflow = false, notify;
    tap.port.onmessage = ({data}) => {
        if (pending.length === 50) overflow = true;
        else pending.push(btoa(String.fromCharCode(...new Uint8Array(data))));
        if (pending.length >= 3 && notify) {
            notify();
            notify = undefined;
        }
    };
    tap.connect(capture.destination);
    const connect = AudioNode.prototype.connect;
    AudioNode.prototype.connect = function(target, ...args) {
        const result = connect.call(this, target, ...args);
        if (target === this.context.destination) {
            AudioNode.prototype.connect = connect;
            const mirror = this.context.createMediaStreamDestination();
            this.connect(mirror);
            capture.createMediaStreamSource(mirror.stream).connect(tap);
        }
        return result;
    };
    return async () => {
        if (pending.length < 3) await new Promise(resolve => { notify = resolve; });
        if (overflow) throw new Error("Audio backlog");
        return pending.splice(0);
    };
}
"""


class Audio:
    def __init__(self):
        self.audible = False

    async def stream(self, client, source):
        while True:
            async with asyncio.timeout(3):
                for pcm in await source.evaluate("read => read()"):
                    block = base64.b64decode(pcm, validate=True)
                    if len(block) != 640:
                        raise RuntimeError("Invalid Arena audio stream")
                    await client.send("audio", pcm=pcm)
                    self.audible |= any(block)


def coordinates(point):
    width, height = VIEWPORT["width"], VIEWPORT["height"]
    return min(int(point.x * width), width - 1), min(int(point.y * height), height - 1)


# A hit test may veto input, but never supplies coordinates or labels to the agent.
IN_BOUNDS = """
points => !document.hidden && !document.querySelector("#download") && points.every(([x, y]) => {
    const target = document.elementFromPoint(x, y);
    return target && (target.closest("#stage") || (points.length === 1 && target.closest("#start")));
})
"""


class Tab:
    """Serialize frame publication and dispatch while speech can still revoke a turn."""

    def __init__(self, page, client):
        self.page = page
        self.stage_or_result = page.locator("#stage, #download")
        self.url = page.url
        self.client = client
        self.lock = asyncio.Lock()
        self.held = False
        self.finished = False
        self.sent_at = 0.0
        self.speech_turns = 0
        self.used = set()

    def observe(self, event):
        if event["event"] == "invalidate":
            self.held = False
        elif event["event"] == "utterance":
            self.speech_turns += 1
        elif event["event"] == "release":
            self.held = True
        elif event["event"] == "status" and "playback" in event:
            self.held = event["playback"] == "hold"

    async def publish(self):
        if self.finished:
            return
        if self.page.url != self.url:
            raise RuntimeError("Arena navigation")
        loop = asyncio.get_running_loop()
        if self.client.seq != self.client.frame_received:
            if self.client.frame_received > self.client.seq or loop.time() - self.sent_at >= ACK_TIMEOUT:
                raise RuntimeError("Missing or invalid frame acknowledgement")
            return
        image = await self.page.screenshot(type="jpeg", quality=90)
        # A screenshot started during play can finish on the referee page.
        if not await self.page.evaluate("() => !document.querySelector('#download')"):
            self.finished = True
            return
        if self.page.url != self.url:
            raise RuntimeError("Arena navigation")
        if not self.finished:
            self.sent_at = loop.time()
            await self.client.frame(image)

    async def frames(self):
        while True:
            await asyncio.sleep(0.5)
            async with self.lock:
                await self.publish()

    def current(self, event):
        client = self.client
        return (
            not self.finished
            and not self.held
            and client.seq == client.frame_received
            and self.page.url == self.url
            and event.get("window") == client.channel
            and all(
                type(event.get(k)) is int and event[k] == getattr(client, k)
                for k in ("epoch", "turn", "seq")
            )
        )

    async def allowed(self, event, points):
        # A turn can be revoked while Chrome is checking the target.
        return (
            self.current(event) and await self.page.evaluate(IN_BOUNDS, points) and self.current(event)
        )

    async def dispatch(self, event):
        client = self.client
        token = event["id"]
        if token in self.used:
            raise RuntimeError("Duplicate proposal")
        self.used.add(token)

        async def refuse(reason, delivery="none"):
            if event.get("epoch") == client.epoch and event.get("turn") == client.turn:
                await client.send(
                    "receipt", id=token, result="Input refused", reason=reason, delivery=delivery
                )

        if event["event"] != "action" or event.get("routine") is not True or "approval" in event:
            return await refuse("permission")
        if not self.current(event):
            return await refuse("held" if self.held else "repaint")
        data = event.get("action")
        if not isinstance(data, dict):
            return await refuse("permission")
        try:
            action = (Drag if data.get("op") == "drag" else Click).model_validate(data)
        except ValidationError:
            return await refuse("permission")
        if isinstance(action, Click) and action.button != "left":
            return await refuse("permission")
        points = [coordinates(action)]
        if isinstance(action, Drag):
            points.append(coordinates(action.end))
            # Two distinct normalized points can still be the same pixel.
            if points[0] == points[1]:
                return await refuse("target")
        if not await self.allowed(event, points):
            return await refuse("target")
        mouse = self.page.mouse
        await mouse.move(*points[0])
        if not await self.allowed(event, points):
            return await refuse("target")
        complete = True
        try:
            await mouse.down()
            if len(points) == 2:
                x, y = points[0]
                dx, dy = points[1][0] - x, points[1][1] - y
                for step in range(1, 9):
                    point = (x + dx * step / 8, y + dy * step / 8)
                    if not await self.allowed(event, [point, points[1]]):
                        complete = False
                        break
                    await mouse.move(*point)
        finally:
            await mouse.up()
        if not complete or not self.current(event):
            return await refuse("interrupted", "started")
        await client.receipt(event, "Input dispatched")
        await self.publish()

    async def actions(self):
        while True:
            event = await self.client.wait("action", "target_window", "error", limit_s=240)
            if event["event"] == "error":
                # A failed turn leaves Arena's clock running. Check the page directly
                # in case Start took effect before play() observed the transition.
                if not await self.stage_or_result.is_visible():
                    raise RuntimeError("Controller error before Arena started")
                continue
            async with self.lock:
                await self.dispatch(event)


async def play(page, prompt, client):
    """Send the official prompt once. Only the policy can start the game."""
    tab = Tab(page, client)
    client.observer = tab.observe
    audio = Audio()
    async with asyncio.timeout(10):
        source = await page.evaluate_handle(TAP)
    await client.start(
        "com.google.Chrome",
        apps=["chrome"],
        continuous=True,
        control=True,
        mic=True,
        voice=False,
        pace="fast",
        effort="none",
    )
    await tab.publish()
    await client.send("say", text=prompt)
    async with asyncio.TaskGroup() as group:
        workers = [
            group.create_task(tab.frames()),
            group.create_task(tab.actions()),
        ]
        try:
            await tab.stage_or_result.wait_for(timeout=45_000)
            workers.append(group.create_task(audio.stream(client, source)))
            await page.locator("#download").wait_for(timeout=180_000)
        finally:
            tab.finished = True
            for worker in workers:
                worker.cancel()
    return audio.audible, tab.speech_turns
