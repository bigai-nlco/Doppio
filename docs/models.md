# Live service configuration

## Locations and precedence

| Launch | YAML | Private keys |
|---|---|---|
| Checkout or app under its `.build/` directory | `config/credentials.yaml` | `.env` in the repository root |
| Installed standalone app | `~/Library/Application Support/Doppio/credentials.yaml` | `.env` in the same Application Support folder |
| Explicit overrides | `DOPPIO_CONFIG` | `DOPPIO_ENV` |

After initial permission setup the standalone app creates the directory and a private YAML from the packaged template. Development setup preserves existing configuration. A Finder launch does not normally inherit exports from an interactive shell, so use files for that workflow.

## Settings → Models

Choose **Edit…** beside Reasoning, Decision, Speech recognition (ASR) or Speech synthesis (TTS). Enter the model ID and API base URL. Each speech provider has its own editable defaults. You can use a different provider for each role. The decision service has an image opt-in. The reasoning effort applies when **Model speed** is set to **From config**.

Choose **Enter API key** to save a key in plaintext in the private YAML, **Environment variable** to reference a name in the process environment or `.env`, or **No key** for an unauthenticated local service. **Keep saved API key** leaves the existing secret in place without displaying it. Changing the address or provider clears the credential choice. Enter the intended credentials for the new service. Saving replaces the previous settings for that role. The first settings read allows up to 45 seconds for helper startup and macOS validation. The panel reuses that helper and limits subsequent reads and saves to 15 seconds.

**Save & Apply** validates the file offline, ends the current session and reloads the model service. Doppio stays paused. Resume or submit a new request when ready. Use the microphone button to opt back into speech. A missing environment key appears as **Key needed**. A successful save does not check provider access, model availability or the voice ID against a live account.

Use **Config…** to reveal the active file for advanced options, including local-only policy, batch turn detection and voice references. If the file changed while editing, reopen the editor. Review authorized references in the file before switching their batch server. Relaunch after manual file edits.

Each endpoint takes `model`, `base_url`, an optional `api_key` and optional `key_env`. The first nonempty value wins in this order: inline key, process variable, matching entry from the dotenv file. Use one literal `NAME=value` per line. Shell execution and interpolation are disabled. Keep private files readable only by the account running Doppio. Both files are ignored by Git. The release audit checks filenames and archive integrity. Do not add secrets to the examples or source.

```sh
chmod 600 config/credentials.yaml .env
make doctor
make probe
make speech
```

The offline check validates the file and required remote credentials. A configured server may still be offline. The live probe requests a short plan, a decision, ASR readiness and the first audio chunk. In batch mode the ASR probe also posts silence and checks DoppioTurn startup. The speech loopback sends a generated test sentence from TTS to ASR and asks the decision service to judge the transcription. It never opens hardware. Both live commands can incur charges.

## Reasoning

New profiles use `deepseek/deepseek-v4.1-flash-1214` through OpenRouter with effort set to `none`. Supply `OPENROUTER_API_KEY` through the private environment file. Existing installations keep their configured provider and credentials. To switch an existing profile, update the reasoning role in Settings and select **From config** for model speed.

The reasoning adapter uses streaming Responses. For OpenRouter it requests a compact JSON schema for decisions, read-only answers and the operations currently available to the desktop planner. A root-only base acquires `/v1`. For a path-prefixed proxy supply the full base ending before `/responses`. The request uses text, an optional JPEG or PNG, `store: false`, JSON output, and the configured effort. Only complete successful SSE events produce plans. The client never executes raw generated strings. A schema error aborts the step.

```yaml
reasoning:
  model: deepseek/deepseek-v4.1-flash-1214
  base_url: https://openrouter.ai/api/v1
  key_env: OPENROUTER_API_KEY
  effort: none
```

