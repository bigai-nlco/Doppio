# Measuring responsiveness

A voice request can spend time in speech detection, transcription, model calls, native validation and the target application. Pick an observable start and finish before comparing runs. Use a monotonic clock within each process. Never subtract a Python timestamp from a Mac timestamp.

A completed or cancelled user turn adds a `turn_models` record to the opt-in metrics file. It includes counts and summed call durations in milliseconds by provider role, per-attempt stage and status, the time since voice onset or typed submission, and the time since commitment. A single turn may overlap multiple calls. Do not sum them to estimate wall time. Calls begun on speculative speech retain their original turn, including cancelled predictions. Discarded segments have `committed=false`. Details are bounded to 128 attempts. Counts include all attempts. The speech counts cover batch transcription and synthesis requests, including phrase retries. Persistent speech sockets, local detectors and warmup are outside the request counts. No text, images, model outputs or credentials are included.

Each `turn_models.execution` includes up to 192 ordered events with offsets from commitment. Compare sent requests, timestamps, refusals, verified fields, folders and window searches separately. `work_status` describes worker lifetime. It cannot establish application success. For a failed turn, inspect `blocked`, `unverified_effects`, `settle_timeouts`, `unanswered` and the ordered events.

`search_global`, `search_scoped` and `search_unavailable` describe the initial capability. Check `proposal_search` or `proposal_search_window` for an actual attempt. For clicks, the receipt indicates the native path when available. `settle_frames`, `settle_images` and `settle_changes` count observations, full images and image transitions since dispatch. A click timestamp alone cannot establish a change of focus.

## What to measure

Use `routing_refreshed` and `window_ambiguous` to distinguish a late control scan from an unresolved window. For exact text, `text_match_failed`, `text_safety_failed` and `text_scope_failed` precede any native input. Native range and style counters apply only if the controller issued the step. `selection_ms` includes failed reviews. `workspace_refreshed` records a new visual decision before any dispatch. `goal_compare` counts read-only comparisons. Check `goal_done`, the final application state and any subsequent questions separately.

- `text_focus` indicates missing focus. `text_focus_conflict`, `text_editor` and `text_owner` distinguish conflicting focus, an ineligible control and changed ownership. `style_unavailable` and `style_changed` distinguish missing uniform evidence from an unstable indicator. These refusals still count toward `text_unavailable`.
- `text_view_refreshed` marks new pixels for the style decision after verified selection. `goal_reobserve` marks a second read-only inspection and `goal_unstable` counts comparisons that exhaust recovery. Check that `dispatch_attempt` does not increase during comparison.
- `table_refreshed` retains a nominated operation for fresh review. Check `table_surface_changed`, `table_scope_changed` and `table_controls_changed` for invalidated nominations. Compare general planning calls, constrained resolutions and visual reviews separately. A saved planning call alone cannot establish a measured speedup.
- `text_view_restored` records an exact return to reviewed pixels before range dispatch. `goal_masked_recheck` counts a second comparison that excludes an isolated repaint. Both are attempts. Check the native receipt and independent result separately.
- Compare matched requests on the same route with the same stopping rule. Count initial intent, nomination, visual checks, constrained resolutions and final comparisons separately. Preserve failed turns and report receipt and verified completion times independently. A clarification after a successful change is still a verification failure.

| Interval | Start | Finish |
|---|---|---|
| Voice response | End of speech | First audible reply or visible requested effect |
| Recognition | End of speech | Committed transcript |
| Decision | Start of the decision request | Validated choice, including any separate reasoning escalation when reported |
| Dispatch | Proposal sent to the host | Matching receipt, including any time awaiting confirmation |
| Visible reaction | Final native input event | First distinct post-input frame on the same surface |
| Interruption | New speech onset | Local playback cleared, followed separately by recognition of the replacement |
| Task completion | Initial instruction | Independently verified result in the target application |

A frame change can be unrelated to the request. Check the actual controls, pixels or saved document. A cleared playback queue cannot establish what a listener heard. Include failures, corrections, and first-use warmup when presenting end-to-end times. Report sample counts, p50 and p95 with the chosen hardware, provider settings and measurement window.

## Diagnostics

