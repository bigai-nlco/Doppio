"""Offline settings transactions use only temporary files and generated keys."""

import io
import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import yaml

from doppio.adapters.model_settings import SettingsError, model_settings, settings
from doppio.config import load


class ModelSettings(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "private.yaml"
        self.dotenv = self.path.with_suffix(".env")
        self.key = uuid.uuid4().hex
        template = Path("config/credentials.example.yaml").read_text()
        self.path.write_text(template.replace('api_key: ""', f'api_key: "{self.key}"', 1))
        self.dotenv.write_text(f"DOPPIO_DECISION_KEY={uuid.uuid4().hex}\n")
        self.enterContext(
            patch.dict(
                os.environ,
                {"DOPPIO_CONFIG": str(self.path), "DOPPIO_ENV": str(self.dotenv)},
                clear=True,
            )
        )

    def save(self, role, **changes):
        revision = settings({"role": role})["revision"]
        return settings({"role": role, "changes": changes, "revision": revision})

    def test_streaming_timing_is_validated_and_saved_independently(self):
        original = settings({"role": "tts"})["fields"]
        self.save("asr", language="zh", silence_ms=550, decode_interval_ms=450)
        self.assertEqual(settings({"role": "tts"})["fields"], original)
        fields = settings({"role": "asr"})["fields"]
        self.assertEqual(fields["language"], "zh")
        self.assertEqual(fields["silence_ms"], 550)
        self.assertEqual(fields["decode_interval_ms"], 450)
        with self.assertRaises(SettingsError):
            self.save("asr", decode_interval_ms=100)
        self.assertEqual(load().asr.decode_interval_ms, 450)
        with self.assertRaises(SettingsError):
            self.save("decision", allow_private_http=True)

    def test_read_and_update_never_export_or_inline_keys(self):
        before = self.path.read_text()
        for role in ("reasoning", "decision", "asr", "tts"):
            result = settings({"role": role})
            self.assertEqual(result["has_key"], role == "reasoning")
            self.assertNotIn("api_key", result["fields"])
            self.assertNotIn(self.key, str(result))
            self.assertNotIn(load().decision.key, str(result))
        self.assertEqual(self.save("reasoning", effort="high"), {"saved": True})
        self.save("decision", images=False)
        self.assertEqual(
            self.path.read_text(),
            before.replace("effort: none", 'effort: "high"', 1).replace(
                "images: true", "images: false", 1
            ),
        )
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(load().reasoning.key, self.key)
        self.assertTrue(load().decision.key)
        self.assertFalse(load().decision.images)

    def test_switch_api_and_preserve_other_roles_comments_and_runtime(self):
        before = self.path.read_text()
        self.save(
            "asr",
            wire="elevenlabs",
            model="scribe_v2_realtime",
            base_url="wss://service.example/v1",
            language="zh",
            api_key="",
            key_env="SPEECH_KEY",
        )
        tts = load().tts
        self.assertEqual(load().asr.language, "zh")
        self.assertEqual(tts.wire, "sglang")
        self.assertEqual(self.path.read_text().split("\ntts:")[1], before.split("\ntts:")[1])
        self.save(
            "tts",
            wire="elevenlabs",
            model="speech",
            base_url="https://service.example",
            api_key=self.key,
            key_env="",
            voice="one_voice",
        )
        self.assertEqual(load().tts.headers(), {"xi-api-key": self.key})
        self.assertIn("# set to null for one speaker", self.path.read_text())
        self.save(
            "tts",
            wire="dashscope",
            model="qwen3-tts-flash-realtime",
            base_url="wss://service.example/api-ws/v1",
            key_env="DASH_KEY",
            api_key="",
            voice="Cherry",
            mandarin_voice=None,
        )
        self.assertFalse(load().tts.key)
        self.assertIsNone(load().tts.mandarin_voice)
        self.assertEqual(load().asr.wire, "elevenlabs")

    def test_reject_stale_invalid_or_unscoped_writes(self):
        revision = settings({"role": "reasoning"})["revision"]
        self.path.write_text(self.path.read_text() + "# externally changed\n")
        before = self.path.read_bytes()
        with self.assertRaisesRegex(SettingsError, "changed"):
            settings({"role": "reasoning", "changes": {"model": "old"}, "revision": revision})
        for role, changes in [
            ("reasoning", {"base_url": "https://new.example/v1"}),
            ("asr", {"base_url": "wss://new.example/v1"}),
            ("asr", {"wire": "elevenlabs", "base_url": "https://new.example/v1", "key_env": "K"}),
            ("tts", {"wire": "elevenlabs", "voice": "../bad", "key_env": "K"}),
            ("tts", {"base_url": "http://example.org", "key_env": ""}),
            ("decision", {"images": 1}),
            ("asr", {"api_key": "has\nnewline"}),
            ("reasoning", {"key_env": "not a variable"}),
            ("reasoning", {"model": "   "}),
            ("tts", {"runtime": {}}),
            ("asr", {"detector_root": "other"}),
        ]:
            with self.subTest(role=role, fields=list(changes)), self.assertRaises(SettingsError):
                self.save(role, **changes)
        self.assertEqual(before, self.path.read_bytes())

    def test_reference_cannot_follow_a_new_batch_destination(self):
        data = yaml.safe_load(self.path.read_text())
        data["tts"].update(wire="batch", transport="system", reference_wav="private.wav")
        self.path.write_text(yaml.safe_dump(data))
        view = settings({"role": "tts"})
        self.assertTrue(view["has_reference"])
        self.assertNotIn("private.wav", str(view))
        with self.assertRaisesRegex(SettingsError, "references"):
            self.save("tts", base_url="http://localhost:8888", key_env="")
        self.save(
            "tts", base_url="https://example.org/v1", wire="elevenlabs", key_env="K", voice="speaker"
        )
        cfg = load()
        self.assertEqual(cfg.tts.transport, "aiohttp")
        self.assertEqual(cfg.tts.reference_wav, "private.wav")
        with self.assertRaisesRegex(SettingsError, "references"):
            self.save("tts", wire="batch", key_env="K")

    def test_local_policy_and_dotenv_are_checked_before_writing(self):
        data = yaml.safe_load(self.path.read_text())
        data["local_only"] = True
        data["reasoning"]["base_url"] = data["decision"]["base_url"] = "http://localhost"
        self.path.write_text(yaml.safe_dump(data))
        with self.assertRaisesRegex(SettingsError, "loopback"):
            self.save("asr", wire="elevenlabs", base_url="wss://api.example", key_env="K")
        data["local_only"] = False
        data["asr"].update(wire="batch", base_url="http://10.0.1.4", allow_private_http=True)
        self.path.write_text(yaml.safe_dump(data))
        with self.assertRaisesRegex(SettingsError, "keyless"):
            self.save("asr", key_env="DOPPIO_DECISION_KEY")

    def test_values_cannot_inject_new_sections_even_in_flow_style(self):
        data = yaml.safe_load(self.path.read_text())
        del data["asr"]["wire"]
        self.path.write_text(json.dumps(data))
        self.save("asr", wire="dashscope", key_env="", model="m: # 語", api_key=self.key)
        self.assertEqual(load().asr.model, "m: # 語")
        self.assertEqual(load().asr.key, self.key)
        self.assertEqual(load().asr.wire, "dashscope")

    def test_sanitized_failure_and_atomic_rollback(self):
        before = self.path.read_bytes()
        with patch("os.replace", side_effect=OSError(self.key)), self.assertRaises(OSError):
            self.save("reasoning", model="other")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(set(self.path.parent.iterdir()), {self.path, self.dotenv})
        self.path.write_text(f"invalid: [ {self.key}")
        with patch("sys.stdin") as stdin:
            stdin.buffer = io.BytesIO(b'{"role":"reasoning"}')
            (result,) = model_settings()
        self.assertIn("error", result)
        self.assertNotIn(self.key, str(result))
