"""Isolated Silero onset detection and DoppioTurn scoring over inherited pipes."""

import argparse
import base64
import importlib.util
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import onnxruntime as ort

if __package__:
    from . import install
else:
    # Isolated mode omits the trusted worker directory from sys.path.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import install

PRINT = threading.Lock()
SAMPLE_RATE = 16000
CONTEXT = 4 * SAMPLE_RATE
MAX_TURN = 25 * SAMPLE_RATE


class Silero:
    def __init__(self):
        opts = ort.SessionOptions()
        opts.inter_op_num_threads = opts.intra_op_num_threads = 1
        self.model = ort.InferenceSession(
            str(install.verified("silero_vad_16k_op15.onnx")), opts, providers=["CPUExecutionProvider"]
        )
        self.audio = np.empty((1, 64 + 512), np.float32)
        self.inputs = {"input": self.audio, "sr": np.array(SAMPLE_RATE, np.int64)}
        self.reset()

    def reset(self):
        self.audio.fill(0)
        self.inputs["state"] = np.zeros((2, 1, 128), np.float32)

    def __call__(self, raw):
        if len(raw) != 1024:
            raise ValueError("Silero expects 32 ms at 16 kHz")
        self.audio[0, 64:] = np.frombuffer(raw, dtype="<i2")
        self.audio[0, 64:] /= 32768.0
        output, self.inputs["state"] = self.model.run(None, self.inputs)
        self.audio[0, :64] = self.audio[0, -64:]
        return float(output[0, 0])


def load_detector():
    import torch

    torch.set_num_threads(min(4, os.cpu_count() or 1))
    checkpoint = install.verified("doppioturn/model.pt")
    package = install.verified_package()
    spec = importlib.util.spec_from_file_location("eot", package / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    model = module.DoppioTurn.from_checkpoint(checkpoint, device="cpu")
    if model.sample_rate != SAMPLE_RATE or model.context_samples != CONTEXT:
        raise ValueError("Unexpected DoppioTurn audio contract")
    return model


class Scorer:
    """Reuse encoder work only when the request proves the retained audio still matches."""

    def __init__(self, model):
        self.stream = model.stream()
        self.previous = b""

    def reset(self):
        self.previous = b""
        self.stream.reset()

    def __call__(self, raw, turn_samples):
        import torch

        if (
            type(turn_samples) is not int
            or not 0 < turn_samples <= MAX_TURN
            or len(raw) != 2 * min(turn_samples, CONTEXT)
        ):
            raise ValueError("Invalid DoppioTurn window")
        start = time.monotonic()
        added = turn_samples - self.stream.samples
        overlap = len(raw) - 2 * added
        if added <= 0 or overlap <= 0 or not self.previous.endswith(raw[:overlap]):
            self.reset()
            overlap = 0
        # A failed prediction cannot leave a reusable partial update.
        self.previous = b""
        pcm = torch.from_numpy(np.frombuffer(raw, dtype="<i2", offset=overlap).astype(np.int16))
        if not overlap and turn_samples > CONTEXT:
            # push counts the entire turn but keeps only its last four seconds.
            # The discarded prefix supplies duration and never reaches the encoder.
            pcm = torch.nn.functional.pad(pcm, (turn_samples - CONTEXT, 0))
        self.stream.push(pcm)
        score = self.stream.predict()
        if not 0 <= score <= 1:
            raise ValueError("Invalid DoppioTurn probability")
        self.previous = raw
        return {"eot": score, "inference_ms": (time.monotonic() - start) * 1000}


def respond(index, **fields):
    with PRINT:
        print(json.dumps({"id": index, **fields}, allow_nan=False), flush=True)


def run():
    vad = Silero()
    with ThreadPoolExecutor(max_workers=1) as executor:
        # Slow initialization and scoring must never block speech resumption.
        future = executor.submit(lambda: Scorer(load_detector()))

        def score(index, raw, turn_samples):
            try:
                respond(index, **future.result()(raw, turn_samples))
            except Exception as exc:
                respond(index, error=type(exc).__name__)

        for line in sys.stdin.buffer:
            data = json.loads(line)
            index = data["id"]
            kind = data["op"]
            if kind == "reset":
                vad.reset()
                executor.submit(lambda: future.result().reset())
                respond(index, ready=True)
                continue
            raw = base64.b64decode(data["audio"], validate=True)
            if kind == "vad":
                respond(index, vad=vad(raw))
            elif kind == "eot" and 0 < len(raw) <= CONTEXT * 2:
                executor.submit(score, index, raw, data.get("turn_samples"))
            else:
                respond(index, error="InvalidRequest")


def check():
    import torch

    install.verified("doppioturn/LICENSE")
    install.verified("doppioturn/README.md")
    print("Silero silence", Silero()(bytes(1024)))
    model = load_detector()
    print("DoppioTurn v1 mini (CPU)")
    score = Scorer(model)
    silence = score(bytes(32000), 16000)
    print("silence", silence)
    # Exercise the non-silence path and cropped-turn duration without a microphone.
    tone = (4000 * np.sin(2 * np.pi * 220 * np.arange(CONTEXT) / SAMPLE_RATE)).astype("<i2")
    tone[-3200:] = 0
    synthetic = score(tone.tobytes(), 5 * SAMPLE_RATE)
    print("synthetic", synthetic)
    if silence["eot"] != 0 or not 0 < synthetic["eot"] < 1:
        raise ValueError("Unexpected DoppioTurn scores for the offline check")
    # Exercise overlap across the four-second crop, then replace part of the
    # overlap as if a cancelled request belonged to a different utterance.
    for step in (1, 2):
        tone = np.roll(tone, -2560)
        tone[-2560:] = 0
        length = 5 * SAMPLE_RATE + step * 2560
        repeated = score(tone.tobytes(), length)
        direct = model.predict(torch.from_numpy(tone), turn_samples=length)
        if not score.stream.reused_conv_tokens or abs(repeated["eot"] - direct) > 1e-5:
            raise ValueError("DoppioTurn streaming check failed")
    changed = -np.roll(tone, -2560)
    length += 2560
    replacement = score(changed.tobytes(), length)
    direct = model.predict(torch.from_numpy(changed), turn_samples=length)
    if score.stream.reused_conv_tokens or abs(replacement["eot"] - direct) > 1e-5:
        raise ValueError("DoppioTurn stream retained mismatched audio")
    score.reset()
    if score.previous or score.stream.samples:
        raise ValueError("DoppioTurn reset failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("check", "serve"))
    if parser.parse_args().mode == "check":
        check()
    else:
        run()
