<p align="center">
  <img src="docs/assets/icon.png" width="84" alt="Doppio">
</p>

<h1 align="center">Doppio</h1>
<p align="center"><strong>A full-duplex desktop agent for macOS</strong></p>
<p align="center">
  English · <a href="README.zh-CN.md">简体中文</a>
</p>
<p align="center">
  <a href="#news">News</a> ·
  <a href="#usage-gallery">Usage gallery</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#configure-the-apis">API setup</a> ·
  <a href="#voice">Voice</a> ·
  <a href="docs/README.md">Docs</a> ·
  <a href="#roadmap">Roadmap</a> ·
  <a href="#contribute">Contribute &amp; WeChat</a>
</p>

<p align="center">
  <a href="https://vimeo.com/1256066666">
    <img src="https://i.vimeocdn.com/filter/overlay?src0=https%3A%2F%2Fi.vimeocdn.com%2Fvideo%2F2238682191-243244fa149332c0323db0ecc7f96d1adefb365990736958445d292998c2f09c-d_1280%3Fregion%3Dus&amp;src1=http%3A%2F%2Ff.vimeocdn.com%2Fp%2Fimages%2Fcrawler_play.png" width="100%" alt="Watch Introducing Doppio on Vimeo"><br>
    <strong>Introducing Doppio</strong>
  </a>
</p>

Doppio listens while it speaks and works in your apps. Ask it to find a control, annotate a window or edit a document. Halfway through a reply, say **Wait, keep the title. Change only the second paragraph.** Doppio stops speaking, keeps your correction and checks the current window before continuing.

## News