- For one development launch, run `make measure-next-start`, then reopen the development app. Use `.venv/bin/python -m benchmark.voice_monitor var/metrics/desktop.jsonl` to summarize numeric events. [Deployment](deployment.md#operations) covers standalone logging.
- `make reaction RUNS=5` measures repeated visual targeting through the packaged service. This spends API credits. Reanalyze the timestamped file with `.venv/bin/python -m benchmark.latency path/to/runs.jsonl`. Preserve failed attempts.
- The [moving target](../benchmark/README.md#moving-target) measures actual browser input. Its clock includes browser rendering and event delivery. Keep it separate from the controller measurement.
- [OSWorld](osworld.md) measures guest task outcomes. Host boot time, model time, simulated-user steps and evaluator time have different boundaries.

## Reading the interaction trace

For an instrumented session, group records by `session` and `epoch`. Join requests on `span` and use `parent` for the enclosing decision. `hypothesis` links a partial speech prediction to its adoption or cancellation. `provisional` records whether the prediction was still uncommitted at the event time. A call can start before speech commitment and finish after it. Use the submission timestamp to classify the call.

Count `decision_submitted` and `reasoning_submitted` at the HTTP boundary. These are attempts, including cancelled work, and do not establish provider billing. The `_visual` and `_structured` counters distinguish requests with and without an image. The first text delta, provider duration, planning, escalation and review timers overlap. Measure the critical path on the monotonic timeline from speech end through commitment, dispatch and receipt. Check the visible result independently. Keep failures and clarification turns in the denominator.

`field_menu` counts eligible candidates. `form_scan_empty` and `form_scan_incomplete` describe the inventory at commitment. `form_init` and `form_verified` distinguish starting an in-place editor from acquiring new fields. `empty_field_revalidated` counts a matched empty field after a repaint. `insertion_revalidated` counts a second approved insertion review followed by another repaint with the identical field binding. The Mac still requires the reviewed pixels or the original focused caret and length before posting. `field_view_age_ms` measures the time since the most recent distinct image reached the controller when it proposes an entry. `field_repaint_ms` measures the interval between image changes when the previous image had editor evidence. Neither metric identifies the cause of a repaint. Older native refusals can distinguish a changed review, window, target or write. None of those counters grants retry authority.

Separate the stopping decision from checking the result. `goal_intent_ms` times a standalone text-only goal decision. It can overlap a visual review inside `selection_ms`. `goal_completion_ms` times the later comparison request, including any escalation. Both timers include cancelled waits. Use the union of overlapping intervals for elapsed time and count individual requests separately for cost. `goal_vote_*` records the chosen scope. `goal_scope_text` and `goal_completion_pending` distinguish reasoner requests for instruction scope and completion.

For text edits, compare `text_plan_nominated` and `text_plan_reasoned` with `text_plan_select_only` and `text_plan_styled`. These describe proposal source and shape. `text_match_fast_yes`, `text_match_fast_no` and `text_match_pending` describe initial review. `text_match_reasoned_yes` and `text_match_reasoned_no` record resolved matches. `text_resolution_skipped` marks an incomplete vote with an already binding refusal. A rejection alone cannot identify whether the proposal or the review was wrong. Use labeled proposals to measure accuracy.

On the Mac, `text_focus_conflict` counts focus failures. Its detail counters distinguish inactive field, lost foreground, changed editor, unrelated control and foreign app. Count each refusal once even if the trace also includes `text_unavailable` and `receipt_failed`. No text or editor identity is needed for these counters.

Use `turn_step`, `request_index` and `dispatch_attempt` to separate step, decision and proposal counts. Compare `intent_prefetch_ms` (preparation before commit) with `intent_ms` (the remaining wait). Check `intent_invalidated`, `table_candidate`, `table_stale` and `table_fallback` alongside the `escalate_*` counters and `scan_wait_ms`. The enclosing `reasoning_resolved_ms` already includes `reasoning_ms` for that resolution.

`review_open_ms` starts at the reviewed frame. The clarification, cancellation, redirect, expiry, revocation and approval intervals start at review presentation. A clarification can occur inside a longer approval interval. Count presentations separately from clarifications. `approved_ms` measures the wait from approval to receipt.

Count only `review_open_ms` as a presented action confirmation. A controller proposal can still fail validation before presentation. Use `review_permission`, `review_protected`, `review_window`, `review_foreground`, `review_image` and `review_expired` to separate native failures. Track `goal_target_missing`, `goal_scope_missing` and `goal_denied` apart from `goal_review`. Exact selection failures distinguish request, focus, range, bounds, selection and readback without recording any content.

Track `gesture_done` separately from `goal_act`, `goal_wait`, `goal_done`, `goal_clarify` and `goal_blocked`. Compare `text_selected`, `style_verified` and `style_already` with `text_ambiguous` and `text_unavailable`. The monitor summarizes the first timing and counts repeated events per turn. Inspect the local numeric stream for individual attempts. A controller decision or posted gesture alone cannot prove task success. [The investigation](interaction-plan.md) describes the historical baseline and paired live evaluation. Offline tests can count serial calls but cannot predict latency percentiles.

## Finding delays

If recognition is slow, compare detected silence, local turn scoring and ASR completion. If a choice is slow, separate Jev from a new Terra request. Check model effort, network latency and observation freshness before changing policy. For delayed desktop input, examine confirmation time, frame changes and native focus checks. For speech, separate first audio from final playback. Batch TTS must finish one phrase before the player can start.

The target is low interaction latency while retaining cancellation and ownership checks. Report results for the exact release and task set. No reference system’s performance or benchmark score is implied.

## Consecutive input checks

Use `DOPPIO_AX_FORM=1 make live-ax-host` on an unlocked Mac with permission for the signed test host to control its disposable child. It focuses a verified empty native field, types a synthetic value, presses Tab, types another value, and checks both exact ranges. The run prints three native event intervals. `DOPPIO_AX_FORM=pointer make live-ax-host` exercises the previous pointer path with the same evidence requirements. A missing focus proof ends that trial before typing. These two local runs use no models, desktop capture or microphone.

For a live form run add `DOPPIO_AX_LIVE=1` and point `DOPPIO_AX_APP` at a verified signed application with `DOPPIO_AX_FORM=1`. The service receives the disposable fixture's own initial and final drawings through the test host. Each of the four provider proposals must match the expected operation, surface and preceding receipt before the scoped test driver may execute it. The driver checks the native readback of both fields. This exercise uses the production service and input primitives but does not exercise the app's screen-capture gate, ASR or audio. Check `stream_completed` separately from the two verified values. An idle service can still have an unconfirmed outcome.

Run `.venv/bin/python -m unittest tests.test_action_stream` for deterministic scheduling, history, cancellation and completion checks. Distinguish simulated receipts, real host effects and complete live sessions when reporting success. `stream_field_continued` counts consumed field continuations. `stream_native_completed` counts exact direct edits that needed no final model request. `task_recalled` counts committed references to earlier tasks. These counters carry no field contents.

## Comparing desktop controller revisions

Run the same [latency harness](../benchmark/desktop_latency.py) against both revisions from the candidate checkout. Use a fresh ignored directory for the older Python package. Install the locked environment first and use compatible dependency versions. The default suite replays nine controller scenarios. Add `--observations` to both commands for timing, conditional waits and local JPEG preparation. Repeat `--scenario` to select individual cases.

```sh
base=$(mktemp -d)
git archive origin/main doppio | tar -x -C "$base"
mkdir -p results
PYTHONPATH="$base:." .venv/bin/python -P benchmark/desktop_latency.py --runs 100 > results/base.json
.venv/bin/python -m benchmark.desktop_latency --runs 100 --baseline results/base.json > results/candidate.json
```

Compare the same delays and attempt counts. Each case reports wall time and totals for decision, planning, constrained resolution, clarification and image calls. In the controller matrix the default simulated inference delays are 40 ms and 150 ms. The script exits with a failure on an unexpected result, any added request in a category or a median increase above `--tolerance-ms` (5 ms by default). It checks p95 from 100 attempts. This tolerance accounts for timer jitter in local replays. It is not a production latency guarantee. Use paired runs on an idle host before interpreting small differences. Include safe refusals in their own category.

The [observation fixtures](../benchmark/observation_replay.py) compare a 150 ms fixed delay to a simulated event 30 ms into a wait, an absent condition, an explicit delay and a timestamped input. The progress case allows 400 ms, changes the view at 30 and 110 ms and sends a heartbeat at 270 ms. Inspecting the intermediate state fails the case. These cases use two scripted planner answers without provider delays. The image cases measure through the first expected proposal with a delayed intent and real local normalization on generated JPEGs. The HTTP transport is replaced. `warm` counts actual reuse. These checks contact no services and cannot measure model accuracy or provider latency.

For instrumented desktop sessions compare `review_image_started` and `review_image_reused`, `condition_wait_ms`, `condition_observed`, `condition_timeout` and `capture_after_input_ms` with submitted requests. Count all `reasoning_submitted` calls including failures. `reasoning_escalation` is a subset of reasoning work, so report it separately.

## Paired controller replay

Run `.venv/bin/python -m benchmark.decision_replay --transitions --runs 2 --decision-ms 376 --reason-ms 1870` to exercise duplicate-window routing, a planned outcome, prompt redraw, explicit preflight refusal, uncertain delivery and superseded result comparisons. Use the same harness with each controller revision. The fixture deliberately makes the full duplicate-window question uncertain and the local question answerable. The result measures the cost of those paths. It cannot predict how often a real model will take either path.

Compare `route_abstention` with `local` and `resolve` to separate the cost of the optional routing hint from a real window decision. The `opening` case publishes a final frame 100 ms after the first modal scan. Check the number of decisions, rebounds, accepted inputs and final document changes alongside elapsed time. Compare a stable dialog separately to expose the cost of waiting for the last paint.

Count failed turns and questions before comparing elapsed time. For a refused proposal, `inputs` counts accepted fixture inputs and `refused` counts discarded proposals. A safe stop after an uncertain receipt is a passing safety test. Compare first receipt and verified completion only on trials that reached the same milestone.

- `foreground_resolved` and `foreground_deferred` distinguish positive local decisions from escalation. `goal_intent_reused` records a result requirement that survived planning. `goal_context_reused` counts subsequent observations in the same turn.
- `dialog_invalidated`, `dialog_rebound` and `dialog_deferred` separate a changed view, a new nomination and fallback to planning. `dialog_denied` and `dialog_scope_missing` identify binding refusals. `button_preflight`, `button_rebound` and `button_rejected` distinguish non-delivery from a new proposal or a failed recheck.
- `goal_native_readback` records a native proof. `goal_transition` records an opportunity to nominate a step. `review_superseded` counts cancelled read-only comparisons. None of these alone establishes end-to-end success.
- `goal_detail` counts read-only comparisons with a magnified local change. Check both correct results and visually similar wrong or partial edits. Report false completions separately from inconclusive results.
- `escalation_route_ms`, `escalation_review_ms` and `escalation_outcome_ms` time constrained resolutions, including interrupted calls. These overlap provider timings. Count the corresponding events without the `_ms` suffix to include failed attempts.

Run `.venv/bin/python -m benchmark.decision_replay --runs 10 --decision-ms 424 --reason-ms 2453` for a synthetic timing comparison. Use the same fixture, delay values and pace on both source revisions. The harness exercises the session, choice gateway, desktop adapter and receipt handling. It supplies fixed decisions, generated frames and synthetic receipts. No provider calls, microphone, screen capture or OS input are involved. Count failures, first receipt and elapsed time separately. A successful replay establishes control flow only. The fixed delays exclude real changes in request size, model quality and app response time.

Run `.venv/bin/python -m benchmark.decision_replay --dialogs` for direct and planned dialog regressions. A disposable document routes each ID to a specific handler. Check the ordered actions and comparisons, the number of changes and any unrelated activations. The matrix varies modal status, rebuilt controls and scan order. Resized or re-encoded results and validation errors should stop with a status reply. Consecutive wizard pages with the same label should finish with one change. When a same-label modal repaints during nomination, check for a fresh stage comparison on the new pixels. Validation feedback must end with a status reply and no second activation. These are scripted controller tests. Verify actual button delivery and final state separately in a browser and a native app.

- `goal_pair_unavailable` records an unusable comparison. `goal_step_compare` counts additional read-only checks of adjacent steps with matching button labels. Count these separately from `goal_compare`, which compares the original view with the result.
- `indexed_buttons`, `dialog_review_combined` and `tool_goal_combined` identify the shared decisions. `dialog_ready` counts early modal observations.
- `style_review_local` records a local scope check. Verify the final native receipt independently. `style_incomplete` records a failed follow-up and `fresh_edit` identifies a new edit after clarification.
- `goal_masked_first` counts comparisons using two post-input frames already observed during control discovery. Compare with `goal_masked_recheck` and the actual number of provider calls.
