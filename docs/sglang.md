# Run your own streaming speech services

The [launcher](../scripts/serve_speech.py) runs two SGLang-Omni processes on a GPU host that you manage. Doppio for Mac includes the API clients and controller. Inference runs on the server. You can also use an existing compatible service by entering its API address in [Settings → Models](models.md#settings--models).

## Install on the GPU host

Use a Linux host with an NVIDIA GPU and compatible drivers. Follow the [SGLang-Omni installation guide](https://github.com/sgl-project/sglang-omni/blob/main/docs/get_started/installation.md) for your CUDA version, and install the system SoX and FFmpeg tools. Select a checkout that includes the [Qwen3-ASR realtime endpoint](https://github.com/sgl-project/sglang-omni/blob/main/docs/cookbook/qwen3_asr.md#realtime-transcription-websocket) and [Qwen3-TTS configurations](https://github.com/sgl-project/sglang-omni/blob/main/docs/cookbook/qwen3_tts.md). An older batch-only ASR server cannot accept this WebSocket protocol.

With Doppio and SGLang-Omni in sibling directories, install the GPU dependencies in a dedicated environment.

```sh
git clone https://github.com/sgl-project/sglang-omni.git
cd sglang-omni
uv venv .venv --python 3.12
source .venv/bin/activate
uv pip install --prerelease=allow -e . 'aiohttp>=3.12,<4'
uv pip install --no-deps sox einops qwen-tts==0.1.1
sgl-omni serve --help
python ../Doppio/scripts/serve_speech.py --sglang-dir .
```

The first start can download checkpoints and compile GPU kernels. The launcher checks the recognition WebSocket handshake and synthesis health endpoint before printing each service address. Leave it running. Control-C stops the associated workers. It does not install a system service or restart existing servers.

| Role | Model ID | Default client base |
|---|---|---|
| ASR | `Qwen/Qwen3-ASR-1.7B` | `ws://127.0.0.1:8000/v1` |
| TTS | `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice` | `http://127.0.0.1:8001/v1` |

Use `--dry-run` to inspect the commands without starting a worker. If both checkpoints do not fit on one GPU, use `--asr-gpu 0 --tts-gpu 1` or run `--only asr` and `--only tts` on different hosts. An optional `--asr-config PATH` selects a compatible ASR pipeline YAML. Change the listening address and ports with `--host`, `--asr-port` and `--tts-port`. Use a literal IPv4 address or `localhost`. The listeners have no authentication or TLS. Keep them on loopback unless you have independently restricted access.

To reuse downloaded checkpoints, pass `--asr-model-path` or `--tts-model-path` with the corresponding local directory. The API model IDs stay the same. Match the TTS checkpoint to the selected voice mode.

## Connect the Mac

On the Mac, forward the two ports if the services run on another machine. Substitute your SSH destination.

```sh
ssh -N -o ExitOnForwardFailure=yes \
  -L 127.0.0.1:8000:127.0.0.1:8000 \
  -L 127.0.0.1:8001:127.0.0.1:8001 user@gpu-host
```

In **Settings → Models**, edit both speech roles. Choose **Qwen3 · SGLang-Omni**, the local addresses above and **No key**. Leave the speaker at `default` and the Mandarin override blank. Choose the recognition language or server default. A longer end pause can help if natural pauses break up instructions. Choose **Save & Apply** and resume when ready. The microphone remains opt-in.

From a configured source checkout, `make probe` checks all four APIs and `make speech` sends generated speech through the recognition service. These can incur charges. A successful HTTP health check alone cannot establish realtime support. If the WebSocket is refused, verify the ASR worker was started with `--enable-realtime` and that a reverse proxy forwards WebSocket upgrades to `/v1/realtime`.

## Optional voice reference

Use only audio you have permission to use. Run the following in the active SGLang-Omni environment.

```sh
python ../Doppio/scripts/serve_speech.py --sglang-dir . \
  --reference-wav /private/voice.wav --reference-text-file /private/voice.txt
```

The transcript file is optional. Supply a short PCM WAV up to 30 seconds and 8 MB. Change the Mac's TTS model ID to `Qwen/Qwen3-TTS-12Hz-1.7B-Base`. The [Base API](https://github.com/sgl-project/sglang-omni/blob/main/docs/basic_usage/tts.md#qwen3-tts-base-voice-cloning) takes a reference with each synthesis request. The launcher runs a fixed-reference adapter on the TTS port and a private worker on a separate loopback port. The adapter accepts streaming PCM speech requests, supplies the local reference to the worker and forwards audio as it arrives. It ignores caller-supplied references. Keep the files private and limit access to the service, since callers can synthesize speech in that voice.