The session speed setting can override effort with none, low or medium. The reasoning editor and YAML also offer high. [LiteLLM Responses support](https://docs.litellm.ai/docs/response_api_native_passthrough) depends on the gateway's upstream configuration.

## Decisions

All four clients connect directly to their configured base URLs. The client ignores shell proxy settings and refuses redirects. If a provider is unreachable, check that role’s base URL and access in the selected configuration. The app starts no relay and never retries through another provider.

The base provider deadlines are four seconds for text and 12 seconds for images. To keep desktop turns responsive, [the desktop gateway](backend.md#decision-recovery) caps the initial attempt at 1.4 and 2.5 seconds respectively. The configured reasoner resolves outstanding choices. An uncertain optional route on an admitted command goes directly to full planning. A single pointer uses a separate [magnified inspection](guidance.md) before review.

The direct [TypeSafe Jev 1.14](https://docs.typesafe.ai/models) ID is `jev-1.14.0` on `POST /v1/systemone`. [OpenRouter Decisions](https://openrouter.ai/typesafe/jev-1.14) accepts `typesafe/jev-1.14` on `/api/v1/decisions`. Only the OpenRouter hostname activates that mapping. Both clients require the full Choice distribution. Unknown IDs, missing probabilities, ties, nonfinite values, wrong sums and a top probability below the configured gate are rejected. The default 0.82 is an initial engineering value, not a calibrated safety guarantee.

```yaml
decision:
  model: typesafe/jev-1.14
  base_url: https://openrouter.ai/api/v1
  key_env: OPENROUTER_API_KEY
  images: true
```

Images use unique asset references and the [TypeSafe image opt-in](https://docs.typesafe.ai/images). The transport converts frames smaller than 280 pixels or larger than 1568 pixels while retaining fractional coordinates. Extreme aspect ratios can be distorted. Benchmark those separately.

To use a [GS1 server](https://github.com/bigai-nlco/GS1/blob/main/docs/api.md), replace the entire decision mapping. Ensure the alias matches the deployed server and remove hosted key names. This changes only the decision service. Recalibrate it on representative decisions.

```yaml
decision:
  model: GS1
  base_url: http://127.0.0.1:8000/v1
  images: false
```

With decision images off, the configured reasoner still sees approved screen evidence. GS1 receives a textual decision snapshot. Direct control selection, label edits and pixel-derived target proposals remain available. Autonomous visual board play, gesture recognition and assisted video scanning require visual decisions.

## Speech

The public template starts with streaming ASR and TTS. For a request-based Qwen service, select **Qwen3 · Batch** for that role or use the commented batch example. Set its base URL through `/v1`. The client appends the endpoint path. Batch TTS uses [speaker presets or reference audio](voice.md). Batch ASR requires [Silero VAD and DoppioTurn](turns.md). Batch HTTP uses `transport: aiohttp` by default. The optional `transport: system` is restricted to keyless local HTTP.

### SGLang-Omni

The [self-hosting guide](sglang.md) covers the default Qwen3 servers. Select `wire: sglang` independently for ASR and TTS. For ASR use `ws://127.0.0.1:8000/v1`, for TTS use `http://127.0.0.1:8001/v1`. Use secure URLs with credentials for hosted services. Existing configurations keep their selected provider.

Speech recognition uses the model loaded on the server. The language hint defaults to `en` in the template. Select `zh` for Mandarin or `auto` to omit the hint. **End pause** (`silence_ms`, 300 ms) controls server-side end detection. Longer pauses can avoid splitting a multi-clause request. **Partial interval** (`decode_interval_ms`, 600 ms) controls how often the server revises a transcript. Shorter intervals increase server load. A partial can be replaced or withdrawn. Only the final transcript submits a request.

Speech synthesis requests 24 kHz mono PCM16 at `/audio/speech`. The default CustomVoice speaker is `default`. Leave the Mandarin override blank to keep the same speaker. The client splits long replies into phrases and closes outstanding audio requests on cancellation.

### Alternative streaming APIs

#### ElevenLabs

Choose **ElevenLabs** in either speech editor. Use an ElevenLabs voice ID for TTS. The equivalent [template](../config/credentials.example.yaml) example uses the same environment variable for both roles. Separate keys also work.

- [Scribe Realtime](https://elevenlabs.io/docs/api-reference/speech-to-text/v-1-speech-to-text-realtime) uses `wire: elevenlabs`, a WSS base and a realtime model such as `scribe_v2_realtime`. The local energy threshold starts each WebSocket utterance with pre-roll. Doppio sends 16 kHz mono PCM16 and commits after the configured silence or 25 seconds. Only the committed transcript submits a request. Set `language` to `auto` or a supported language code.
- [Stream speech](https://elevenlabs.io/docs/api-reference/text-to-speech/stream) uses an HTTPS base, a speech model such as `eleven_multilingual_v2` and a single `voice` ID. Doppio requests `pcm_24000` and plays it as it arrives. Qwen speaker overrides, seeds and reference audio are never sent to this API.

The client sends the key in the `xi-api-key` header. Both services use a base ending in `/v1`. Neither requires the local batch worker. Check your provider's retention settings before sharing audio or text.

#### Qwen3 streaming APIs

For vLLM, use these settings with your [Qwen3-ASR](https://github.com/QwenLM/Qwen3-ASR) and [Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS) servers.

```yaml
asr:
  model: Qwen/Qwen3-ASR-1.7B
  base_url: ws://127.0.0.1:8001/v1
  wire: vllm
  key_env: DOPPIO_ASR_KEY
  silence_ms: 300
  rms: 0.016
tts:
  model: Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice
  base_url: http://127.0.0.1:8091/v1
  wire: vllm
  key_env: DOPPIO_TTS_KEY
  voice: Vivian
```

- [vLLM Realtime](https://docs.vllm.ai/en/latest/serving/online_serving/speech_to_text/) receives `/realtime` WebSocket messages, initial session setup, start commit, 16 kHz PCM16 mono appends and a final commit. The controller keeps roughly 150 ms of pre-roll and closes an utterance after configured silence or 25 seconds. Validate the installed server's handling of consecutive utterances.
- [vLLM-Omni](https://docs.vllm.ai/projects/vllm-omni/en/latest/user_guide/examples/online_serving/text_to_speech/) receives `POST /audio/speech` with streaming raw PCM enabled. Expect 24 kHz mono signed little-endian 16-bit samples. WAV or compressed responses require a provider-side format change.
- For DashScope, use `wire: dashscope` on the desired speech role and its regional WSS base ending in `/api-ws/v1`. Use `qwen3-asr-flash-realtime` or `qwen3-tts-flash-realtime` with an available voice such as Cherry and the matching region's keys. [ASR session settings](https://www.alibabacloud.com/help/en/model-studio/qwen-asr-realtime-client-events) accept a language code or automatic detection. The client enforces the 200 ms minimum server silence interval without changing local batch tuning. The [TTS session](https://www.alibabacloud.com/help/en/model-studio/qwen-tts-realtime-client-events) uses the selected language and explicitly committed text.

Remote services normally require TLS and a key. HTTP and WS are accepted on literal loopback addresses and localhost. On an isolated LAN, `allow_private_http: true` permits keyless batch HTTP or SGLang-Omni HTTP and WS on literal RFC 1918 IPv4 addresses. Audio travels unencrypted. Changing providers or addresses in the editor clears this opt-in. Prefer TLS or an authenticated tunnel. `local_only: true` rejects all non-loopback model destinations, including the default hosted providers. This setting covers model APIs. Websites opened by the user or an approved action have separate networking.
