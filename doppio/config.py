"""Private, explicitly addressed model endpoints. No provider discovery or model fallbacks."""

import ipaddress
import os
import re
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import yaml
from pydantic import Field, SecretStr, model_validator

from .domain.schema import Strict


class Endpoint(Strict):
    model: str = Field(min_length=1)
    base_url: str
    key_env: str = ""
    api_key: SecretStr = SecretStr("")

    @property
    def local(self) -> bool:
        host = urlsplit(self.base_url).hostname
        if host == "localhost":
            return True
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return False

    @property
    def private_http(self) -> bool:
        return False

    @property
    def needs_key(self) -> bool:
        return not self.local and not self.private_http

    @property
    def key(self) -> str:
        return self.api_key.get_secret_value() or os.getenv(self.key_env, "")

    def headers(self) -> dict:
        if self.private_http and self.key:
            raise ValueError("Never send keys over plaintext LAN HTTP")
        if self.needs_key and not self.key:
            raise ValueError(f"Missing credentials for {self.model}")
        return self.auth_headers(self.key) if self.key else {}

    def auth_headers(self, key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {key}"}

    def url(self, path: str) -> str:
        base = self.base_url.rstrip("/")
        if not urlsplit(base).path:
            base += "/v1"
        return base + "/" + path

    @model_validator(mode="after")
    def validate_url(self):
        u = urlsplit(self.base_url)
        if not u.hostname or u.username or u.password or u.query or u.fragment or u.port == 0:
            raise ValueError("Use a base URL without credentials, query or fragment")
        if self.needs_key and u.scheme not in ("https", "wss"):
            raise ValueError("Remote endpoints require TLS")
        return self


class Reasoner(Endpoint):
    effort: Literal["none", "low", "medium", "high"] = "low"


class Decider(Endpoint):
    images: bool = False

    @property
    def openrouter(self):
        return urlsplit(self.base_url).hostname == "openrouter.ai"

    @property
    def wire_model(self):
        if self.openrouter and self.model in {"jev-1.14", "jev-1.14.0"}:
            return "typesafe/jev-1.14"
        return self.model


class Speech(Endpoint):
    wire: Literal["vllm", "dashscope", "batch", "elevenlabs", "sglang"] = "vllm"
    allow_private_http: bool = False
    transport: Literal["aiohttp", "system"] = "aiohttp"

    def auth_headers(self, key: str) -> dict[str, str]:
        if self.wire == "elevenlabs":
            return {"xi-api-key": key}
        return super().auth_headers(key)

    @model_validator(mode="after")
    def validate_transport(self):
        if self.transport == "system" and (
            self.wire != "batch" or self.key or not (self.private_http or self.local)
        ):
            raise ValueError("Use a keyless local batch service for system audio HTTP")
        return self

    @property
    def private_http(self) -> bool:
        url = urlsplit(self.base_url)
        schemes = {"batch": ("http",), "sglang": ("http", "ws")}
        if not self.allow_private_http or url.scheme not in schemes.get(self.wire, ()):
            return False
        try:
            ip = ipaddress.IPv4Address(url.hostname)
        except ValueError:
            return False
        return any(
            ip in ipaddress.ip_network(cidr)
            for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        )


class Recognition(Speech):
    language: str = Field(default="auto", pattern=r"^(auto|[a-z]{2,3})$")
    decode_interval_ms: int = Field(default=600, ge=200, le=30000)
    silence_ms: int = Field(
        default_factory=lambda data: 200 if data.get("wire") == "batch" else 300, ge=96, le=3000
    )
    rms: float = Field(default=0.016, gt=0, lt=1)
    detector_root: str = "turn"
    turn_detector: Literal["doppioturn"] = "doppioturn"
    # Accept older private profiles without forwarding obsolete device or language hints.
    device: Literal["auto", "cpu", "mps", "cuda"] = Field(default="auto", exclude=True)
    turn_language: Literal["en", "zh"] = Field(default="en", exclude=True)
    vad_threshold: float = Field(default=0.5, gt=0, lt=1)
    end_threshold: float = Field(default=0.8, gt=0, lt=1)
    max_silence_ms: int = Field(default=1300, ge=400, le=3500)
    opening_pause_ms: int = Field(default=704, ge=0, le=1500)
    clause_pause_ms: int = Field(default=608, ge=0, le=1500)
    prewarm: bool = False


class VoiceReference(Strict):
    reference_wav: str = Field(min_length=1, max_length=4096)
    reference_text: str = Field(min_length=1, max_length=1024)


class Synthesis(Speech):
    voice: str = Field(
        default_factory=lambda data: "default" if data.get("wire") == "sglang" else "Katerina",
        min_length=1,
        max_length=128,
    )
    mandarin_voice: str | None = Field(
        default_factory=lambda data: None if data.get("wire") == "sglang" else "Cherry",
        min_length=1,
        max_length=128,
    )
    reference_wav: str = ""
    reference_text: str = Field(default="", max_length=1024)
    language: Literal[
        "auto",
        "English",
        "Chinese",
        "Japanese",
        "Korean",
        "German",
        "French",
        "Russian",
        "Portuguese",
        "Spanish",
        "Italian",
    ] = "auto"
    seed: int | None = Field(default=None, ge=0, le=2147483647)
    mandarin_reference: VoiceReference | None = None

    @model_validator(mode="after")
    def validate_voice(self):
        if self.wire == "elevenlabs" and (
            "voice" not in self.model_fields_set or not re.fullmatch(r"[A-Za-z0-9_-]+", self.voice)
        ):
            raise ValueError("Enter an ElevenLabs voice ID")
        return self


class Runtime(Strict):
    speech_interruption: Literal["immediate", "selective"] = "selective"
    interruption_prefetch: bool = True
    interruption_joint: bool = False
    intent_thresholds: dict[
        Literal["interruption", "task", "structured", "conversation", "command"], float
    ] = Field(default_factory=dict)

    metrics_path: str = Field(default="", pattern=r"^$|^.+[.]jsonl$")
    min_probability: float = Field(default=0.82, gt=0.5, le=1)
    decision_timeout_s: float = Field(default=4, gt=0, le=60)
    visual_decision_timeout_s: float = Field(default=12, gt=0, le=60)
    reasoning_timeout_s: float = Field(default=35, gt=0, le=180)
    max_steps: int = Field(default=36, ge=1, le=500)
    session_minutes: int = Field(default=30, ge=1, le=240)
    proactive_seconds: float = Field(default=12, ge=3)
    instructions: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def stricter_intent_thresholds(self):
        if any(
            not self.min_probability <= threshold <= 1 for threshold in self.intent_thresholds.values()
        ):
            raise ValueError("Intent thresholds must be between min_probability and 1")
        return self


class Config(Strict):
    local_only: bool = False
    reasoning: Reasoner
    decision: Decider
    asr: Recognition
    tts: Synthesis
    runtime: Runtime = Runtime()

    @model_validator(mode="after")
    def protocols(self):
        for name in SERVICES:
            endpoint = getattr(self, name)
            websocket = (name == "asr" and self.asr.wire != "batch") or (
                name == "tts" and self.tts.wire == "dashscope"
            )
            allowed = ("ws", "wss") if websocket else ("http", "https")
            if urlsplit(endpoint.base_url).scheme not in allowed:
                raise ValueError(f"{name}: expected {allowed}")
            if self.local_only and not endpoint.local:
                raise ValueError(f"{name} violates local_only")
        if self.asr.wire == "batch" and self.asr.max_silence_ms < self.asr.silence_ms:
            raise ValueError("max_silence_ms must be at least silence_ms")
        return self


SERVICES = ("reasoning", "decision", "asr", "tts")


def config_path() -> Path:
    return Path(os.getenv("DOPPIO_CONFIG", "config/credentials.yaml")).expanduser().resolve()


def load() -> Config:
    cfg = Config.model_validate(yaml.safe_load(config_path().read_text(encoding="utf8")))
    return resolve_keys(cfg)


def resolve_keys(cfg: Config) -> Config:
    # Never source a shell file, expand expressions, or export credentials to child processes.
    path = Path(os.getenv("DOPPIO_ENV", ".env")).expanduser()
    if path.is_file():
        for line in path.read_text(encoding="utf8").splitlines():
            name, sep, value = line.strip().removeprefix("export ").partition("=")
            if not sep or not name.strip().isidentifier():
                continue
            for service in SERVICES:
                endpoint = getattr(cfg, service)
                if endpoint.key_env == name.strip() and not endpoint.key:
                    endpoint.api_key = SecretStr(value.strip().strip("\"'"))
    return cfg
