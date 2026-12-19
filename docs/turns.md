# Voice turns for request-based speech APIs

The example batch profile uses **Qwen3-ASR-1.7B** for transcription and **Qwen3-TTS-12Hz-1.7B-Base** for speech. Both are external HTTP services. Doppio processes microphone blocks continuously. Two smaller models determine when to interrupt and when to submit a completed instruction. The same service can alternatively use realtime Qwen APIs as described in [model services](models.md).

## Install and configure

```sh
make setup
make turns
make check-turns
# Configure both batch endpoints and speakers before these billable checks
make probe
make speech
make speech-fixture
make listen
```

The first installation needs about 1.6 GB of detector assets plus runtime packages. [The installer](../turn/install.py) verifies each downloaded artifact against [pinned revisions and hashes](../turn/manifest.json). `turn/.venv` is separate from the controller. The worker loads its speech models offline from `var/turns/`. It uses Apple Metal on supported Macs, CUDA when available or CPU on a CPU host. See the final commented example in [credentials.example.yaml](../config/credentials.example.yaml). Use a trusted checkout for this helper.

The two HTTP base URLs end in `/v1`. The client adds `/audio/transcriptions` for multipart WAV recognition and `/audio/speech` for JSON synthesis. Set `wire: batch` on each. For an isolated private LAN without TLS, both roles require `allow_private_http: true` and blank key names. This exception is restricted to private IPv4 literals on the two batch speech roles. Credentials are refused over that transport. Speech and synthesized text travel unencrypted. Use an isolated network, HTTPS or an authenticated local tunnel. Keep the preconfigured provider addresses in private YAML. Grant Local Network access to the app when macOS prompts.

Set `asr.detector_root: turn` in a checkout. For a standalone installation, use an absolute path to the prepared checkout’s `turn/` directory. The worker expects `var/turns/` beside that directory. The app ZIP excludes local detectors and reference audio. Leave `local_only` off for LAN or hosted providers.

## Timing and interruption

1. The Mac audio engine converts microphone input to 16 kHz PCM16 mono. The portable controller reframes callbacks into 512-sample blocks. A separate worker maintains Silero's recurrent state and 64 samples of context. Three consecutive voice-positive blocks initiate interruption after 96 ms of evidence. The eight-block buffer includes those blocks, preserving the start of the word. This filters shorter impulses. Louder or longer noise can still interrupt a turn before VoxTurn rejects it.
2. The example profile starts a speculative HTTP transcription and an independent VoxTurn decision at 128 ms of apparent quiet. VoxTurn hears the most recent eight seconds, checks for invalid audio and estimates turn completion. Its model sits on a dedicated executor so Silero keeps running during a decision. The partial ASR result can prefetch Jev intent. No speculative result can authorize an action.
3. If speech resumes, the controller cancels the candidate and ignores its late results. It retains the original audio and extends the same utterance. At sustained silence, recheck roughly every 160 ms of additional audio. Commit when completion probability reaches 0.8 or the current silence reaches 1300 ms with a valid model result. Invalid probability at or above 0.7 discards the candidate. A missing detector, timeout, failed request or utterance above 25 seconds stops the recognition path. No synthetic transcript replaces failure.
4. New speech revokes work and playback immediately after recognition of the onset. Explicit local stop and physical takeover remain independent of detector and provider availability. Pauses, background conversation, speaker overlap and acoustic echoes need live hardware evaluation.
5. Once a reply passes model selection, the service divides it at punctuation or a bounded phrase length. It requests one complete 24 kHz mono WAV at a time and prefetches the next phrase while feeding cancellable blocks of up to 80 ms to the player. The controller targets roughly 400 ms of queued playback. The first phrase must be rendered by the server before playback can start. Longer utterances can have audible gaps.

`prewarm: true` begins loading VoxTurn on service startup while leaving all sensors off. This reserves model memory until the service exits. Set it false for a lazy first load. Use `turn_language: en` or `zh` for VoxTurn question phrasing. Independently, the batch ASR setting `language: auto` (the default) omits a language hint. Doppio passes the text returned by Qwen through unchanged, including mixed-script names and translated phrases. A language hint is optional for installations that explicitly need one.

For a short opening (up to 1.4 seconds including pre-roll), `opening_pause_ms` defaults to 704 ms of silence. For all other utterances, the minimum quiet period is 1.5 times the elapsed speech span, capped at `clause_pause_ms` (608 ms by default). The span excludes pre-roll and trailing quiet. A 416 ms correction followed by a half-second pause can continue into a replacement request. Very short utterances can still settle sooner. Both floors include silence already observed while ASR, intent prediction and turn scoring ran. Each is bounded by `max_silence_ms`. Resumed speech cancels the candidate and extends the original segment. Neither floor delays interruption at onset. Set either to zero to disable it. A longer floor can increase end-of-turn latency when the detector is confident early.

Keep sending PCM during pauses. Only received quiet samples count toward a pause. During an active batch utterance, each complete 32 ms block, including silence, resets a two-second watchdog. If the next block fails to arrive in time, Doppio discards the unfinished utterance, reports a microphone error and pauses. Check the input device and click the microphone to reconnect. The watchdog is off between utterances. If you already canceled the utterance or replaced it with a typed request, Doppio discards the stalled audio and keeps listening.

## Voice reference and deployment boundaries

Use [named speaker presets](voice.md) when available. On a server requiring a reference, supply authorized audio and its exact transcript. It goes to the configured server with each phrase. No voice is recorded during setup.

[Silero VAD](https://github.com/snakers4/silero-vad) supplies the recurrent model. [VoxTurn v1 by Yang Xiao](https://huggingface.co/AustinXiao/voxturn) uses an auxiliary [Qwen3-ASR-0.6B backbone](https://huggingface.co/Qwen/Qwen3-ASR-0.6B-hf) only for boundary scoring. It does not replace transcription. The [upstream notice](https://huggingface.co/AustinXiao/voxturn/blob/main/NOTICE) specifies CC BY-NC 4.0 for VoxTurn code and weights. The installer preserves the notice and license locally. This project uses VoxTurn for noncommercial evaluation.

## Device startup and verification

The audio graph is created at session start. If Core Audio reports a matched Bluetooth headset for input and output, the app captures its native signal and adapts the converter to the actual tap format. The paired path requires the same device, mutually related devices or a matching Bluetooth address on complementary endpoints. A device name alone is insufficient. All other input routes retain macOS voice processing and a shared graph for echo cancellation.

On a paired headset, Doppio waits for at least three stable input callbacks across 300 ms before creating a separate output graph. A persistent converter maps the provider’s 24 kHz mono PCM16 to the active rate and channel count. If the graph fails to settle in four seconds or the route changes, capture stops. A pending block counts toward the same 12-second ceiling as scheduled audio. Revoking a turn clears both queues, resets converter history and invalidates old completion callbacks. A diagnostic mixer tap measures the signal before the hardware. The [physical check](hardware.md) still needs a listener to establish audibility.

macOS can invalidate a graph during startup. A single recovery is permitted on the same devices. After launch, recovery is limited to the first two seconds before any input or queued playback. A later failure pauses the companion. A callback from a previous graph cannot enqueue samples or change the new avatar. Closing the control pipe gives the service a chance to shut down its detector worker.

The [device guide](hardware.md) separates local microphone and playback measurements from an opt-in human interruption check. The API checks above never open the microphone.
