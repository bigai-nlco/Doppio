import ast
import base64
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml
from PIL import Image, ImageDraw
from pydantic import ValidationError

from benchmark.agent import command
from benchmark.report import summary
from doppio.actions import Click, Plan, TypeText
from doppio.config import Config, Decider, load
from doppio.domain.decisions import ProviderUnavailable
from doppio.models import Rejected, response_text, winner
from doppio.perception import decision_image, islands


async def stream(lines):
    for line in lines:
        yield line.encode()


class Protocol(unittest.IsolatedAsyncioTestCase):
    def test_actions_reject_extra_and_unsafe_values(self):
        for action in [
            {"op": "shell", "code": "x"},
            {"op": "key", "key": "cmd+q"},
            {"op": "click", "x": -0.1, "y": 1},
            {"op": "click", "x": 0.2, "y": 1, "js": "code"},
            {"op": "click", "x": 0.1, "y": float("nan")},
            {"op": "type", "text": "a\x00b"},
        ]:
            with self.assertRaises(ValidationError):
                Plan.model_validate({"alternatives": [action]})

    def test_private_keys_and_protocols(self):
        with tempfile.TemporaryDirectory() as tmp:
            dotenv = Path(tmp) / "keys"
            dotenv.write_text('DOPPIO_DECISION_KEY="only-for-unittest"\nUNRELATED=do_not_load\n')
            with patch.dict(
                os.environ,
                {"DOPPIO_CONFIG": "config/credentials.example.yaml", "DOPPIO_ENV": str(dotenv)},
                clear=True,
            ):
                cfg = load()
                self.assertNotIn("only-for-unittest", str(cfg))
                self.assertNotIn("UNRELATED", os.environ)
                self.assertEqual(cfg.decision.headers()["Authorization"], "Bearer only-for-unittest")
        for url in [
            "http://example.org/v1",
            "https://key@provider.invalid",
            "https://host/path?api_key=value",
        ]:
            with self.assertRaises(ValidationError):
                Decider(model="x", base_url=url)
        with self.assertRaises(ValidationError):
            Config.model_validate(
                {
                    **yaml.safe_load(Path("config/credentials.example.yaml").read_text()),
                    "local_only": True,
                }
            )
        router = Decider(model="jev-1.14.0", base_url="https://openrouter.ai/api/v1")
        self.assertEqual(router.wire_model, "typesafe/jev-1.14")
        self.assertEqual(
            Decider(model="GS1", base_url="http://127.0.0.1:8000").url("systemone"),
            "http://127.0.0.1:8000/v1/systemone",
        )

    def test_distribution_not_confidence(self):
        for bad in [
            {"a": 0.5, "b": 0.5},
            {"a": 1},
            {"a": 1.0, "bad": 0},
            {"a": 0.1, "b": 0.9},
            {"a": float("nan"), "b": 0},
            {"a": 1, "b": 0.1},
            {"a": True, "b": False},
        ]:
            with self.assertRaises(Rejected):
                winner({"choice": "a", "confidence": 1, "probabilities": bad}, {"a", "b"}, 0.5)
        self.assertEqual(
            winner(
                {"choice": "a", "probabilities": {"a": 0.9, "b": 0.1}, "confidence": 0.6},
                {"a", "b"},
                0.82,
            ),
            "a",
        )

    async def test_sse_requires_completed(self):
        chunks = [
            ": heartbeat\r\n",
            'data: {"type":"response.output_text.delta","delta":"{}"}\r\n',
            "\r\n",
        ]
        with self.assertRaises(Rejected):
            await response_text(stream(chunks), lambda: None)
        chunks += ['data: {"type":"response.completed","response":{"status":"completed"}}\n', "\n"]
        self.assertEqual(await response_text(stream(chunks), lambda: None), "{}")

    async def test_streamed_server_errors_are_unavailable_without_provider_text(self):
        for event in (
            {
                "type": "response.failed",
                "response": {"error": {"code": "server_error", "message": "private"}},
            },
            {"type": "error", "code": "server_error", "message": "private"},
        ):
            with self.subTest(kind=event["type"]):
                with self.assertRaises(ProviderUnavailable) as failure:
                    await response_text(stream(["data: " + json.dumps(event), ""]), lambda: None)
                self.assertNotIn("private", str(failure.exception))

    async def test_other_stream_failures_are_not_optional(self):
        for event in (
            {
                "type": "response.failed",
                "response": {"error": {"code": "content_filter", "message": "server_error"}},
            },
            {"type": "response.failed", "response": {"error": None}},
            {"type": "response.failed", "response": {"error": {"code": ["server_error"]}}},
            {"type": "error", "code": "invalid_request_error"},
            {"type": "response.incomplete", "response": {"error": {"code": "server_error"}}},
            {"type": "response.refusal.delta", "delta": "server_error"},
            {"type": "response.refusal.done", "refusal": "server_error"},
        ):
            with self.subTest(kind=event["type"]):
                with self.assertRaises(Rejected) as failure:
                    await response_text(stream(["data: " + json.dumps(event), ""]), lambda: None)
                self.assertNotIsInstance(failure.exception, ProviderUnavailable)

    def test_resize_and_pixel_proposals(self):
        for width, height in [(240, 200), (1920, 1080), (800, 600)]:
            im = Image.new("RGB", (width, height), "white")
            draw = ImageDraw.Draw(im)
            x, y, r = width * 0.25, height * 0.6, height * 0.05
            draw.ellipse((x - r, y - r, x + r, y + r), fill="red")
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            b64 = base64.b64encode(buf.getvalue()).decode()
            new, _ = decision_image(b64)
            with Image.open(io.BytesIO(base64.b64decode(new))) as check:
                self.assertGreaterEqual(min(check.size), 280)
                self.assertLessEqual(max(check.size), 1568)
            (area,) = islands(b64)
            self.assertAlmostEqual(area["x"], 0.25, delta=0.02)
            self.assertAlmostEqual(area["y"], 0.60, delta=0.02)

    def test_guest_commands_are_literals(self):
        payload = "' ); exit() #"
        code = command(TypeText(op="type", text=payload), (1024, 768))
        self.assertEqual(len(ast.parse(code).body), 2)
        self.assertIn("1023, 767", command(Click(op="click", x=1, y=1), (1024, 768)))

    def test_report_retains_failed_runs(self):
        spec = {"release": "v2", "max_steps": 20, "pause_s": 0.5, "domain": "d", "wall_s": 23}
        result = summary(
            [
                dict(spec, task_id="a", score=0.8, status="scored"),
                dict(spec, task_id="b", score=None, status="error"),
            ]
        )
        self.assertEqual(result["mean_evaluator_score"], 0.8)
        self.assertEqual(result["mean_including_unscored_as_zero"], 0.4)
        self.assertEqual(result["unscored"], 1)
        with self.assertRaises(ValueError):
            summary([])