**December 21, 2026** · With batch speech recognition, Doppio now uses [DoppioTurn v1 mini](https://huggingface.co/bigai-nlco/doppio-turn-detector-v1-mini) on your Mac to tell when you’ve finished speaking. The [model download](docs/turns.md#install-and-configure) is about 114 MB, including Silero VAD.

## Usage gallery

<table>
  <tr>
    <td align="center" valign="top" width="33%">
      <a href="https://vimeo.com/1256067945">
        <img src="https://i.vimeocdn.com/filter/overlay?src0=https%3A%2F%2Fi.vimeocdn.com%2Fvideo%2F2238684050-708ac09405d181b14e122c7de197730533291e63c5cf1a6094453cd52f33018a-d_640%3Fregion%3Dus&amp;src1=http%3A%2F%2Ff.vimeocdn.com%2Fp%2Fimages%2Fcrawler_play.png" width="100%" alt="Watch the Interruption demo"><br>
        <strong>Interruption</strong> · 0:44
      </a><br>
      Change course mid-reply
    </td>
    <td align="center" valign="top" width="33%">
      <a href="https://vimeo.com/1256067915">
        <img src="https://i.vimeocdn.com/filter/overlay?src0=https%3A%2F%2Fi.vimeocdn.com%2Fvideo%2F2238684013-20dcf8e9295c7bf09b9977c07a5450b23ec7873b8431bc1d6d46f3566671fa6f-d_640%3Fregion%3Dus&amp;src1=http%3A%2F%2Ff.vimeocdn.com%2Fp%2Fimages%2Fcrawler_play.png" width="100%" alt="Watch the 2048 demo"><br>
        <strong>2048</strong> · 0:39
      </a><br>
      Call out the next move
    </td>
    <td align="center" valign="top" width="33%">
      <a href="https://vimeo.com/1256067914">
        <img src="https://i.vimeocdn.com/filter/overlay?src0=https%3A%2F%2Fi.vimeocdn.com%2Fvideo%2F2238684037-0fe7e9fd6f563390e5352114b34783298a614870f5398a4c268e937aa2367881-d_640%3Fregion%3Dus&amp;src1=http%3A%2F%2Ff.vimeocdn.com%2Fp%2Fimages%2Fcrawler_play.png" width="100%" alt="Watch the Gmail demo"><br>
        <strong>Gmail</strong> · 1:18
      </a><br>
      Dictate a draft in Mandarin
    </td>
  </tr>
  <tr>
    <td align="center" valign="top" width="33%">
      <a href="https://vimeo.com/1256067913">
        <img src="https://i.vimeocdn.com/filter/overlay?src0=https%3A%2F%2Fi.vimeocdn.com%2Fvideo%2F2238684021-9a87a38d4b06b99c53881fb274124b5d4e3d3d7e3a123b299410b2a0fe5d1cac-d_640%3Fregion%3Dus&amp;src1=http%3A%2F%2Ff.vimeocdn.com%2Fp%2Fimages%2Fcrawler_play.png" width="100%" alt="Watch the Excalidraw demo"><br>
        <strong>Excalidraw</strong> · 0:45
      </a><br>
      Draw and label a shape
    </td>
    <td align="center" valign="top" width="33%">
      <a href="https://vimeo.com/1256067912">
        <img src="https://i.vimeocdn.com/filter/overlay?src0=https%3A%2F%2Fi.vimeocdn.com%2Fvideo%2F2238684095-71e65a2fa443e815d2c92e3c9ab6860a51a48df68771a70fd69e1da876616f97-d_640%3Fregion%3Dus&amp;src1=http%3A%2F%2Ff.vimeocdn.com%2Fp%2Fimages%2Fcrawler_play.png" width="100%" alt="Watch the Adobe Illustrator demo"><br>
        <strong>Adobe Illustrator</strong> · 1:19
      </a><br>
      Follow on-screen guidance
    </td>
    <td align="center" valign="top" width="33%">
      <a href="https://vimeo.com/1256067951">
        <img src="https://i.vimeocdn.com/filter/overlay?src0=https%3A%2F%2Fi.vimeocdn.com%2Fvideo%2F2238684092-69e60a123a33b5db4a38eb71a733262a1f4163ade5c0ca4df62dfe03cc2695ba-d_640%3Fregion%3Dus&amp;src1=http%3A%2F%2Ff.vimeocdn.com%2Fp%2Fimages%2Fcrawler_play.png" width="100%" alt="Watch the Adobe Premiere Pro demo"><br>
        <strong>Adobe Premiere Pro</strong> · 1:01
      </a><br>
      Control the timeline by voice
    </td>
  </tr>
</table>

## How it works

The **Swift app** handles capture, playback, overlays and desktop input. The **portable Python controller** calls four independent APIs for decisions, reasoning, transcription and speech synthesis. The two processes exchange typed messages over private pipes.

See the [architecture](docs/architecture.md) and [session protocol](docs/protocol.md).

| During a turn | What happens |
|---|---|
| Observe | ScreenCaptureKit requests up to 20 frames per second. While the controller acknowledges one frame, the Mac keeps only the newest waiting frame. |
| Decide | Jev can select a visible control directly. The [desktop controller](docs/backend.md#decision-recovery) gives it up to 1.4 seconds for text or 2.5 seconds with an image. Terra resolves uncertain choices and plans multi-step work. |
| Act | The Mac checks the window, target and permissions before input. For exact formatting it verifies the selected range before applying a style. For a requested result the controller checks fresh evidence across steps. A request for one click stops after that click. |
| Interrupt | Speech recognition continues during playback. A new utterance cancels pending work and queued audio. The controller ignores late results from the interrupted turn. |

## Quick start

**Start with the keyboard.** You need macOS 14+ and access to the reasoning and decision APIs. For a source build, install Xcode 16+ and [uv](https://docs.astral.sh/uv/getting-started/installation/).

```sh
git clone https://github.com/bigai-nlco/Doppio.git
cd Doppio
make setup
open -e .env config/credentials.yaml
```

`make setup` installs the locked Python dependencies and creates both private files if missing. It preserves existing settings.

<details>
<summary><strong>Already have the Mac ZIP?</strong> Use the bundled Python service</summary>

Move Doppio to Applications, open it and complete the permission step below. In **Settings → Models**, choose **Edit…** for Decision, Reasoning, Speech recognition and Speech synthesis. Enter the provider, model ID, base URL and authentication for each service you use. **Save & Apply** reloads the service and leaves the session paused. The app includes its Python runtime. You can enter keys directly without creating a `.env` file. Inline keys are stored in plaintext in your private [configuration file](docs/models.md#settings--models). The terminal commands below are for source checkouts. [Installation and signing](docs/deployment.md)

</details>

### Configure the APIs

Fill in these two lines in your private `.env` file at the repository root. Leave [`.env.example`](.env.example) unchanged.

```dotenv
DOPPIO_REASONING_KEY=
DOPPIO_DECISION_KEY=
```

In `config/credentials.yaml`, check these two sections against your provider’s model IDs and base URLs. Keep the other sections from the [full template](config/credentials.example.yaml), including `asr` and `tts` even when using only the keyboard.

```yaml
reasoning:
  model: gpt-6.1-terra
  base_url: https://api.openai.com/v1
  key_env: DOPPIO_REASONING_KEY
  effort: low

decision:
  model: jev-1.14.0
  base_url: https://api.typesafe.ai/v1
  key_env: DOPPIO_DECISION_KEY
  images: true
```

`key_env` names the variable in `.env`. Doppio appends `/responses` for Terra and `/systemone` for direct Jev requests. Give it the API base through `/v1`. Restart after configuration changes.

<details>
<summary>Use a gateway, OpenRouter or a local GS1 decision server</summary>

- **Reasoning gateway**: Set `reasoning.base_url` to the HTTPS base including any path prefix. Use the model alias and key for that gateway. It must support streaming Responses.
- **OpenRouter**: Set `decision.base_url` to `https://openrouter.ai/api/v1`, `model` to `typesafe/jev-1.14` and `key_env` to `OPENROUTER_API_KEY`. Add that key to `.env`. Doppio uses the `/decisions` route on this host.
- **Local GS1**: For a compatible text-only server, replace the whole `decision` block. Adjust the port and model alias to your server. Terra can still receive screen images.

```yaml
decision:
  model: GS1
  base_url: http://127.0.0.1:8010/v1
  images: false
```

Use `DOPPIO_CONFIG` and `DOPPIO_ENV` to override file locations. See [model services and authentication](docs/models.md).

</details>

### Run your first command

```sh
make doctor && make run
```

`make doctor` checks configuration offline. `make run` builds the Mac app on first use. Allow **Accessibility** and **Screen & System Audio Recording** in macOS. Setup closes automatically when both are available. Authenticate only in macOS if prompted. Turn off **Settings → General → Speak** if you have no speech service.

<p align="center">
  <img src="docs/assets/idle.png" width="252" alt="Type a command or turn on the microphone">
  <img src="docs/assets/voice.png" width="252" alt="Listening while sharing a Preview window">
  <img src="docs/assets/compact.png" width="138" alt="Compact companion">
</p>

Type **Open Calculator** and press Return. Then try **Circle the clear button.** Doppio asks for missing details. With control enabled, verified requests can replace content, send messages or change account settings without a second prompt. Only purchases, payments and administrator-level system changes require [typed or spoken confirmation](docs/safety.md#confirming-consequential-actions). For guidance only, turn off **Settings → Desktop → Run routine actions**.

An explicit request for one press ends after that press. For a requested result, Doppio can inspect a dialog and review the next step. If the view changes during verification, Doppio can check the result once more without repeating the action. In supported focused editors, it can select a unique visible passage from your instruction and check its formatting. A visible formatting toggle can help when the editor omits style attributes. If the range or style is still unclear, Doppio stops.

If window capture starts but no frame arrives within four seconds, Doppio pauses. Your draft stays in the bar. Check [window sharing](docs/windows.md) and submit again when ready.

> [!IMPORTANT]
> Sharing starts automatically after setup. Check the window badge before entering a request. A clear Finder desktop can include desktop icons. Screen content and instructions may reach your providers and incur charges. The microphone starts off. Choose **Pause Doppio** to stop sharing and listening, or press **Escape twice** to end the session. [Privacy and controls](docs/safety.md)

## Voice

Doppio follows the Mac’s input and output devices. The microphone stays off until you enable it. New installations use **Qwen3 · SGLang-Omni** for streaming speech. You can also choose [other streaming APIs](docs/models.md#alternative-streaming-apis) independently for recognition and synthesis.

### Self-host streaming speech

On your own Linux GPU host, [install SGLang-Omni from source](docs/sglang.md) and activate its environment. From the Doppio checkout, run

```sh
python scripts/serve_speech.py --sglang-dir /path/to/sglang-omni
```

The launcher starts Qwen3-ASR with realtime transcription and Qwen3-TTS CustomVoice with a built-in voice. In **Settings → Models**, select **Qwen3 · SGLang-Omni** and **No key** for both local services. Use `ws://127.0.0.1:8000/v1` for ASR and `http://127.0.0.1:8001/v1` for TTS. For a separate GPU host, [forward both ports over SSH](docs/sglang.md#connect-the-mac). Keep the default loopback binding unless you have secured the network.

Use `--host`, `--asr-port` and `--tts-port` to change the listeners. The optional `--reference-wav` flag switches TTS to the [Base model with an authorized voice sample](docs/sglang.md#optional-voice-reference). Streaming ASR uses server-side speech detection. Only batch ASR needs the [local turn detector](docs/turns.md).

<details>
<summary><strong>Configure Qwen3-ASR and Qwen3-TTS over HTTP</strong></summary>

Replace the `asr` and `tts` sections with the following example for two services running on your Mac. Substitute your actual model IDs and base URLs. Doppio appends `/audio/transcriptions` and `/audio/speech`. For authenticated remote services, use HTTPS and set `key_env` in each block to `DOPPIO_ASR_KEY` or `DOPPIO_TTS_KEY` respectively. Put the keys in `.env`.

```yaml
asr:
  model: Qwen/Qwen3-ASR-1.7B
  base_url: http://127.0.0.1:8000/v1
  wire: batch
  detector_root: turn
  turn_detector: doppioturn
  language: auto
  silence_ms: 200
  prewarm: true

tts:
  model: Qwen/Qwen3-TTS-12Hz-1.7B-Base
  base_url: http://127.0.0.1:8001/v1
  wire: batch
  voice: Katerina
  mandarin_voice: Cherry
  language: auto
```

The server must provide the named speakers. Change them to match your deployment or use [authorized reference audio](docs/voice.md). The [worker setup](docs/turns.md) downloads and verifies about 114 MB of model files in addition to the Python dependencies. No Hugging Face account is needed.

```sh
make turns
make check-turns
make probe
```

`make probe` makes live requests to all four services. For the standalone app, use an absolute path to the prepared `turn/` directory in `detector_root`. [Batch setup](docs/turns.md) · [Device checks](docs/hardware.md)

</details>

Restart Doppio, enable **Speak** and click the microphone. Try **Show your replies as captions.** While it speaks, say **Move them to the top left and make them larger.**

## Roadmap

- [ ] Reduce the delay from the end of speech to the first visible action.
- [ ] Improve recovery when a page changes, a window moves or an editor changes focus.
- [ ] Test interruptions across more audio devices, languages and noisy rooms.
- [ ] Publish reproducible latency measurements and a complete OSWorld 2.1 evaluation.
- [ ] Distribute signed, notarized macOS builds with a verified upgrade path.
- [ ] Bring the desktop host to additional platforms using the same controller.

## Contribute

We welcome contributions to window targeting, interruption testing, app integrations and latency measurement.

Start with the [developer guide](AGENTS.md). Run `make test-core` for Python and JavaScript or `make test-mac` for Swift. Use `make test-interaction` for offline controller and native input regressions. It builds a separate test executable and leaves the signed app untouched. See [testing with a pinned app](docs/deployment.md#permission-identity-during-development). For a bug report, include the app version, a reproducible step and what you expected to see. Leave out keys, private screenshots and conversation logs.

[Python controller](docs/backend.md) · [Mac companion](docs/interface.md) · [App integrations](docs/adapters/README.md) · [Benchmarks](benchmark/README.md) · [Create an avatar](skills/create-avatar/SKILL.md)

<p align="center">
  <strong>Join the Doppio WeChat group</strong><br>
  Scan to discuss a contribution or find someone to test a change with.<br>
  <a href="assets/wechat-group.jpg"><img src="assets/wechat-group.jpg" width="300" alt="Scan with WeChat to join the Doppio group"></a>
</p>

## License

Doppio is available under the [MIT License](LICENSE). See the [Freefall notice](mac/Resources/Freefall-LICENSE.txt) for the adapted code. The pinned [DoppioTurn checkpoint and inference code](docs/turns.md#voice-reference-and-deployment-boundaries) are licensed under Apache 2.0.
