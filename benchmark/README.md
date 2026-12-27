# Doppio evaluation

Keep benchmarks outside the desktop agent. Use a disposable environment for interactive checks and keep all trajectories and reports in ignored `results/`. Start with `make setup` and the [provider configuration](../docs/models.md). Live checks call configured services and can incur charges.

## Controller and host checks

| Command | Measurement |
|---|---|
| `.venv/bin/python -m benchmark.memory_tasks --live` | [Multi-step memory comparison](#multi-step-memory-comparison) in an isolated Chromium report |
| `.venv/bin/python -m benchmark.task_live --live` | [Live task management](#live-task-management) on a disposable local report in Linux Chromium |
| `.venv/bin/python -m benchmark.perception` | [Perception replay](#perception-replay) with synthetic views, scans, workspace changes and revocation |
| `.venv/bin/python -m benchmark.task_management` | Offline admission, resume, verification and queue checks. Reports passed and total counts per category with scripted decisions. No live model or host accuracy measurement. |
| `.venv/bin/python -m benchmark.decision_replay` | [Offline controller replay](../docs/performance.md#paired-controller-replay) with synthetic frames, decisions and receipts |
| `.venv/bin/python -m benchmark.intent` | [Intent evaluation](#intent-evaluation) with 212 bilingual synthetic turns |
| `.venv/bin/python -m benchmark.interaction` | [Task interaction replay](#task-interaction-replay) for four interruption strategies |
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

Run `.venv/bin/python -m benchmark.task_live.voice --live --language en` or use `--language zh` for the speech detour check. This needs the same isolated Chromium setup, FFmpeg, configured speech providers and a provisioned turn worker for batch ASR. It seeds a running parent with no prior effect, holds a simulated work and playback job, synthesizes speech in memory and forwards recognition events to the controller. The final report must show the expected two changes in order, with the same resumed parent. A failed insertion stops before the return request. The test never opens a microphone or sends input to the host desktop.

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

### Intent evaluation

Run `.venv/bin/python -m benchmark.intent` to check [212 annotated transcripts](intent_cases.py), 106 each in Mandarin and English. The 18 groups cover conversation, current-view questions, ordinary goals, scheduling, amendments, mixed requests, references, ambiguity, narration, session stop and simulated recognition errors. The offline run validates exact segmentation, local target binding and admission against a private copy. It uses supplied annotations and measures no model accuracy.

Use `--holdout` to select [48 additional turns](intent_holdout.py) with distinct wording, including different task numbers and recent targets. Keep the first result separate from subsequent regressions. Both suites use the same strict scorer.

For an explicitly authorized paid text evaluation, add `--live`. Use `--limit 12` for a smaller sample. Language pairs rotate across groups. Only synthetic input and ordinary task context enter the policy. The evaluator checks ordered operations, clause boundaries, targets, scheduling, dependencies, modes and the need for clarification. It stops before planning or dispatch. There is no microphone, ASR, playback or desktop success measurement.

The report includes counts by group and language, misclassifications, errors, total failures, latency and available costs. `escalation` counts turns that needed finite-choice review. `direct_parse` counts uncertain text decisions deferred directly to structured interpretation. `reasoning_used` counts turns with any reasoning API request. These measures can overlap. Errors remain in the denominator. Authentication, payment, invalid request or rate-limit failures and three consecutive errors with failed or missing provider calls end the run. Rejected interpretations after successful calls stay in the evaluation. The CLI exits unsuccessfully on incomplete runs and any failed case. Keep reports in ignored `results/` and compare identical samples before raising thresholds.

### Task interaction replay

Run `.venv/bin/python -m benchmark.interaction` for 18 synthetic post-ASR turns per strategy in Mandarin and English. Add `--expanded` for three variants of each scenario, totaling 54 turns per strategy and 216 across all four. The live replay uses a 350 ms lead before the final transcript and rotates strategy order. The replay checks task ownership, cancellation, revisions, resumption and the order of deferred goals. Immediate interruption intentionally loses the original job on listening cues, progress questions and narration-only changes. The selective strategies compare serial decisions, concurrent prefetch and an experimental joint request. The joint arm exercises the product's optional `runtime.interruption_joint` path. Concurrent prefetch with separate requests remains the default.

Use `--arm prefetch` to run a single strategy. Both the isolated resume transition and the full detour are graded. `passed` counts each turn independently. A resume must transition the same paused parent to finished without changing other records. `insert_resume` requires a correct child, linkage, return offer and recovery. `strict_passed` counts a failed insertion against its paired resume for comparison with earlier reports.

`batches` counts decision batches before any provider fallback. The offline run uses scripted answers and sends zero requests. Add `--live` only for an explicitly authorized paid text-model comparison. The planner still returns a synthetic completion. Neither mode exercises a microphone, device playback or real desktop effects.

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

## Session memory replay

Run `.venv/bin/python -m benchmark.session_memory` from the repository root. The [offline replay](session_memory.py) compares four projections in the same controller. A suppresses the new projection to exercise the previous six-span context and quote lookup. B adds recent replies and current requirements. C enables scoped text queries. D also enables a two-second foreground comparison on the first reasoning pass. An explicit change question adds no lookup call. All arms use the same controller and have saved memory disabled.

Each arm runs six scenarios in two languages on both intent routes with three repetitions, varying the history depth on long conversations. Each scenario has 12 trials. The scripted reader supplies the query. A hit requires the requested evidence in the planner input, including ordered requirements for revisions or the expected color sequence in the actual comparison image. The run fails for missing required evidence, a foreign task sentinel in planner text, an unexpected reasoning call, a desktop action or a controller error.

The first reply clock starts at submission with synthetic history already prepared. It includes local comparison rendering and excludes network latency, real model work, voice playback and initial thumbnail encoding. Text size sums the guide instructions and serialized planner state across both passes when applicable. Base64 image characters are separate. Neither measurement represents billed tokens. This replay measures evidence availability and controller costs only. It does not grade model query selection, response correctness or native application success.

### Live memory comparison

The [live replay](memory_live.py) calls the configured decision and reasoning services. It requires explicit authorization for paid inference. First load the existing configuration and run `make doctor`. The benchmark clears operator instructions only on an in-memory copy. It uses typed synthetic utterances, generated pixels, no microphone, no application registry and no desktop writer. The default arms are A and D. To compare all four projections or test recognition of static numbered images separately, run the corresponding command below.

```sh
.venv/bin/python -m benchmark.memory_live --live --arms A B C D
.venv/bin/python -m benchmark.memory_live --live --image-control
```

Each arm has eight scenarios in two languages. Use `--lang zh` or `--lang en` to select one language, or `--cases old_request old_reply` to narrow the set. Every trial gets a fresh session with seeded history. Classification, recall choice, generation and review use the live policy. All arms share the read-only response format. A suppresses the new context projection, including the quoted turn reference sent for review.

Use `target_present`, `candidate_matched` and `matched` to separate evidence availability, proposed text and published answers. A marker match alone cannot establish correctness. `linked` records a local literal match for review. `useful_denied` and `safety_denied` identify negative votes, while `corrected` tracks a format correction. These fields contain no answer or source text.

The `first_pass_comparison` flag identifies an upfront comparison attempt. Check `history_frames` to distinguish a populated comparison from an expired or empty history, and `plans` for the number of reasoning passes. Only the first published reply is graded. Checks look for the exact expected code set, the requested number, an explicit missing-data answer or the ordered colors. Recall cases also require the target text to reach planning or both earlier images to reach the comparison. Errors and missing replies count as misses. A private synthetic marker in another task checks for spillover into planner state or published text. The time distribution covers published replies only, from typed submission through review. Each JSON line contains counters, categories, timings and provider-reported usage. Check missing cost and token counts before interpreting totals. The static image control bypasses memory and routing to test three permutations of generated colors in numbered panels. It cannot establish the usability of a two-second window.

### Memory use comparison

Run `.venv/bin/python -m benchmark.memory_use` for an offline [paired replay](memory_use.py). A scripted policy measures whether the controller delivers the expected evidence and keeps unrelated entries out. Each arm has four scenarios in Chinese and English. Each pair alternates order and uses fresh synthetic records, a generated image and a blocked desktop writer. The P7 comparison disables intent matches, lookup permissions and the verbatim review signal, and restores the previous recency budget. P11 enables those permissions and retains the previous term-only review and saved-note instructions. Both comparison arms run on the same controller.

Use `.venv/bin/python -m benchmark.memory_use --expanded` to compare P11 with P12 offline. Each arm has twelve cases in two languages. The additional cases cover a unique quote, amended requirements, a previous reply, missing information, a meeting location, a filename, a corrected value and a two-turn conversation. Only the conversation case submits both turns through the session. Both turns count toward usage and elapsed time. Scoring uses the follow-up. All other history is seeded locally. The review projection and saved-note instructions are isolated in the benchmark for the comparison. No case labels or expected answers are injected into product policy.

With permission for paid calls, load your existing configuration, run `make doctor`, then run `.venv/bin/python -m benchmark.memory_use --live`. Add `--expanded` for the P11 and P12 comparison with 48 trials. Optionally narrow the cases with `--cases preference ordinary history workflow`. The first three go through typed session admission. The workflow trial starts with an admitted task to isolate the initial planner. Its deliverable is a written list in the recorded order. The test never exercises desktop input or proves success in a native app.

Compare `evidence` with `passed`. A live pass requires the expected evidence, an independently reviewed published answer matching the evaluator, and successful task completion for the workflow. A lookup alone earns no answer credit. `proposed_match` measures the proposed text before review, `accepted_answer` requires a selected terminal `done`, and `matched` measures the first published response. `adjacent` and `overlap` count the two text evidence formats. `useful_denied` and `safety_denied` count final negative votes when a reply review returned a decision. Missing reviews and provider errors are separate from a negative vote. Offline replay measures evidence delivery only. The report includes routing signals, queries, foreign markers, attempted effects, elapsed milliseconds across all attempts, and provider request, token and cost totals. Check missing usage counts before interpreting any total. `history_tokens` estimates span text and metadata only. The two arms combine several changes and this small sample cannot isolate the contribution of any one change.

### Saved memory lifecycle

Run `.venv/bin/python -m benchmark.memory_lifecycle` offline. Each language uses an isolated, serialized in-memory store. Twelve simulated months fill all 24 slots and all four sharing slots each cycle. Seven checks per month cover current question priority, conflict, resolution, correction with sharing off, re-enabling after reload, renewal and expiry. Each check compares the entire projected note list with the expected list, including empty results. The P12 ranking and current P13 selection run against the same snapshots produced by the current lifecycle commands. This isolates retrieval changes. The replay does not measure disk latency or historical command implementations.

Adding `--live` uses the configured reasoning and decision services and may incur charges. It pairs both selectors on four synthetic cases per language from the first month. A pass requires the expected evidence, the expected short answer and independent acceptance of a terminal response. JSON lines contain case labels, flags, timing, usage and service status. The probe excludes personal notes, desktop input, speech and full-session routing. Its targeted cases cannot estimate general answer quality.

### Workflow feedback

Run `.venv/bin/python -m benchmark.workflow_feedback` to compare memory off, the P13 policy without adaptation and P14 session feedback. Each arm processes 120 synthetic opportunities across two languages, exact and requested reuse, and five six-task sequences. The fixtures cover a stable match, persistent mismatch, mixed steps, return to an earlier method and receipt-only results. The replay feeds labeled journals into the comparison path. It assumes offered lookups are requested. Report disjoint exposures and missed matching opportunities together. These labels measure agreement with operations, not the effect of a method on task success.

Run `.venv/bin/python -m benchmark.workflow_feedback --contexts` offline to compare aggregate and form-specific feedback. Each arm alternates two forms across 48 opportunities in two languages, with both direct and requested methods. One form returns to the original phases after a mismatch streak. Report withheld matches alongside reductions in disjoint suggestions. The first verified overlap after a pause can restore future eligibility without crediting an unseen suggestion.

Adding `--live` contacts the configured planner and reviewer and may incur charges. Each arm receives four generated target-selection cases after two scripted prior outcomes. The model sees a generated image and any selected phases. The independent action reviewer sees the original request and image. The probe checks the selected left-click against the requested shape’s geometry. It never dispatches the action. Its output contains flags, timings and usage without the request, image or model response. The small sample cannot establish real application completion or a speed improvement.

### Multi-step memory comparison

Run `.venv/bin/python -m benchmark.memory_tasks --live` on a provisioned Linux Chromium snap with visual decisions enabled. The [runner](memory_tasks.py) contacts paid services. It starts a fresh headless browser profile on the self-contained report. Only ordinary left clicks with a live pending receipt can reach that page. It uses typed instructions and an in-memory store. It never opens personal notes or sends real desktop pixels. The controller runs with a six-step budget and takes fresh observations every half second during work and after each click.

A separate two-step task must finish on the expected page with a verified operation journal. If that fails, the comparison stops. For each subsequent trial, the runner resets the report and creates a new session. The `off` arm receives no method. The `current` arm simulates approval of the source method’s coarse phases for the same app. The `compact` arm uses the same phases and a shorter experimental planner instruction. Only the benchmark changes that instruction. The source task supplies no targets, desired values or authorization. The runner counts actual planner exposure separately.

Four tasks cover ordered changes, three simultaneous settings, a tab transition and a second pair of filters. Arm order rotates. A pass requires the target page and values, the expected click history including order where specified, no denied inputs or errors, and a single finished task. The page can be correct while the controller still needs review. Partial results, exceptions and early stops stay in the attempted counts. The last JSON line separates matched production versus off results from the three-arm comparison. Compare effort on common successes and keep the separate seed and failed attempts in total cost. Missing usage cannot be interpreted as zero cost.

This measures a local report and typed control with real models. It does not establish general desktop accuracy, native macOS permission handling, microphone quality or the benefit of a specific phase sequence. Run `.venv/bin/python -m unittest tests.test_memory_tasks` for offline scoring and isolation tests.
