# Live service configuration

## Locations and precedence

| Launch | YAML | Private keys |
|---|---|---|
| Checkout or app under its `.build/` directory | `config/credentials.yaml` | `.env` in the repository root |
| Installed standalone app | `~/Library/Application Support/Doppio/credentials.yaml` | `.env` in the same Application Support folder |
| Explicit overrides | `DOPPIO_CONFIG` | `DOPPIO_ENV` |

After initial permission setup the standalone app creates the directory and a blank private YAML from the packaged template. Development setup preserves existing configuration. The active path is available from **Settings → Models → Config…**. Restart the app after edits. A Finder launch does not normally inherit exports from an interactive shell, so use files for that workflow.

Each endpoint takes `model`, `base_url`, an optional `api_key` and optional `key_env`. The first nonempty value wins in this order: inline key, process variable, matching entry from the dotenv file. Use one literal `NAME=value` per line. Shell execution and interpolation are disabled. Keep private files readable only by the account running Doppio. Both files are ignored by Git. The release audit checks filenames and archive integrity. Do not add secrets to the examples or source.

```sh
chmod 600 config/credentials.yaml .env
make doctor
make probe
make speech
```

The offline check validates the file and required remote credentials. A configured server may still be offline. The live probe requests a short plan, a decision, ASR readiness and the first audio chunk. In batch mode the ASR probe also posts silence and checks DoppioTurn startup. The speech loopback sends a generated test sentence from TTS to ASR and asks the decision service to judge the transcription. It never opens hardware. Both live commands can incur charges.

## Reasoning

[GPT-6.1 Terra](https://developers.openai.com/api/docs/models/gpt-6.1-terra) uses [streaming Responses](https://developers.openai.com/api/docs/guides/streaming-responses). A root-only base acquires `/v1`. For a path-prefixed proxy supply the full base ending before `/responses`. The request uses text, an optional JPEG or PNG, `store: false`, JSON output, and the configured effort. Only complete successful SSE events produce plans. The client never executes raw generated strings. A schema error aborts the step.

```yaml
reasoning:
  model: gpt-6.1-terra
  base_url: https://your-gateway.example/v1
  key_env: LITELLM_API_KEY
  effort: low
```

The session speed setting can override effort with none, low or medium. High remains available via YAML. The default low setting balances a short plan with deliberation. [LiteLLM Responses support](https://docs.litellm.ai/docs/response_api_native_passthrough) depends on the gateway's upstream configuration.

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

With images off, Terra still sees approved screen evidence. GS1 receives a textual decision snapshot. Direct control selection, label edits and pixel-derived target proposals remain available. Autonomous visual board play, gesture recognition and assisted video scanning require visual decisions.

## Speech

The public template starts with streaming ASR and TTS. For request-based Qwen services, replace both mappings with the commented batch examples. Set each base URL through `/v1`. The client appends the endpoint paths. Configure [speaker presets or reference audio](voice.md) and install [Silero VAD and DoppioTurn](turns.md). Batch HTTP uses `transport: aiohttp` by default. The optional `transport: system` is restricted to keyless local HTTP.

### Alternative streaming APIs

The defaults use user-managed [Qwen3-ASR](https://github.com/QwenLM/Qwen3-ASR) and [Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS) API servers. No inference development is needed on the Mac.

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
- For DashScope, use `wire: dashscope` on each speech role and its regional WSS base ending in `/api-ws/v1`. Use `qwen3-asr-flash-realtime` and `qwen3-tts-flash-realtime` with an available voice such as Cherry and the matching region's keys. The [ASR events](https://www.alibabacloud.com/help/en/model-studio/qwen-asr-realtime-server-events) distinguish provisional text and committed transcripts. The [TTS client events](https://www.alibabacloud.com/help/en/model-studio/qwen-tts-realtime-client-events) support explicitly committed text.

Remote services normally require TLS and a key. HTTP and WS are accepted on literal loopback addresses and localhost. Only speech with `wire: batch` accepts `allow_private_http: true` for unauthenticated HTTP on literal RFC 1918 IPv4 addresses. The client rejects credentials over that connection. Prefer TLS or a local authenticated tunnel. `local_only: true` rejects all non-loopback model destinations, including the default hosted providers. This setting covers model APIs. Websites opened by the user or an approved action have separate networking.
