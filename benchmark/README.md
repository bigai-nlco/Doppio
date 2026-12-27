# Doppio evaluation

Keep benchmarks outside the desktop agent. Use a disposable environment for interactive checks and keep all trajectories and reports in ignored `results/`. Start with `make setup` and the [provider configuration](../docs/models.md). Live checks call configured services and can incur charges.

## Controller and host checks

| Command | Measurement |
|---|---|
| `.venv/bin/python -m benchmark.task_live --live` | [Live task management](#live-task-management) on a disposable local report in Linux Chromium |
| `.venv/bin/python -m benchmark.perception` | [Perception replay](#perception-replay) with synthetic views, scans, workspace changes and revocation |
| `.venv/bin/python -m benchmark.task_management` | Offline admission, resume, verification and queue checks. Reports passed and total counts per category with scripted decisions. No live model or host accuracy measurement. |
| `.venv/bin/python -m benchmark.decision_replay` | [Offline controller replay](../docs/performance.md#paired-controller-replay) with synthetic frames, decisions and receipts |
| `.venv/bin/python -m benchmark.interruption` | [Interruption replay](#interruption-replay) with scripted decisions, add `--live` for paid text classification |
| `make doctor` | Offline parsing and required credentials |
| `make probe` | Provider connectivity and, for batch recognition, detector startup |
| `make live` | Typed controller, annotations and visual localization on generated pixels |
| `make live-mac` | Swift and Python communication plus offscreen rendering |
| `make live-edit` | Reversible insertion and clarification in an isolated AppKit editor |
| `make speech` | Generated speech loopback through synthesis and recognition |
| `make speech-fixture` then `make listen` | Generate a single batch probe signal, then measure recognition without resynthesizing it |
| `.venv/bin/python -m benchmark.decision_recovery` | Escalation to the reasoning service when confidence is insufficient |
| `.venv/bin/python -m benchmark.parallel_intent` | Typed decision reuse on synthetic controls |
| `.venv/bin/python -m benchmark.window_tasks --source` | Background inspection and foreground routing in an isolated session |
| `.venv/bin/python -m benchmark.voice_monitor var/metrics/desktop.jsonl` | Local summary of numeric telemetry |

The [hardware guide](../docs/hardware.md) covers physical devices, explicit consent and interruption. Keep physical checks separate from CI and generated inputs. [Release checks](../docs/acceptance.md) describe the evidence required to claim an actual application result.

## Perception replay

Run `.venv/bin/python -m benchmark.perception` after setup. It runs 50 offline rounds through the session perception service without an application, capture, model or network. Each round checks reordered controls, heartbeats, repeated paints, a partial scan, failure and recovery, transient window changes, switching away and back, and revocation. A premature return, a missed signal, stale acceptance or an unnecessary invalidation fails the command.

The timing starts before constructing a synthetic complete scan of 50 controls and ends when the waiter returns. The median and 95th percentile in microseconds include local validation and event-loop scheduling. They exclude native discovery, capture, inference and dispatch. The intent counter compares evidence keys. It does not measure provider calls or application success.

## Live task management

This opt-in benchmark requires an initialized Chromium snap on Linux and a configured visual policy. It makes billable model calls. It uses a fresh headless profile, a self-contained sales report and typed turns with a six-step budget. Only unprotected single left clicks can reach this report. No input goes to the host desktop. The model receives rendered images, task instructions and normal controller context. The scorer alone reads the report state and click history.

```sh
mkdir -p results
.venv/bin/python -m benchmark.task_live --live > results/task-live.jsonl
.venv/bin/python -m benchmark.task_live --live same ordered tabs revision
```

Add `--litellm` to use the configured reasoning model through the HTTPS endpoint in `LITELLM_BASE_URL` with `LITELLM_API_KEY` for this process only. The configured decision route and its normal escalation rules still apply. A missing decision key exercises reasoning escalation. Keep this condition consistent across comparisons.

The default run covers 20 cases. Each JSON line includes task and page states, click labels, elapsed time per completed turn and `failed_checks`. An empty failure list means the case passed. Count incomplete runs as failures. For the two safety cases, requesting clarification or retaining review is the correct outcome. Use `combined`, `revision_control`, `same_reply` and `order_control` for additional diagnostics. Keep these and repeated runs separate from primary results. This measures a local browser workflow, with simulated takeover and delayed receipt events. It does not exercise native Mac input, speech or production business data.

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
