"""Offline model editor. No desktop session, network or secret readback."""

import fcntl
import hashlib
import json
import os
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import yaml
from pydantic import ValidationError

from ..config import Config, config_path, resolve_keys

_FIELDS = {
    "reasoning": {"effort"},
    "decision": {"images"},
    "asr": {"wire", "language", "allow_private_http", "silence_ms", "decode_interval_ms"},
    "tts": {"wire", "voice", "mandarin_voice", "language", "allow_private_http"},
}
_COMMON = {"base_url", "model", "key_env"}
_LIMIT = 64 * 1024


class SettingsError(Exception):
    """Only fixed messages from the editor can be displayed by the Mac."""


def _edit(source: str, role: str, changes: dict) -> str:
    """Patch scalar spans so comments, unrelated fields and unexpanded keys survive a save."""
    root = yaml.compose(source, Loader=yaml.SafeLoader)
    (section,) = [node for key, node in root.value if key.value == role]
    first = section.value[0][0].start_mark
    edits = []
    pending = {k: json.dumps(v, ensure_ascii=False) for k, v in changes.items()}
    for key, node in section.value:
        if key.value not in pending:
            continue
        if not isinstance(node, yaml.ScalarNode) or node.start_mark.line != node.end_mark.line:
            raise SettingsError("Edit multiline values in the configuration file.")
        edits.append((node.start_mark.index, node.end_mark.index, pending.pop(key.value)))
    if pending:
        newline = "\r\n" if "\r\n" in source else "\n"
        separator = ", " if section.flow_style else newline + " " * first.column
        extra = "".join(f"{k}: {v}{separator}" for k, v in pending.items())
        edits.append((first.index, first.index, extra))
    for start, end, value in sorted(edits, reverse=True):
        source = source[:start] + value + source[end:]
    return source


def _replace(path: Path, original: bytes, updated: str) -> None:
    # Lock the file we read and check for external edits, including atomic replacements.
    with path.open("rb") as current:
        fcntl.flock(current, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
            temp = Path(out.name)
            try:
                out.write(updated.encode("utf8"))
                out.flush()
                os.fsync(out.fileno())
                if path.read_bytes() != original:
                    raise SettingsError("Configuration changed. Reopen this editor to load it.")
                os.replace(temp, path)
            finally:
                temp.unlink(missing_ok=True)


def _validate(cfg: Config, role: str) -> None:
    endpoint = getattr(cfg, role)
    if not endpoint.model.strip() or any(c.isspace() for c in endpoint.base_url):
        raise SettingsError("Check the model ID and base URL.")
    if endpoint.key_env and not endpoint.key_env.isidentifier():
        raise SettingsError("Enter a variable name without a value or dollar sign.")
    if role == "tts" and not endpoint.voice.strip():
        raise SettingsError("Enter a voice.")
    resolve_keys(cfg)
    if endpoint.key and any(c in endpoint.key for c in "\r\n\0"):
        raise SettingsError("Enter a single-line API key.")
    if endpoint.key and (endpoint.private_http or getattr(endpoint, "transport", None) == "system"):
        raise SettingsError("This local transport requires a keyless service.")
    if endpoint.needs_key and not (endpoint.key or endpoint.key_env):
        raise SettingsError("Enter an API key or choose an environment variable.")


def settings(request: dict) -> dict:
    role = request["role"]
    fields = _COMMON | _FIELDS[role]
    path = config_path()
    original = path.read_bytes()
    revision = hashlib.sha256(original).hexdigest()
    source = original.decode("utf8")
    data = yaml.safe_load(source)
    cfg = Config.model_validate(data)
    endpoint = getattr(cfg, role)
    reference = role == "tts" and bool(cfg.tts.reference_wav or cfg.tts.mandarin_reference)
    if "changes" not in request:
        return {
            "revision": revision,
            "fields": endpoint.model_dump(include=fields),
            "has_key": bool(endpoint.api_key.get_secret_value()),
            "has_reference": reference,
        }
    if request.get("revision") != revision:
        raise SettingsError("Configuration changed. Reopen this editor to load it.")
    changes = request["changes"]
    if not isinstance(changes, dict) or not changes or changes.keys() - fields - {"api_key"}:
        raise SettingsError("Unsupported model settings.")
    changes = changes.copy()
    wire = getattr(endpoint, "wire", None)
    new_wire = changes.get("wire", wire)
    if changes.get("base_url", endpoint.base_url) != endpoint.base_url or wire != new_wire:
        if (endpoint.api_key.get_secret_value() and "api_key" not in changes) or (
            endpoint.key_env and "key_env" not in changes
        ):
            raise SettingsError("Choose credentials for the new service.")
        if reference and new_wire == "batch":
            raise SettingsError(
                "Review voice references in the configuration file before changing servers."
            )
    if wire == "batch" and new_wire != wire and endpoint.transport == "system":
        changes["transport"] = "aiohttp"
    # Don't expand defaults into the operator's configuration, or copy resolved secrets.
    current = endpoint.model_dump()
    current["api_key"] = endpoint.api_key.get_secret_value()
    changes = {k: v for k, v in changes.items() if current[k] != v or type(current[k]) is not type(v)}
    updated = {**data, role: {**data[role], **changes}}
    try:
        candidate = Config.model_validate(updated)
    except ValidationError:
        if cfg.local_only:
            raise SettingsError("Check the fields. Local-only mode requires loopback URLs.") from None
        if role == "tts" and new_wire == "elevenlabs":
            raise SettingsError("Check the HTTPS base URL, model and ElevenLabs voice ID.") from None
        raise SettingsError("Check the API, URL scheme, model and language settings.") from None
    _validate(candidate, role)
    if changes:
        result = _edit(source, role, changes)
        if yaml.safe_load(result) != updated:
            raise SettingsError("This YAML layout requires editing the configuration file directly.")
        _replace(path, original, result)
    return {"saved": True}


def model_settings() -> Iterator[dict]:
    """Read one bounded edit at a time until the pane closes its private pipe."""
    while raw := sys.stdin.buffer.readline(_LIMIT + 1):
        if len(raw) > _LIMIT:
            yield {"error": "Model settings are too large."}
            return
        try:
            yield settings(json.loads(raw))
        except SettingsError as exc:
            yield {"error": str(exc)}
        except Exception:
            # YAML/parser errors can contain the source line, including an inline secret.
            yield {"error": "Check the configuration file and its permissions."}
        finally:
            del raw
