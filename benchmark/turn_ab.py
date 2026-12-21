"""Offline paired turn-end replay. Run in the isolated environment in benchmark/README.md."""

import argparse
import asyncio
import hashlib
import io
import json
import logging
import math
import random
import subprocess
import tempfile
import time
import wave
from dataclasses import asdict, dataclass
from importlib.metadata import version
from pathlib import Path

from doppio.config import Recognition
from doppio.providers.detector import Detector
from doppio.services.segments import (
    BLOCK,
    FRAME_MS,
    MAX_UTTERANCE,
    RESUME_FRAMES,
    next_probe,
    probability,
)

REVISION = "ae834af9e9bddf73d1f550c190aaeb99bf31f523"
SHARDS = {
    "zh": ("00001", "eeb9193e3ac5516ff250f7353a06babef6feefa31a81a1920f85289c4aea073e"),
    "en": ("00002", "52bf7ff71e83d0214d744693839f8a6b14e78e0f26db20dfdb7f589453a50103"),
}
BYTES_PER_MS = 32
ARMS = ("doppioturn", "livekit")
CAP_MS = (MAX_UTTERANCE // BLOCK + 1) * FRAME_MS


def verify(path, lang):
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != SHARDS[lang][1]:
            raise ValueError(f"Unexpected {lang} shard")


def fetch(directory):
    directory.mkdir(parents=True, exist_ok=True)
    for lang, (shards, _) in SHARDS.items():
        path = directory / f"{lang}.parquet"
        if path.exists():
            verify(path, lang)
            continue
        url = (
            "https://huggingface.co/datasets/livekit/eot-bench-data/resolve/"
            f"{REVISION}/data/{lang}/validation-00000-of-{shards}.parquet?download=true"
        )
        with tempfile.TemporaryDirectory(dir=directory) as stage:
            part = Path(stage) / path.name
            subprocess.run(
                [
                    "curl",
                    "-fsSL",
                    "--proto",
                    "=https",
                    "--retry",
                    "2",
                    "--max-time",
                    "300",
                    "--output",
                    str(part),
                    url,
                ],
                check=True,
            )
            verify(part, lang)
            part.rename(path)


def load_samples(directory, lang):
    import pyarrow.parquet as pq

    path = directory / f"{lang}.parquet"
    verify(path, lang)
    table = pq.read_table(path, columns=["language", "cohort", "audio", "silence_spans"])
    if any(value != lang for value in table["language"].to_pylist()) or set(
        table["cohort"].to_pylist()
    ) != {"general"}:
        raise ValueError("Expected the original general cohort only")
    return table


def decode(row):
    with wave.open(io.BytesIO(row["audio"]["bytes"])) as source:
        if (source.getframerate(), source.getnchannels(), source.getsampwidth()) != (16000, 1, 2):
            raise ValueError("Expected mono 16 kHz 16-bit PCM")
        # Give both detectors enough trailing silence for a decision, even in short files.
        pcm = source.readframes(source.getnframes()) + bytes(2000 * BYTES_PER_MS)
    spans = row["silence_spans"]
    if spans[-1]["label"] != "eot" or any(s["label"] != "hold" for s in spans[:-1]):
        raise ValueError("Expected a single final end-of-turn annotation")
    holds = [(round(s["start"] * 1000), round(s["end"] * 1000)) for s in spans[:-1]]
    return pcm, holds, round(spans[-1]["start"] * 1000)


@dataclass(frozen=True)
class Pause:
    start: int  # end of last voiced frame, milliseconds from the start of the file
    resume: int  # first new voiced frame received or end of padded input


def pauses(values, cfg):
    """The same Silero onset, preroll and release hysteresis as batch recognition."""
    onset = 0
    for index, value in enumerate(values):
        onset = onset + 1 if value >= cfg.vad_threshold else 0
        if onset == 3:
            origin = max(0, index + 1 - 8) * FRAME_MS
            last = (index + 1) * FRAME_MS
            break
    else:
        return None, []
    gaps = []
    first_probe = math.ceil(cfg.silence_ms / FRAME_MS) * FRAME_MS
    for i in range(index + 1, len(values)):
        if values[i] >= max(0.05, cfg.vad_threshold - 0.15):
            resume = (i + 1) * FRAME_MS
            if resume - last > first_probe:
                gaps.append(Pause(last, resume))
            last = resume
    gaps.append(Pause(last, (len(values) + 1) * FRAME_MS))
    return origin, gaps


async def voice_activity(detector, pcm):
    await detector.ask("reset")
    values = []
    for offset in range(0, len(pcm) - BLOCK + 1, BLOCK):
        response = await detector.ask("vad", pcm[offset : offset + BLOCK])
        values.append(probability(response["vad"]))
    return values


class ErrorFlag(logging.Handler):
    """LiveKit may return a positive default after an inference exception. Fail the run."""

    failed = False

    def emit(self, record):
        self.failed = True


class Mini:
    def __init__(self):
        from livekit.agents import inference

        self.errors = ErrorFlag(logging.ERROR)
        logging.getLogger("livekit.agents").addHandler(self.errors)
        self.detector = inference.TurnDetector(version="v1-mini")
        self.stream = self.detector.stream()
        if self.stream.model != "turn-detector-v1-mini":
            raise RuntimeError("Expected local LiveKit inference")

    async def close(self):
        await self.stream.aclose()
        logging.getLogger("livekit.agents").removeHandler(self.errors)

    async def threshold(self, lang):
        from livekit.agents.language import LanguageCode

        return probability(await self.detector.unlikely_threshold(LanguageCode(lang)))

    def reset(self, origin):
        self.stream.flush()
        self.offset = origin * BYTES_PER_MS

    async def predict(self, pcm, at):
        from livekit import rtc

        # Feed each sample once. Agents retains the most recent 2 s and tracks turn length.
        stop = at * BYTES_PER_MS
        while self.offset < stop:
            block = pcm[self.offset : min(self.offset + 32000, stop)]
            self.stream.push_audio(rtc.AudioFrame(block, 16000, 1, len(block) // 2))
            self.offset += len(block)
        async with asyncio.timeout(10):
            event = await self.stream.predict()
        if self.errors.failed or not event.inference_duration or self.stream.is_degraded:
            raise RuntimeError("No valid local LiveKit prediction")
        return probability(event.end_of_turn_probability), event.inference_duration * 1000


async def doppio_predict(detector, pcm, origin, at):
    vote = await detector.predict(pcm[origin * BYTES_PER_MS : at * BYTES_PER_MS])
    return probability(vote["eot"]), vote["inference_ms"]


@dataclass(frozen=True)
class Call:
    at: int
    inference: float
    wall: float


@dataclass(frozen=True)
class Decision:
    at: float
    reason: str


async def decide(pause, origin, threshold, predict, cfg, calls, *, reference=False):
    """Replay the pause on the audio clock. A late decision loses to resumed speech."""
    at = pause.start + math.ceil(cfg.silence_ms / FRAME_MS) * FRAME_MS
    stop = min(pause.resume, origin + CAP_MS)
    floor = cfg.opening_pause_ms if pause.start - origin <= 1400 else cfg.clause_pause_ms
    floor = min(floor, cfg.max_silence_ms)
    limit = math.ceil(cfg.max_silence_ms / FRAME_MS)
    retry = False
    while at < stop:
        start = time.perf_counter_ns()
        end, inference = await predict(at)
        wall = (time.perf_counter_ns() - start) / 1e6
        if not math.isfinite(inference) or inference < 0:
            raise ValueError("Invalid timing")
        calls.append(Call(at, round(inference, 4), round(wall, 4)))
        ready = at + wall
        if retry and not reference:
            guard = min(at + RESUME_FRAMES * FRAME_MS, pause.start + limit * FRAME_MS)
            ready = max(ready, guard)
        if ready >= stop:
            return None
        if end >= threshold or int(ready // FRAME_MS) * FRAME_MS - pause.start >= cfg.max_silence_ms:
            commit = max(ready, pause.start + floor)
            if commit < stop:
                return Decision(commit, "eot" if end >= threshold else "timeout")
            return None
        # Keep the reference on its original fixed cadence.
        retry = True
        last = (at - pause.start) // FRAME_MS
        due = last + 5 if reference else next_probe(last, floor, limit)
        at = max(pause.start + due * FRAME_MS, int(ready // FRAME_MS) * FRAME_MS)
    return None


async def replay(detector, mini, cfg, pcm, order, thresholds):
    values = await voice_activity(detector, pcm)
    origin, gaps = pauses(values, cfg)
    result = {}
    if origin is not None:
        mini.reset(origin)
    for arm in order:
        calls, decisions = [], []

        async def predict(at, name=arm):
            if name == "livekit":
                return await mini.predict(pcm, at)
            return await doppio_predict(detector, pcm, origin, at)

        for gap in gaps:
            decision = await decide(
                gap, origin, thresholds[arm], predict, cfg, calls, reference=arm == "livekit"
            )
            if decision is not None:
                decisions.append(asdict(decision))
        result[arm] = {"calls": [asdict(c) for c in calls], "decisions": decisions}
    return {"origin": origin, "frames": len(values), **result}


async def run(args):
    if version("livekit-local-inference") != "0.3.2" or version("livekit-agents") != "1.8.12":
        raise RuntimeError("Use the pinned local inference and Agents packages")
    tables = {lang: load_samples(args.data, lang) for lang in SHARDS}
    rows = [(lang, i) for lang, table in tables.items() for i in range(len(table))]
    random.Random(1701).shuffle(rows)
    if args.limit:
        rows = rows[: args.limit]
    cfg = Recognition(model="batch", base_url="http://localhost", wire="batch")
    detector = Detector(cfg)
    mini = Mini()
    started = time.monotonic()
    try:
        await detector.open()
        thresholds = {
            lang: {"doppioturn": cfg.end_threshold, "livekit": await mini.threshold(lang)}
            for lang in SHARDS
        }
        silence = bytes(8000 * BYTES_PER_MS)
        for _ in range(3):
            mini.reset(0)
            await mini.predict(silence, 8000)
            await doppio_predict(detector, silence, 0, 8000)
        print("Warmup complete", thresholds, flush=True)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x") as f:
            for n, (lang, i) in enumerate(rows, 1):
                pcm, holds, eot = decode(tables[lang].slice(i, 1).to_pylist()[0])
                order = ARMS if n % 2 else ARMS[::-1]
                outcome = await replay(detector, mini, cfg, pcm, order, thresholds[lang])
                record = dict(
                    lang=lang,
                    index=i,
                    holds=holds,
                    eot=eot,
                    device="cpu",
                    thresholds=thresholds[lang],
                    **outcome,
                )
                print(json.dumps(record, allow_nan=False, separators=(",", ":")), file=f, flush=True)
                if n % 25 == 0 or n == len(rows):
                    print(f"{n}/{len(rows)} in {time.monotonic() - started:.1f}s", flush=True)
    finally:
        await mini.close()
        await detector.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("var/turn-ab/data"))
    parser.add_argument("--limit", type=int)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--fetch", action="store_true", help="Download and verify the two public shards, then exit"
    )
    mode.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.fetch:
        fetch(args.data)
    elif args.limit is not None and args.limit <= 0:
        parser.error("--limit must be positive")
    else:
        asyncio.run(run(args))
