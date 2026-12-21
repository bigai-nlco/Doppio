import asyncio
import base64
import hashlib
import json
import tempfile
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from pydantic import ValidationError

from doppio.config import Recognition
from doppio.domain.decisions import Rejected
from doppio.providers.detector import Detector
from turn import install


def config(**values):
    return Recognition(model="test", wire="batch", base_url="http://localhost", **values)


class TurnInstallation(unittest.TestCase):
    def test_one_local_detector_and_separate_asr_language(self):
        cfg = config()
        self.assertEqual(
            (cfg.turn_detector, cfg.silence_ms, cfg.end_threshold), ("doppioturn", 200, 0.8)
        )
        self.assertEqual(Recognition(model="test", base_url="ws://localhost").silence_ms, 300)
        legacy = config(turn_language="zh", device="auto", language="fr", silence_ms=128)
        self.assertEqual(
            (legacy.turn_detector, legacy.language, legacy.silence_ms), ("doppioturn", "fr", 128)
        )
        for name in ("voxturn", "livekit", "cloud"):
            with self.subTest(name=name), self.assertRaises(ValidationError):
                config(turn_detector=name)
        for threshold in (0, 1, float("nan")):
            with self.assertRaises(ValidationError):
                config(end_threshold=threshold)

    def test_only_pinned_doppioturn_and_silero_assets(self):
        expected = {
            "silero_vad_16k_op15.onnx",
            "doppioturn/model.pt",
            "doppioturn/README.md",
            "doppioturn/LICENSE",
        }
        modules = (
            "__init__",
            "_checkpoint",
            "engine",
            "features",
            "mimi",
            "model",
            "spectral",
            "stream",
        )
        self.assertEqual(
            set(install.MANIFEST), expected | {f"doppioturn/eot/{name}.py" for name in modules}
        )
        revisions = set()
        for name, item in install.MANIFEST.items():
            self.assertRegex(item["hash"], r"^[a-f0-9]{64}$")
            if name.startswith("doppioturn/"):
                self.assertIn("bigai-nlco/doppio-turn-detector-v1-mini/resolve/", item["url"])
                revision = item["url"].split("/resolve/")[1].split("/")[0]
                self.assertRegex(revision, r"^[a-f0-9]{40}$")
                revisions.add(revision)
        self.assertEqual(len(revisions), 1)
        lock = tomllib.loads((install.HERE / "uv.lock").read_text())
        packages = {p["name"] for p in lock["package"]}
        self.assertIn("torch", packages)
        self.assertFalse(
            packages & {"livekit-agents", "livekit-local-inference", "peft", "transformers"}
        )
        self.assertFalse(any(name.startswith("nvidia-") for name in packages))

    def test_corruption_fails_verification_and_bad_download_does_not_replace_a_file(self):
        name = "doppioturn/eot/model.py"
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(install, "ASSETS", Path(directory)),
        ):
            path = Path(directory) / name
            path.parent.mkdir(parents=True)
            path.write_bytes(b"known")
            record = {
                "url": "https://example.org/model.py",
                "hash": hashlib.sha256(b"known").hexdigest(),
            }
            with (
                patch.dict(install.MANIFEST, {name: record}),
                patch("turn.install.subprocess.run") as run,
            ):
                install.install(name)
                run.assert_not_called()
                self.assertEqual(install.verified(name), path)
                path.write_bytes(b"changed")
                with self.assertRaises(ValueError):
                    install.verified(name)
                with self.assertRaises(ValueError):
                    install.install(name)
                self.assertEqual(path.read_bytes(), b"changed")
                self.assertEqual(list(path.parent.iterdir()), [path])

    def test_unpinned_modules_and_caches_cannot_shadow_verified_sources(self):
        name = "doppioturn/eot/__init__.py"
        record = {"hash": hashlib.sha256(b"").hexdigest()}
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(install, "ASSETS", Path(directory)),
            patch.dict(install.MANIFEST, {name: record}, clear=True),
        ):
            source = Path(directory) / name
            source.parent.mkdir(parents=True)
            source.touch()
            (source.parent / "LICENSE").touch()
            self.assertEqual(install.verified_package(), source.parent)
            (source.parent / "__pycache__").mkdir()
            with self.assertRaisesRegex(ValueError, "Unexpected"):
                install.verified_package()


class LocalDetector(unittest.IsolatedAsyncioTestCase):
    async def test_rolling_window_preserves_full_duration_in_samples(self):
        worker = Detector(config())
        worker.ask = AsyncMock(return_value={"eot": 0.51})
        audio = bytearray(5 * 32000)
        audio[0] = 3
        audio[-1] = 1
        vote = await worker.predict(audio)
        self.assertEqual(vote, {"eot": 0.51})
        worker.ask.assert_awaited_once_with("eot", audio[-4 * 32000 :], turn_samples=80000)
        for raw in (b"", b"odd"):
            with self.assertRaises(Rejected):
                await worker.predict(raw)
        self.assertEqual(worker.ask.await_count, 1)

    async def test_cancelled_reply_is_ignored_and_resumed_audio_is_self_contained(self):
        worker = Detector(config(turn_language="zh"))
        source = asyncio.StreamReader()
        sink = Mock(drain=AsyncMock())
        proc = SimpleNamespace(returncode=None, stdin=sink, stdout=source)
        worker.process = proc
        worker.reader = asyncio.create_task(worker.read(proc))
        try:
            audio = bytearray(32000)
            first = asyncio.create_task(worker.predict(audio))
            await asyncio.sleep(0)
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            packet = json.loads(sink.write.call_args.args[0])
            self.assertEqual((packet["op"], packet["turn_samples"]), ("eot", 16000))
            self.assertNotIn("lang", packet)
            self.assertEqual(base64.b64decode(packet["audio"]), audio)
            worker.cfg.language = "en"
            audio.extend(b"\x80\x00" * 2560)
            second = asyncio.create_task(worker.predict(audio))
            await asyncio.sleep(0)
            packet = json.loads(sink.write.call_args.args[0])
            self.assertEqual(packet["turn_samples"], 18560)
            self.assertNotIn("lang", packet)
            self.assertEqual(base64.b64decode(packet["audio"]), audio)
            source.feed_data(b'{"id":1,"eot":1.0}\n{"id":2,"eot":0.12}\n')
            vote = await asyncio.wait_for(second, 1)
            self.assertEqual(vote["eot"], 0.12)
            self.assertNotIn("invalid", vote)
            self.assertFalse(worker.pending)
        finally:
            source.feed_eof()
            await worker.reader

    async def test_failed_model_does_not_change_backends(self):
        worker = Detector(config())
        source = asyncio.StreamReader()
        proc = SimpleNamespace(returncode=None, stdin=Mock(drain=AsyncMock()), stdout=source)
        worker.process = proc
        worker.reader = asyncio.create_task(worker.read(proc))
        try:
            task = asyncio.create_task(worker.predict(bytes(6400)))
            await asyncio.sleep(0)
            source.feed_data(b'{"id":1,"error":"MissingModel"}\n')
            with self.assertRaisesRegex(Rejected, "make check-turns"):
                await asyncio.wait_for(task, 1)
            self.assertEqual(proc.stdin.write.call_count, 1)
            self.assertEqual(worker.cfg.turn_detector, "doppioturn")
        finally:
            source.feed_eof()
            await worker.reader
