# Voice turns for request-based speech APIs

The example batch profile uses **Qwen3-ASR-1.7B** for transcription and **Qwen3-TTS-12Hz-1.7B-Base** for speech. Both are external HTTP services. Doppio processes microphone blocks continuously. Two smaller models detect voice onset and turn completion. The same service can alternatively use realtime Qwen APIs as described in [model services](models.md).

## Install and configure

Batch recognition uses [Silero VAD](https://github.com/snakers4/silero-vad) for speech onset and [DoppioTurn v1 mini](https://huggingface.co/bigai-nlco/doppio-turn-detector-v1-mini) for turn completion. Both run on the local CPU. Streaming speech services have their own turn handling and require no worker.

The [public download](https://huggingface.co/bigai-nlco/doppio-turn-detector-v1-mini#installation) needs no Hugging Face account or access request. Run the following from the checkout.

```sh
make setup
make turns
make check-turns
```

`make turns` syncs [the locked environment](../turn/uv.lock) in `turn/.venv`. It downloads the Silero graph, DoppioTurn checkpoint, Python inference package, model card and license into `var/turns/`. The [manifest](../turn/manifest.json) pins the revisions and SHA-256 digests. The files total about 114 MB, including the 112.78 MB checkpoint. The Python environment takes additional space. The offline check uses silence and a generated tone and compares repeated streaming predictions against direct scoring. The worker passes the verified local path to `DoppioTurn.from_checkpoint` and never downloads files at runtime.

For batch ASR, omit `asr.turn_detector` or set it to `doppioturn`. Remove any other detector selection before restarting. When upgrading a standalone app, use the worker from the matching checkout. Its private request format has changed. Older profiles can keep `device` and `turn_language`, which the CPU worker ignores. DoppioTurn uses audio alone. The `language` field still controls the ASR request. Explicit pause and threshold settings remain in effect. To use the new defaults, remove custom settings or follow the [batch example](../config/credentials.example.yaml).

Upgrading leaves old downloads in place. The worker no longer needs `var/turns/base/` or `var/turns/vox/`. If you reclaim their space, first check whether another checkout or build uses them. Keep your voice references and fixtures elsewhere in `var/turns/` intact.

The two HTTP base URLs end in `/v1`. The client adds `/audio/transcriptions` for multipart WAV recognition and `/audio/speech` for JSON synthesis. Set `wire: batch` on each. For an isolated private LAN without TLS, both roles require `allow_private_http: true` and blank key names. This exception is restricted to private IPv4 literals on the two batch speech roles. Credentials are refused over that transport. Speech and synthesized text travel unencrypted. Use an isolated network, HTTPS or an authenticated local tunnel. Keep the preconfigured provider addresses in private YAML. Grant Local Network access to the app when macOS prompts.

Set `asr.detector_root: turn` in a checkout. For a standalone installation, use an absolute path to the prepared checkout’s `turn/` directory. The worker expects `var/turns/` beside that directory. The app ZIP excludes local detectors and reference audio. Leave `local_only` off for LAN or hosted providers.

After configuring both services and speakers, the optional `make probe`, `make speech`, `make speech-fixture` and `make listen` checks can incur charges.

## Timing and interruption

1. The Mac converts microphone audio to 16 kHz mono PCM16. The controller sends 512-sample blocks to Silero, which keeps its recurrent state and 64 samples of context. Three consecutive positive blocks signal speech onset after 96 ms. The eight-block pre-roll preserves the beginning of speech. Noise can still trigger an interruption.
2. Batch ASR defaults to `silence_ms: 200`. The first qualifying block arrives after 224 ms of quiet. Transcription and DoppioTurn scoring start concurrently. The [client](../doppio/providers/detector.py) sends at most the last four seconds of signed PCM16 and the full sample count, including the observed pause. The [worker](../turn/worker.py) runs a bounded DoppioTurn stream on a separate thread so Silero can still detect resumed speech. It reuses encoder work only when the duration advances and all overlapping audio matches the previous request.
3. After a low score, the controller schedules retries in steps of five quiet frames (160 ms). It skips checks when there is still time for another retry and two frames of voice activity detection before the minimum pause expires. With the default 608 ms clause minimum, the first retry starts at 544 ms of quiet. Each retry allows up to two frames (64 ms) from its start for speech to resume, including time already spent scoring. Resumption cancels the candidate, keeps the original audio and invalidates the partial transcript. Late results cannot commit the old candidate.
4. The controller accepts a valid score at or above `end_threshold` (0.8 by default) or a valid prediction once it has received `max_silence_ms` of quiet. Both follow the pause floors below. The last retry and its wait for resumed speech require no quiet samples beyond the first full frame that reaches the maximum (1,312 ms for the 1,300 ms default). Speech that resumes while scoring or transcription is still in progress can still cancel the candidate. The threshold is a controller setting. Calibrate it on representative audio before interpreting interruption rates. DoppioTurn supplies no separate invalid-audio score, so short directions use the same timing rules as other requests.
5. A partial transcript can start intent classification. Only a committed transcript can authorize the next step. Missing assets, invalid predictions, failed requests and continuous speech over 25 seconds stop recognition. Interruption and local stop remain independent of provider responses.

Keep sending PCM during pauses. Only received quiet samples count toward a pause. During an active batch utterance, each complete 32 ms block, including silence, resets a two-second watchdog. If the next block fails to arrive in time, Doppio discards the unfinished utterance, reports a microphone error and pauses. Check the input device and click the microphone to reconnect. The watchdog is off between utterances. If you already canceled the utterance or replaced it with a typed request, Doppio discards the stalled audio and keeps listening.

`prewarm: true` loads the worker and scores silence while sensors stay off. Leave it off for lazy loading. The default ASR `language: auto` omits a language hint on the HTTP request and preserves mixed-script transcripts.

For a short opening (up to 1.4 seconds including pre-roll), `opening_pause_ms` defaults to 704 ms of silence. For all other utterances, the minimum quiet period is 1.5 times the elapsed speech span, capped at `clause_pause_ms` (608 ms by default). The span excludes pre-roll and trailing quiet. A 416 ms correction followed by a half-second pause can continue into a replacement request. Very short utterances can still settle sooner. Both floors include silence already observed while ASR, intent prediction and turn scoring ran. Each is bounded by `max_silence_ms`. Resumed speech cancels the candidate and extends the original segment. Neither floor delays interruption at onset. Set either to zero to disable it. A longer floor can increase end-of-turn latency when the detector is confident early.

## Selective interruption

Selective interruption with parallel prediction is the default. Existing settings in your private `config/credentials.yaml` take precedence. The defaults are shown below.

```yaml
runtime:
  speech_interruption: selective
  interruption_prefetch: true
  interruption_joint: false
```

To cancel work and playback at speech onset, set `runtime.speech_interruption` to `immediate`. This bypasses interruption prediction. Restart the service after changing the configuration.

During an eligible active turn, speech onset immediately blocks new desktop proposals, window changes requested by the assistant and outgoing audio blocks. Planning, text replies and annotations may continue. Audio already delivered to the device can still play. The service normally queues about 400 ms ahead. Native Stop and physical takeover retain their immediate cancellation paths.

During a hold, `runtime.interruption_prefetch` (default `true`) starts the interruption vote and ordinary intent prediction together on a batch candidate or after 85 ms of stable realtime text. Once a prediction starts, subsequent realtime candidates in the same utterance wait 170 ms and then 255 ms. After three starts the service waits for the final transcript. A matching final bypasses any remaining delay. With no usable candidate both decisions start at commit. Resumed speech, changed text or changed task memory discards the preview. Only a matching final can release output. Normal intent is consumed only on handoff, with fresh context and desktop checks. A native confirmation stays on its separate path.

Set `runtime.interruption_prefetch` to `false` to wait for final text and resolve ordinary intent only on handoff. The reasoner reviews uncertain votes on demand. Discarded provider calls can still incur charges.

The experimental `runtime.interruption_joint: true` combines the two text decisions in one request when selective speech and prefetch are both enabled. Each candidate has its own request. An accepted aside can release the hold without resolving an unused intent. A replacement needs a valid interruption vote and intent. A missing or invalid decision cannot authorize a proposal. Typed submissions and native confirmations keep their own paths.

By default the interruption classifier uses a separate text-only request. The decision service receives the utterance, up to 500 characters of task memory and two flags describing work and speech activity. For an active managed task it can also receive the input source and up to 500 characters of the goal. The usual confidence threshold and reasoning fallback apply. This adds a decision request and can add latency and provider cost. The classifier receives no screenshot or raw audio. Ordinary intent prediction can also include window and control context. Partial and discarded predictions may reach the configured model services.

| Decision | Result |
|---|---|
| Listening cue or unrelated background speech | Continue the same turn if its screen evidence and window list stayed valid. Keep the utterance out of task history. |
| Explicit request to silence narration while continuing the same work | Stop synthesis and suppress ordinary narration for the rest of this turn. Native confirmation questions retain their own handling. |
| Current progress or task list during managed work | Show the local task record. Retain the planner and the original request for native checks. |
| Session-wide silence while continuing work | Mute ordinary narration until an explicit change or session reset. |
| Stop, correction, new instruction or ambiguous speech | Cancel the old turn. Send the complete utterance through normal speech intent handling, which distinguishes ending the session from canceling one task. |

Typed input during managed work uses the same controller hold with a 2.5-second deadline. The speech setting applies only to voice. A typed request cannot be classified as background speech. An explicit `/tasks` lookup can read local records directly. A progress or list reply never supplies the request for subsequent desktop input.

A pending native question keeps its own answer path. An outstanding desktop receipt, unsettled effect or clarification prevents a hold. Changed evidence, empty recognition, an unresolved decision or a 45-second hold deadline prevents automatic continuation. A second onset during classification revokes the old turn. No partial transcript, acknowledgement or interruption decision grants approval.

With `runtime.metrics_path` configured, run `.venv/bin/python -m benchmark.voice_monitor var/metrics.jsonl` using your log path. The per-turn summary counts `speech_backchannel`, `speech_background`, `speech_mute`, `speech_progress`, `speech_list`, `speech_silent`, `speech_interrupt`, `speech_hold_stale` and `speech_hold_timeout`. It reports the first hold duration (`speech_hold_ms`, from onset through release or cancellation) and first residual decision duration (`speech_decision_ms`, from final to decision). Compare `speech_prediction_lead_ms` with the started, reused, ready-at-commit and discarded prediction counts. The `speech_review` counter records interruption choices referred to the reasoner. These numeric measurements do not assess classification accuracy.

## Local replay

The [offline replay](../benchmark/README.md#offline-turn-detection) compares the installed worker with an independent reference at the same Silero pauses. It runs in a separate benchmark environment. The [published evaluation](https://huggingface.co/bigai-nlco/doppio-turn-detector-v1-mini#evaluation) uses annotated boundaries and a different timing policy. Neither measures live microphone, ASR or playback latency.

## Voice reference and deployment boundaries

Use [named speaker presets](voice.md) when available. On a server requiring a reference, supply authorized audio and its exact transcript. It goes to the configured server with each phrase. No voice is recorded during setup.

The pinned [DoppioTurn release](https://huggingface.co/bigai-nlco/doppio-turn-detector-v1-mini/blob/ac7340b9a0e523dad767165662514da3ac66dd15/README.md#license) covers the checkpoint and inference code under [Apache 2.0](https://huggingface.co/bigai-nlco/doppio-turn-detector-v1-mini/blob/ac7340b9a0e523dad767165662514da3ac66dd15/LICENSE). The installer saves the license at `var/turns/doppioturn/LICENSE`. See also the [Silero license](https://github.com/snakers4/silero-vad/blob/446da2ad95fc90d67a3b12e12ea3f5410b9b3ec4/LICENSE). Keep the worker, weights and voice references outside the application and ZIP.

## Device startup and verification

The audio graph is created at session start. If Core Audio reports a matched Bluetooth headset for input and output, the app captures its native signal and adapts the converter to the actual tap format. The paired path requires the same device, mutually related devices or a matching Bluetooth address on complementary endpoints. A device name alone is insufficient. All other input routes retain macOS voice processing and a shared graph for echo cancellation.

On a paired headset, Doppio waits for at least three stable input callbacks across 300 ms before creating a separate output graph. A persistent converter maps the provider’s 24 kHz mono PCM16 to the active rate and channel count. If the graph fails to settle in four seconds or the route changes, capture stops. A pending block counts toward the same 12-second ceiling as scheduled audio. Revoking a turn clears both queues, resets converter history and invalidates old completion callbacks. A diagnostic mixer tap measures the signal before the hardware. The [physical check](hardware.md) still needs a listener to establish audibility.

macOS can invalidate a graph during startup. A single recovery is permitted on the same devices. After launch, recovery is limited to the first two seconds before any input or queued playback. A later failure pauses the companion. A callback from a previous graph cannot enqueue samples or change the new avatar. Closing the control pipe gives the service a chance to shut down its detector worker.

The [device guide](hardware.md) separates local microphone and playback measurements from an opt-in human interruption check. The API checks above never open the microphone.
