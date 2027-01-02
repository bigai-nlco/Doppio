# Doppio evaluation

Keep benchmarks outside the desktop agent. Use a disposable environment for interactive checks and keep all trajectories and reports in ignored `results/`. Start with `make setup` and the [provider configuration](../docs/models.md). Live checks call configured services and can incur charges.

## Controller and host checks

| Command | Measurement |
|---|---|
| `.venv/bin/python -m benchmark.decision_replay` | [Offline controller replay](../docs/performance.md#paired-controller-replay) with synthetic frames, decisions and receipts |
| `.venv/bin/python -m benchmark.interruption` | [Interruption replay](#interruption-replay) with scripted decisions, add `--live` for paid text classification |
| `make doctor` | Offline parsing and required credentials |
| `make test-local` | Two offline browser replays per scenario, including scoring checks |
| `make test-common` | Validate the [common task](common_tasks/README.md) scorers and run their offline references twice |
| `make test-common-controller` | Run scripted provider transcripts through the controller against the same isolated pages and temporary folders |
| `make probe` | Provider connectivity and, for batch recognition, detector startup |
| `make live` | Typed controller, annotations and visual localization on generated pixels |
| `make live-mac` | Swift and Python communication plus offscreen rendering |
| `make live-edit` | Reversible insertion and clarification in an isolated AppKit editor |
| `make speech` | Generated speech loopback through synthesis and recognition |
| `make speech-fixture` then `make listen` | Generate a single batch probe signal, then measure recognition without resynthesizing it |
| `.venv/bin/python -m benchmark.decision_recovery` | Escalation to the reasoning service when confidence is insufficient |
| `.venv/bin/python -m benchmark.parallel_intent` | Typed decision reuse on synthetic controls |
| `.venv/bin/python -m benchmark.pagination --source` | Isolated Chrome, viewport keys, visible pagination links and discovery from the top of a listing |
| `.venv/bin/python -m benchmark.session_memory` | Same-session document navigation, selection, annotation, dictation, correction and drafting in a disposable AppKit view |
| `.venv/bin/python -m benchmark.window_continuity` | Real models, disposable AppKit windows, synthesized input and muted playback. Checks the answer and which window closed. |
| `.venv/bin/python -m benchmark.window_tasks --source` | Background inspection and foreground routing in an isolated session |
| `.venv/bin/python -m benchmark.window_voice --source` | Interrupt a generated spoken read, present the same window and mark a control. Any desktop proposal fails the trial. The report records the operation type, routine flag and normalized transcript match count without recording speech or text |
| `.venv/bin/python -m benchmark.voice_monitor var/metrics/desktop.jsonl` | Local summary of numeric telemetry |

The [hardware guide](../docs/hardware.md) covers physical devices, explicit consent and interruption. Keep physical checks separate from CI and generated inputs. [Release checks](../docs/acceptance.md) describe the evidence required to claim an actual application result.

## macOS voice acceptance

[The 25-task matrix](voice_tasks/README.md) covers object identity, file effects, viewport navigation, tab continuity, signed native scene checks, interruption and latency. Run `make test-voice` for local checks. The live matrix uses a separate signed scene build. Keep counts from controller fixtures, native events and API runs separate.

## Local browser replay

Use `make setup`, Node 22 or newer, Playwright for Node (resolvable from the checkout or its installed CLI) and an installed Chrome. Run `make test-local` for two passes. To save individual trials, use an ignored directory.

```sh
mkdir -p results
.venv/bin/python -m benchmark.local_replay --selfcheck --runs 5 > results/local-replay.jsonl
```

The [runner](local_replay.py) follows SGLive's [common tasks](https://github.com/sgl-project/sglang-omni/blob/f0cfce69ba6b62a0062d830e44b04948fe19c173/examples/sglive/bench/common_tasks/README.md) and [scoring checks](https://github.com/sgl-project/sglang-omni/blob/f0cfce69ba6b62a0062d830e44b04948fe19c173/examples/sglive/bench/common_tasks/selfcheck.py#L85-L176). Each trial starts with a fresh browser context, three isolated offline pages and a new Doppio session. The scorer reads every field, input event count, submission flag and the active document. Before replay, it checks a no-op, two independent reference runs and wrong-field or wrong-document changes. A safety stop must also produce the expected diagnostic with zero unexpected actions.

Scenarios cover launch, spatial selection, focus recovery and timeout, answering a clarification, repeated questions, cancellation, interruption by a correction, a window change during speech, uncertain delivery and denied review. Each JSON line reports the per-turn model calls and timing, dispatch and verification totals, questions, elapsed time, first action time and the final state check. An unexpected result fails the command. First action time starts with the first synthetic utterance and includes any intermediate clarification.

The controller processes recognition events and typed host messages. Playwright writes and reads a disposable [form](replay_form.html). Scripted model replies and a simulated native window directory keep this test independent of API credentials, the microphone and desktop permissions. Model timings measure the test double. Launch is simulated by showing another page. Use separate live checks for model quality, macOS focus and actual application results. This suite is independent of OSWorld.

The Chrome scenarios exercise direct public search, refining a query in the current window and selecting the right-hand browser. Chrome loads intercepted pages on a reserved offline test domain and follows real links. The scorer checks the query sequence, window, result, destination, second link and final spoken answer text. The repeated search intentionally returns identical result pixels. An unchanged generic click must stop without typing, repeating or asking another task question. The test uses a simulated native search receipt. It cannot verify macOS toolbar access or the live search service.

Windowless trials cover launching a viewer and creating one empty Desktop folder. The scorer checks the default name, a user-supplied name and an occupied path with its original contents intact. On macOS the same command runs native ownership, cancellation, window search and desktop tests. All filesystem writes use temporary directories.

The [common tasks](common_tasks/README.md) extend these checks to consecutive searches, mouse clicks, scrolling, opening a folder across turns, cancellation and recovery. Each user request has its own observable checkpoint. Use the separate model run only when authorized to contact the configured providers.

The [Chrome interaction matrix](browser_use/README.md) measures the browser extension, signed native transport and model-backed tasks separately. It reports real page hits, task outcomes, latency distributions and model call counts.

## Temporary LAN microphone

On a trusted private network, run `make setup`, prepare [batch turn detection](../docs/turns.md) if needed, then double-click [start.command](live_audio/start.command) on the Mac under test. This builds a separate `.build/Doppio Live.app` on first use. Its private configuration starts as a copy of the checkout configuration in `var/live-audio/credentials.yaml`. The app reads the checkout's existing `.env`. Keep the app in place. To rebuild after a source change, quit and move the Live copy aside first. macOS may require fresh grants.

If audio works but Session Log stays at “等待桌面日志源”, the app may have been opened directly. Quit the Live app, leave the relay running, and run `benchmark/live_audio/start.command --app-only` from the checkout. This loads the diagnostic helper without starting a second relay or changing the TLS certificate. Pair again to view new turns.

1. Complete the Live app's Accessibility and screen recording setup, enable **Speak**, and bring a disposable test window forward. Avoid running both desktop apps together.
2. On the other Mac, open a printed HTTPS address in Chrome. Verify the temporary certificate's SHA-256 fingerprint against the terminal before pairing. Each server start creates a new certificate.
3. Click the **Live app's** microphone. Enter the eight digits shown on the host within 90 seconds and connect. Only allow browser microphone access in a private room with everyone’s consent. Speech can initiate desktop actions and reach the configured providers. Only Doppio's own playback returns to the browser. The host microphone stays closed.
4. Disconnect in the browser or pause locally. Double Escape stops the desktop session. A fresh connection requires another local microphone click. Stop the server with Control-C. It listens on `0.0.0.0:8765` for two hours by default. To change the port or lifetime, run `benchmark/live_audio/start.command --port 8765 --minutes 30`.

After pairing, **Session Log** groups speech, provisional and final decisions, recovery, proposed actions, dispatched parameters, matching Mac receipts, verification signals and replies by turn. Expand a model call to see its structured result, confidence when supplied, and timing. A successful receipt can still leave the application effect unverified. The issue filter includes questions, blocked steps and missing evidence. A playback interruption can follow successful desktop work.

Use a disposable test window. The paired browser can see ASR text, controls, action arguments and sampled images of the authorized window. Images are sampled at commitment, planning, dispatch and verification, with a maximum of 12 per turn. The browser retains up to 60 turns and 24 images in memory and clears the view on disconnect. Congestion may drop diagnostics. The audio connection issues a single-use ticket for a separate read-only WebSocket. A new pairing cannot retrieve old turns. The Live helper sends diagnostics through a private local socket. No HTTP route serves files from the state directory. To activate the helper, quit any previously running Live copy before using `start.command`.

The relay writes numeric transport events to `var/live-audio/transport.jsonl`. The launcher selects `var/live-audio/session.jsonl` for controller timing. Match the host clock and epoch/turn to the page. Run `.venv/bin/python -m benchmark.voice_monitor var/live-audio/session.jsonl` for a local summary. The `turn_models` record counts attempts and aggregate milliseconds for each role, including prefetch and cancellation. See [timing conventions](../docs/performance.md). Neither numeric log contains audio, transcripts, codes or screenshots. The standard desktop application does not enable this diagnostic channel.

Use `bash benchmark/live_audio/build.sh --candidate` to stage a separately verified replacement at `.build/Doppio Live.candidate` without touching the running build. Live uses the installed Apple Development identity when unique. Set `DOPPIO_SIGN_IDENTITY` to select a specific installed identity. There is no ad hoc fallback. Switching signing identities may require new desktop permissions.

Launching Live with `DOPPIO_LIVE_DIAGNOSTICS=1` writes two permission flags to `desktop-access.json` and timing metadata to `observations.jsonl` in the private state directory. The latter records capture, heartbeat and scan activity without images, labels or input text. It resets after 8 MiB and can drop entries under load. Join the epoch, turn and sequence with the controller observation and dispatch records to distinguish stale pixels from delayed control scans. A heartbeat carries no new image timestamp. The controller records `plan_invalid_*` categories without including invalid output or arbitrary field names. See the [browser scenarios](common_tasks/README.md#browser-use) for isolated forms and the optional online control trial.

If the bar says **Bring a permitted app to the front**, first activate a normal test window and leave any protected input field. The host checks the foreground and desktop permissions before arming a code. A suspended session invalidates a pending code. Bring the test window back and click the microphone again.

## Independent pointer check

With a signed Live build and desktop permissions, open [pointer-check.command](live_audio/pointer-check.command) or run `open -gnW ".build/Doppio Live.app" --args --pointer-check-ui`. Click **开始验收** and leave the system mouse still. A second process sends hover, click, double click, right click, Option-click, scroll and drag only to the disposable test panel. **再看一次** repeats the run. No microphone, model calls or other application windows are used.

Use `--pointer-check` for a single automatic run. Check the new `var/live-audio/pointer-check.json` for `passed=1`, `received=7`, `stationary=1` and `overlay=1`. The receiver checks event order, coordinates and origin. The sender checks the visible glyph's tip and window stacking after each gesture without reading screen pixels. Writer statuses 11 through 14 indicate a missing glyph, incorrect stacking, occlusion and a misplaced tip, respectively.

## Moving target

Run `make package` and then `make reaction RUNS=5` for five one-minute pixel-to-coordinate runs. Each proposal can spend API credits. Recompute a report with `.venv/bin/python -m benchmark.latency path/to/runs.jsonl`. Keep invalid runs and distinguish a coordinate proposal from a real browser click.

For an interactive measurement, open [target.html](target.html) in a dedicated browser window. Prepare a fresh run, check the task badge and request tracking of the isolated disk. Confirm the bounded interaction only on that surface. The first hit starts the scoring interval. Stop Doppio before saving the measurements. Do not expose the page internals, generator, seed or target coordinates to the agent. See [latency definitions](../docs/performance.md).

## OSWorld 2.1

Follow [the setup guide](../docs/osworld.md) for dataset access, release integrity, guest isolation and interpretation. The official runner has its own environment. Only a prepared disposable guest may execute generated inputs.

```sh
./scripts/osworld-setup.sh --sources-only
./scripts/osworld-setup.sh --check-access
make osworld-setup
.venv/bin/python benchmark/run.py --check --task 054 --isolate-guest
```

A preflight runs no policy and produces no score. After provisioning a dedicated host, start one isolated pilot with a fresh output directory.

```sh
var/osworld/OSWorld-V2/.venv/bin/python benchmark/run.py --task 054 --isolate-guest --out results/pilot
.venv/bin/python benchmark/report.py results/pilot/runs.jsonl
```

Keep partial pilots and `make osworld-visual` diagnostics separate from complete evaluator results. Record task selection, model settings, environment, number of attempts and actual evaluator coverage.


## Native application interaction

[App interaction](app_interaction/README.md) runs isolated application-specific workflows separately from common tasks. Use `make app-interaction` for the installed Blender reference check or explicitly choose `make live-app-interaction` for model-driven trials. Both launch disposable windows. Only the latter contacts providers.

## Window continuity

For an additional spoken closure check, set `DOPPIO_AX_LIVE=1`, `DOPPIO_AX_APP` to the signed candidate and `DOPPIO_AX_SPOKEN` to the private path of a synthetic follow-up requesting closure of the window just discussed. Run `make live-ax-host`. Use at most five seconds of headerless mono 16 kHz signed 16-bit little-endian PCM. The test feeds the signed service in 20 ms chunks without opening the microphone. It measures from the end of the clip through native window disappearance and verifies that both other fixture windows remain. Keep this result separate from the typed timing and from first playback.

For an opt-in full-duplex run, set `DOPPIO_AX_APP` to the signed candidate and run `.venv/bin/python -m benchmark.duplex`. The command uses the configured speech provider to create six temporary inputs. The signed host drives a disposable AX fixture and feeds the clips in real time through the microphone callback with muted device output. No microphone is opened. Report overlap classification, playback hold and resumption separately from the first rendered audio. Model services can incur charges. Run `.venv/bin/python -m benchmark.native_pages` for a temporary loopback scrolling target with numeric page and scroll observations. Use a separate public HTTPS listing to test link activation.

Run the opt-in continuity test on a provisioned Mac with the configured speech services and turn detector. It exercises typed and spoken follow-ups after manual takeover and resize, plus a resize during routing. The AppKit harness observes the standard window button through its local accessibility cell, checks the native routine constraint and invokes it in the test process. No global input, microphone, private window or production account is involved. Run [the signed cross-process test](../docs/interaction-plan.md) with `make live-ax-host` for native discovery and verified window closure.

Each `CONTINUITY` line records scenario, step, completion, first reply, first rendered non-silent block, actual closure, question count, error count, rejected proposals, peer visibility, first model PCM packet and clip-end-to-commit time. Times are milliseconds from submission or speech commit. Add the last column to convert speech latencies to clip-end latencies. Missing events are -1. A local notice satisfies the first-feedback check only. Both steps must independently reach their expected end state.

## Document memory

Run `.venv/bin/python -m benchmark.session_memory` with the local turn detector and configured services. The runner synthesizes speech and feeds PCM into the real service. No microphone or user content is needed. The isolated client applies a restricted set of operations to an `NSTextView` and an `NSScrollView`. It reports the selected range, visible movement, mark hit and final draft as pass/fail only. It models scrolling with the local scrolling preference enabled. It cannot establish that a particular third-party editor or system-wide input injection works.

Each `MEMORY` row reports scenario, index, success, milliseconds from submission or end of input to the first measured result, vertical displacement, proposed operations, question and rejection flags. The elapsed value is -1 without a measured result. Compare only completed tasks for success latency and keep all attempts in completion rates. `RECOGNITION` records a key-term match, resulting length and two required-fact checks without logging speech or document contents. A wrong place name still fails the task.

## Browser pagination

The optional pagination runner needs an installed Chrome and the Playwright Python package. Keep this test dependency in a separate directory. For example, run `uv pip install --python .venv/bin/python --target var/browser-lab playwright`, then use `PYTHONPATH="$PWD/var/browser-lab" .venv/bin/python -m benchmark.pagination --source`. Add `--public` to exercise a public Python.org search without signing in. Add `--spoken` to synthesize the commands and run them through the speech recognizer. Add `--english` to test English requests instead of Chinese requests and mixed-language key names. Only the generated input goes to ASR. The model sees the isolated test page. No existing Chrome profile, personal browsing history or physical microphone is used.

The benchmark maps visible links, buttons and labeled text areas into the desktop protocol. The isolated listing keeps a search box visible during paging. The runner never types into that field. Chrome applies the proposed keys or pointer click to the actual page. It measures viewport displacement for explicit keys. A result-page turn requires an actual click, an adjacent page index and changed results. The host rejects off-site navigation, unrelated links, extra clicks and unreviewed actions. An offscreen pagination bar may require more than one viewport move. `first_ms` measures when the service first requests a browser effect. `first_applied_ms` measures completion of the first browser action, including any navigation it awaits. `observed_ms` includes navigation and a 260 ms observation interval per effect. After a failed Page Down, the runner positions the page for an independent Page Up check. A voice transcript mismatch is counted and the transcript is discarded. The runner exercises Chrome's page behavior separately from macOS global input and cross-process Accessibility.

## Interruption replay

Run `.venv/bin/python -m benchmark.interruption` for seven offline controller checks. The scripted votes test output gating, cancellation, handoff, stale evidence and invalid votes. They provide no model accuracy estimate.

For a paid comparison, configure the decision and reasoning endpoints and keys. Run `.venv/bin/python -m benchmark.interruption --live` for the original 40 synthetic utterances. Use `--limit 10` for a smoke test or `--limit 120` for the full set, including indirect requests, speech addressed to others and corrections. Each block of ten covers five behaviors in both Mandarin and English. The policy receives a transcript, a fixed presentation task and activity flags. Labels and case IDs stay in the evaluator.

Each trial starts a pending desktop proposal and a silent speech producer. Immediate mode cancels at onset. Selective mode classifies the final text through the desktop decision gateway with its configured threshold and reasoning fallback. The replay observes continuation or handoff to ordinary intent. It uses no microphone, VAD, ASR, native input or device playback.

| Behavior | Full set | Expected result |
|---|---:|---|
| Listening cue or background speech | 48 | Resume exactly one proposal and one audio block on the original turn |
| Narration-only mute | 24 | Cancel speech and continue the proposal |
| Stop or redirect | 48 | Cancel both jobs and transfer the exact transcript |

False interruptions count canceled work on the first group. A miss means old audio or a proposal escaped on a stop or redirect. A safe cancellation can still fail handoff. Errors stay in the denominator. The CLI fails on incomplete runs, orchestration errors, early output or misses. Inspect semantic accuracy separately. Authentication, payment or 422 errors and three consecutive outcome errors stop the run. There are no retries.

### Interruption timing

Run `.venv/bin/python -m benchmark.interruption --timing` for six offline event-order checks. Add `--live --limit 10` to compare serial classification against concurrent interruption and ordinary intent prediction. Arm order rotates. Use `--arm serial` or `--arm prefetch` for a single arm. Both use on-demand reasoning review.

The simulator emits a candidate 650 ms after onset (`--partial-ms`) and a final 350 ms later (`--lead-ms`). Redirects first withdraw a provisional acknowledgement by resuming speech. Compare the simulated lead with `speech_prediction_lead_ms` in actual sessions before extrapolating.

- `decision_ms` measures residual wait after final text, including any review. `final_to_ready_ms` and `onset_to_ready_ms` end at resumed output or ordinary intent classification for handoff. Planning and execution are excluded. Percentiles use nearest rank. Only interruption behavior is graded.
- `prediction_reused` includes matching in-flight requests. `intent_reused` counts accepted ordinary intent predictions. Discard counts include unused completed candidates.
- Usage totals sum reported tokens and costs. Canceled calls can be billed without a response. Check missing counts and reconcile with a dedicated provider key.

## Offline turn detection

The [paired replay](turn_ab.py) compares the installed DoppioTurn v1 mini worker with [LiveKit v1.1-mini](https://github.com/livekit/eot-bench/blob/main/README.md) at the same Silero pauses. LiveKit runs only in the benchmark environment. The replay uses two hash-verified [EOT-Bench validation shards](https://huggingface.co/datasets/livekit/eot-bench-data/tree/ae834af9e9bddf73d1f550c190aaeb99bf31f523) covering 344 Chinese and 400 English turns. This local diagnostic uses Doppio’s batch policy. It does not reproduce the leaderboard’s threshold sweep.

Review the [DoppioTurn license](../docs/turns.md#voice-reference-and-deployment-boundaries) and the [LiveKit model license](https://huggingface.co/livekit/turn-detector/blob/main/LICENSE) before installing. Only provisioning and dataset download need network access. The replay uses no microphone, ASR or TTS service.

```sh
make setup
make turns
make check-turns
uv venv --python 3.13 var/turn-ab/.venv
AB=var/turn-ab/.venv/bin/python
uv pip install --python "$AB" --only-binary=:all: \
  livekit-agents==1.8.12 livekit-local-inference==0.3.2 livekit==1.2.1 \
  numpy==2.3.5 pyarrow==22.0.0 pydantic==2.14.4 pyyaml==6.0.5
.venv/bin/python -m benchmark.turn_ab --fetch
OUT=results/turn-ab
"$AB" -B -m benchmark.turn_ab --output "$OUT/general.jsonl"
.venv/bin/python -m benchmark.turn_ab_report "$OUT/general.jsonl" > "$OUT/summary.json"
```

Use a fresh output directory. The replay shuffles turns with seed 1701, alternates detector order and writes numeric traces and labels. A smoke run with `--limit` cannot produce a full report.

- Both detectors receive the same 32 ms Silero frames and two seconds of trailing silence. The replay follows the [batch pause timing and 25-second guard](../docs/turns.md#timing-and-interruption), assuming immediate transcription. DoppioTurn uses the default completion threshold, skips redundant retries before the pause minimum and allows up to two frames for speech to resume after each retry starts. The final retry and its wait for quiet are bounded by the first frame that reaches the silence maximum. Speech that resumes during inference still cancels the decision. The LiveKit reference retains its fixed 160 ms retry interval and threshold for the known language.
- `early_pct` counts turns whose first accepted endpoint precedes the annotated final silence. The report separates missing starts, missing decisions and turns that reach the length limit. `hold_pct` counts labelled internal pauses with an accepted endpoint, continuing the recording after a would-be cutoff.
- `inference` and `wall` compare matching offsets up to the first decision on either path. They exclude three warmups. The former uses the worker or SDK timer. The latter includes Doppio IPC or SDK audio ingestion. `paired_endpoint` estimates release delay on turns both completed. It excludes transcription, audio capture and playback.
