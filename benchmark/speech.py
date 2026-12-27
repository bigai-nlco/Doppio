"""Live speech checks using service output or an API-generated ASR stimulus."""

import argparse
import asyncio
import json
import time

from doppio.config import load
from doppio.models import Models, question
from doppio.runtime import describe
from doppio.speech import recognize, synthesize

from .audio import RATE, fixture, resample
from .prepare_voice import SENTENCE


async def stimulus(models, sentence, asr_only):
    if not asr_only:
        async for chunk in synthesize(models.pool["tts"], models.config.tts, sentence):
            yield chunk
        return
    yield await asyncio.to_thread(fixture, "utterance")


async def transcribe(models, sentence, *, asr_only=False, forward=None):
    cfg = models.config
    queue = asyncio.Queue(maxsize=50)
    ready = asyncio.Event()
    final = asyncio.Future()
    start = time.monotonic()
    timing = {}

    def record(key):
        timing.setdefault(key, round(1000 * (time.monotonic() - start), 1))

    def metric(key, value):
        if key == "turn_inference_ms":
            timing.setdefault(key, []).append(round(value, 2))

    def heard(kind, text):
        record(kind + "_ms")
        if forward and not final.done():
            forward(kind, text)
        if kind == "ready":
            ready.set()
        if kind == "final" and text and not final.done():
            final.set_result(text)

    if cfg.asr.wire == "batch":
        await models.detector.warm()
        record("warm_ms")
    async with asyncio.TaskGroup() as group:
        reader = group.create_task(
            recognize(models.pool["asr"], cfg.asr, queue, heard, models.detector, metric)
        )
        await ready.wait()
        pcm = bytearray()
        async for data in stimulus(models, sentence, asr_only):
            record("first_pcm_ms")
            pcm.extend(data)
        audio = await asyncio.to_thread(resample, bytes(pcm), RATE, 16000)
        playback = time.monotonic()
        for offset in range(0, len(audio), 640):
            await queue.put(audio[offset : offset + 640].ljust(640, b"\0"))
            await asyncio.sleep(max(0, playback + (offset + 640) / 32000 - time.monotonic()))
        record("end_pcm_ms")
        for _ in range(20 + max(cfg.asr.max_silence_ms, cfg.asr.silence_ms) // 20):
            await queue.put(bytes(640))
            await asyncio.sleep(0.02)
        text = await final
        reader.cancel()
    return text, timing


async def probe(models, asr_only=False):
    sentence = SENTENCE
    text, timing = await transcribe(models, sentence, asr_only=asr_only)
    answer = await models.ask(
        {"reference": sentence, "transcript": text},
        {
            "match": question(
                "Does the speech transcription preserve the sentence?",
                {"yes": "same words or meaning", "no": "mismatch"},
            )
        },
    )
    label = "asr_pass" if asr_only else "speech_loopback_pass"
    print(json.dumps({label: answer["match"] == "yes", "timing": timing}, indent=2))
    return int(answer["match"] != "yes")


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--asr-only", action="store_true")
    args = parser.parse_args()
    try:
        async with asyncio.timeout(45), Models(load()) as models:
            return await probe(models, args.asr_only)
    except Exception as exc:
        print(describe(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
