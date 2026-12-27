# Measuring responsiveness

A voice request can spend time in speech detection, transcription, model calls, native validation and the target application. Pick an observable start and finish before comparing runs. Use a monotonic clock within each process. Never subtract a Python timestamp from a Mac timestamp.

For SGLang-Omni, `asr_ready_ms` measures socket setup through the server acknowledgement. `asr_first_partial_ms` runs from the server's speech-start event to the first nonempty hypothesis. `asr_finalize_ms` runs from the speech-stop event to the final transcript. This last metric excludes the server's end pause. To measure perceived delay, replay identical 16 kHz clips at their native rate, timestamp the final input sample and the client's committed utterance, and count split, empty and missing results. Separate time to first PCM from audible device playback.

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

Run `.venv/bin/python -m benchmark.decision_replay --dialogs` for direct and planned dialog regressions. A disposable document routes each ID to a specific handler. Check the ordered actions and comparisons, the number of changes and any unrelated activations. The matrix varies modal status, rebuilt controls and scan order. Resized or re-encoded results and validation errors should stop with a question. Consecutive wizard pages with the same label should finish with one change. These are scripted controller tests. Verify actual button delivery and final state separately in a browser and a native app.

- `goal_pair_unavailable` records an unusable comparison. `goal_step_compare` counts additional read-only checks of adjacent steps with matching button labels. Count these separately from `goal_compare`, which compares the original view with the result.
- `indexed_buttons`, `dialog_review_combined` and `tool_goal_combined` identify the shared decisions. `dialog_ready` counts early modal observations.
- `style_review_local` records a local scope check. Verify the final native receipt independently. `style_incomplete` records a failed follow-up and `fresh_edit` identifies a new edit after clarification.
- `goal_masked_first` counts comparisons using two post-input frames already observed during control discovery. Compare with `goal_masked_recheck` and the actual number of provider calls.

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
| Interruption | New speech onset | Eligible output held, then continued or canceled after classification. Immediate mode cancels at onset. |
| Task completion | Initial instruction | Independently verified result in the target application |

A frame change can be unrelated to the request. Check the actual controls, pixels or saved document. A cleared playback queue cannot establish what a listener heard. Include failures, corrections, and first-use warmup when presenting end-to-end times. Report sample counts, p50 and p95 with the chosen hardware, provider settings and measurement window.

## Diagnostics

- For one development launch, run `make measure-next-start`, then reopen the development app. Use `.venv/bin/python -m benchmark.voice_monitor var/metrics/desktop.jsonl` to summarize numeric events. [Deployment](deployment.md#operations) covers standalone logging.
- `make reaction RUNS=5` measures repeated visual targeting through the packaged service. This spends API credits. Reanalyze the timestamped file with `.venv/bin/python -m benchmark.latency path/to/runs.jsonl`. Preserve failed attempts.
- The [moving target](../benchmark/README.md#moving-target) measures actual browser input. Its clock includes browser rendering and event delivery. Keep it separate from the controller measurement.
- [OSWorld](osworld.md) measures guest task outcomes. Host boot time, model time, simulated-user steps and evaluator time have different boundaries.

For [workflow feedback](interface.md#workflow-feedback), `workflow_supplied` counts planning attempts with phase names, including requested lookups. `workflow_aligned`, `workflow_partial` and `workflow_disjoint` count comparisons after verified completion. Their sum can be smaller than the number of attempts. `workflow_resumed` counts automatic recoveries after a withheld method matches again. `workflow_review_required` counts foreground tasks closed for review after a supplied method and an input proposal. These tasks earn no alignment score. A match alone gives no estimate of improvement over a run without memory. Use the [paired Chromium tasks](../benchmark/README.md#multi-step-memory-comparison) to check page state, completion, steps and usage together.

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
