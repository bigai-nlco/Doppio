# SkyDive-Arena D1 and D2

Run one Chinese, advanced, single round with the agent role and official seed `live-01`. Each invocation starts a disposable headless Chrome profile and one source-tree Doppio session. The default check uses local test doubles. Only `--live` uses configured providers.

This path works on Windows without the macOS app. It uses Python, the Doppio service and an isolated browser tab. The service identifies Chrome as `com.google.Chrome` on the wire. The adapter never uses macOS Accessibility or controls an existing desktop window.

| Game | Level | Official result details |
| --- | --- | --- |
| `d1` · Courier | 4 | Correct deliveries, sorted parcels, changes |
| `d2` · Festival | 3 | Constraints met, artists placed, poster mistakes, lights, timeout |

## Prepare

Use the repository root, Python 3.13, [the standard setup](../../CONTRIBUTING.md#set-up-a-checkout) and an installed Google Chrome. The optional Playwright package stays under ignored `var/`. The [setup script](../../scripts/skydive-arena-setup.py) downloads [MiniSkydive at ea82529](https://github.com/MiG-NJU/MiniSkydive/tree/ea8252910bd03098c0fe0563aabea74e0f2f65fd/skydive-arena), checks the ZIP SHA-256 and installs only its Arena directory in `var/skydive-arena/`. It verifies a previous installation without overwriting it. Use `--archive PATH` for an existing copy of the same [GitHub ZIP](https://codeload.github.com/MiG-NJU/MiniSkydive/zip/ea8252910bd03098c0fe0563aabea74e0f2f65fd). Keep assets and exports out of Git.

On macOS or Linux, after `make setup`, run

```sh
source .venv/bin/activate
uv pip install --python .venv/bin/python --target var/browser-lab playwright==1.56.0
export PYTHONPATH="$PWD/var/browser-lab"
python scripts/skydive-arena-setup.py
```

On Windows, run these commands in PowerShell from the repository root. The offline check needs no credentials.

```powershell
uv sync --frozen --python 3.13
uv pip install --python .venv\Scripts\python.exe --target var/browser-lab playwright==1.56.0
$env:PYTHONPATH = (Resolve-Path var/browser-lab).Path
$env:PYTHONUTF8 = "1"
.\.venv\Scripts\python.exe scripts/skydive-arena-setup.py
```

## Check the integration offline

Use the same shell. On Windows replace `python` below with `.\.venv\Scripts\python.exe`. Run one command at a time.

```sh
python -m unittest tests.test_skydive_arena -v
python -m benchmark.skydive_arena.runner --game d1
python -m benchmark.skydive_arena.runner --game d2
```

The tests use synthetic inputs without Chrome or Arena assets. The two browser checks use the original page and its clock. Allow about two to three minutes per game. A [loopback fixture](smoke.py) proposes one Start click, receives the actual page audio without transcribing it and waits for natural completion. It never plays the task. A successful check needs an official, valid result, a game image at the local decision endpoint (`decision_image`), non-silent audio at the local receiver and the click in the next decision's session memory. The CLI omits the fixture's score.

## Run one live round

**Live commands can incur charges.** Configure [Doppio's providers](../../docs/models.md), including speech recognition. Use only providers authorized to process the official prompt, game images, game audio and transcripts. Check the [upstream terms](https://github.com/MiG-NJU/MiniSkydive/tree/ea8252910bd03098c0fe0563aabea74e0f2f65fd) and bundled notices. One round can generate multiple requests.

Use an image-capable decision model such as Jev. Keep `images: true` under `decision` in your private configuration, as in the [example](../../config/credentials.example.yaml). If the setting is missing or false, `--live` returns `incomplete` before opening Chrome or contacting providers. Visual decisions can include the game image. Text-only decisions, such as intent classification, still omit it.

For Mandarin, check `asr.language`. The example uses `en`. Select `zh` with a compatible recognizer or use `auto` if the provider supports it. The runner never changes your configuration.

```sh
python -m benchmark.skydive_arena.runner --game d1 --live
python -m benchmark.skydive_arena.runner --game d2 --live
```

The runner verifies the asset tree, opens the original offline page, selects the settings and submits the page's agent prompt once. Doppio must click Start. The page keeps its own clock. The adapter sends viewport JPEGs and mirrors the Web Audio output into 16 kHz mono PCM16 blocks. The controller's microphone flag enables that pipe. No physical microphone, desktop capture, global input or speech synthesis is used.

The policy receives no DOM labels, transcripts from the assets, expected answers or evaluator events. The host accepts a routine left click on Start and current routine left clicks or drags inside the game area. It rejects coincident drag endpoints, stale proposals and restricted actions. A drag stops on interruption and releases the pointer. Doppio owns interruption handling and session memory.

## Read the result

After input stops, the runner reads the page's single-round JSON from a temporary download, deletes it and prints a filtered summary. It never computes a substitute score.

After Start, a failed controller turn (such as an invalid plan) leaves the game running. The adapter waits for later actions or the official result without retrying the failed step. A failure before Start, a lost recognition stream, a paused session or a service exit still makes the attempt `incomplete`.

| Status | Exit | Meaning |
| --- | --- | --- |
| `checked` | 0 | Offline integration check completed. No model score. |
| `scored` | 0 | Official result, including a failure or a game timeout. Read `pass` separately. |
| `voided` | 2 | Arena marked this round invalid. Exclude it from score comparisons. |
| `incomplete` | 1 | No usable result. Check the reported phase, assets, browser and configured services. |

A live round measures combined perception, in-session recall and control. A non-silent audio block proves delivery to the service pipe only. `speech_turns` counts spoken turns committed by Doppio without retaining their text. Check this count before interpreting a live score. It cannot measure transcription accuracy or cross-session recall. Use the same game, level, language and seed for comparisons.
