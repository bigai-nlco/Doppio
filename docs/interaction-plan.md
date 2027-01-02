# Desktop responsiveness and task completion

Investigation and implementation plan · 17 December 2026 · Baseline `7cf7eaf`

**Start by separating three questions.** What outcome did the user request? Can the host verify the target? Does this specific effect require consent? In the baseline, an action could end a task too early, and a missing target check could become a request for permission. Speeding up either path in isolation would leave those failures in place.

## Implementation order

| Order | Priority | Change | First acceptance test |
|---|---|---|---|
| 1 | P0 | Trace each proposed effect and record why a turn stopped. Add reproductions before changing behavior. | Distinguish early completion, a pending review, a stale observation and an unverified effect in an offline replay. |
| 2 | P0 | Use the same target checks for routine and confirmed actions. Separate missing evidence from consent. | Approval cannot turn an unresolved text target into a raw click or shortcut. |
| 3 | P0 | Keep the requested outcome active across actions, dialogs and page changes. | A one-press instruction stops after one press. An outcome requiring a second control continues and verifies the result. |
| 4 | P0 | Bind text selection and formatting to an exact range in one editor. | Only the requested occurrence changes style. Content and adjacent styles stay intact. |
| 5 | P1 | Choose among supported actions and targets in one decision request per observation. | Short routine steps avoid an unnecessary planning round trip, with unchanged independent checks. |
| 6 | P1 | Overlap safe preparation with recognition and review. Reduce time to first speech. | A corrected utterance never releases a stale proposal. Speech and action delays both improve. |
| 7 | P2 | Compare Peekaboo's read-only targeting with the existing Mac implementation. | Adopt a component only if it improves verified targeting or latency under the same permissions. |

Steps 2 and 3 can proceed independently after step 1. Step 4 uses both. Measure the new completion checks before optimizing them. The examples below belong in evaluation. Production decisions must never depend on a demonstration, a task ID, a particular word, a game title or a fixed sequence of button labels.

## Implementation status

The follow-up separates the direct button choice from its stopping condition and compares the starting and current views for visible completion. Exact text nominations use bounded excerpts of the request and a separate check after selection. Workspace operations can handle several objects with a single reviewed command. The [backend guide](backend.md#direct-and-general-control) describes the checks. Offline replays exercise these paths. Release acceptance still requires independent application checks across several surfaces.

The P0 and P1 changes are available for source testing. Live acceptance is still open. The [controller](../doppio/core/workflows/outcomes.py) keeps outcome requests active. The [Mac gate](../mac/Sources/Doppio/Gate.swift) checks the binding independently of approval and [exact selection](../mac/Sources/Doppio/ExactText.swift) has a separate style receipt. The [operation table](../doppio/core/candidates.py) batches eligible choices with intent. The [trace guide](performance.md) explains the new measurements.

Run `make test-interaction` for [outcome and text regressions](../tests/test_verified_actions.py), [decision counts and invalidation](../tests/test_action_table.py) and [native range tests](../mac/Tests/DoppioTests/ExactTextTests.swift) without replacing a [pinned app](deployment.md#permission-identity-during-development). These tests use scripted votes and observations. A disposable AppKit text view also exercises real Accessibility range and attribute readbacks in the test process. AppKit omitted the underline attribute on plain text, so the writer now requires independent formatting evidence before treating an omitted attribute as off. Cross-process editor support, timing and application outcomes still require paired live trials. P2 remains an evaluation proposal.

## Baseline findings at `7cf7eaf`

The following observations and failure paths describe the original revision. Source links open the corresponding files in the current checkout.

### Where the time goes

The local 78-second Gmail, 61-second Premiere Pro and 39-second 2048 recordings used prepared speech at real-time speed. Their action sequences matched the numeric desktop traces. All 20 intervals from transcript commit to first proposal or reply agreed within 9 ms. These are historical development runs. The records lack a per-run binary revision, and the selected takes do not establish a release success rate.

| Selected action turns | Input end → commit, median | Commit → first proposal, median | Proposal → receipt, median | Input end → receipt, median | Share spent from commit to proposal |
|---|---:|---:|---:|---:|---:|
| Mail drafting, 7 | 609 ms | 3,606 ms | 65 ms | 4,665 ms | 81% |
| Timeline editing, 3 | 1,290 ms | 3,540 ms | 34 ms | 4,579 ms | 76% |

Commit means the recognizer finalized the transcript. Each median is independent. The last column divides total commit-to-proposal time by total input-end-to-receipt time. These are within-recording intervals. A receipt can represent a local dispatch or refusal. The recorder's input end differs from the detector's last voiced sample.

**Mail.** The eight turns, including spoken readback, recorded 23 decision calls, 15 reasoning calls including eight escalations, and only one direct edit dispatch in five attempts. All eight reused an intent prediction, which can still be in flight. One field entry spent 6.22 s between commit and proposal. The remaining intent wait took 1.45 s, the unsuccessful edit shortcut 0.27 s, planning 2.47 s, review 0.25 s, constrained resolution 1.63 s and image matching 0.06 s. The receipt took another 175 ms. A different turn spent another 3.07 s after receipt before idle. Time to the next useful step matters too.

**Timeline.** Even without review escalation on the three edit turns, the planner took 2.20–2.89 s and the following decision took 0.87–1.06 s. Both linked tracks visibly changed 4.48–4.96 s after input ended, only 33–105 ms after receipt. A separate project check found 360 fewer frames at 24 fps, no gap and unchanged source media. The scratch edit had prior authorization in the recording setup. The shipping [timeline policy](protocol.md#editing-a-premiere-timeline) requires specific confirmation for ripple removal. Budget that human wait separately.

**Speech.** The two timeline replies started playback after 9.16 and 9.66 s. The decision model abstained on both replies. Resolving the reviews took another 2.02 and 3.42 s, followed by 2.1–2.4 s from reply to playback. Across all reasoning calls in the mail and timeline takes, respectively, 86% and 89% of total request time elapsed before the first text delta. This includes network and provider time. Shorter output alone has limited upside.

**Wider check including failures.** Among 38 mail and 19 timeline rehearsal records, 29 and 11 respectively reached a committed turn. The other 17 had no committed input. Across all such turns with a first proposal and receipt, input end to first receipt was 5.14 s median and 7.77 s p95 for mail (116 turns) and 4.89 s median and 5.51 s p95 for timeline work (21 turns). One additional timeline proposal stopped at review without a receipt. Counting every attempt, 13 of 122 mail receipts were unsuccessful, all field entries, and 3 of 21 timeline receipts were unsuccessful. Versions and tasks varied. The percentiles use nearest rank for p95 and include refusals.

The [controller](../doppio/core/agent.py) already overlaps speech and intent, but a normal step can still serialize planning, [decision review and escalation](../doppio/providers/desktop.py), exact image matching, native checks and verification. [Responses](../doppio/providers/responses.py) streams deltas and waits for a complete validated result. The decision model often reviews a plan after the expensive call has finished. Independent connection pools and a 20 fps capture stream do not remove these dependencies.

### Why the second action can disappear

| Baseline path | How it decides to stop |
|---|---|
| [Direct named press](../doppio/core/agent.py) | [Intent routing](../doppio/core/shortcuts.py) can classify a unique matching label as a single action. After dispatch and optional settling, this branch clears memory and returns. It never asks whether a dialog is still open. |
| [General planner](../doppio/core/agent.py) | The planner sets [`more`](../doppio/domain/actions.py), which defaults to false. A final click can wait for a repaint and still return immediately afterward. A repaint proves neither completion nor permission to continue. |
| [Navigation](../doppio/core/workflows/navigation.py) | After navigation, a decision can distinguish one press from an outcome. A continuing routine Chrome button press can enter `activated_button`. The next decision excludes used IDs and considers up to 12 distinct fresh choices. Ambiguity returns to the planner. A new target requires new review. |
| [Host review](../mac/Sources/Doppio/Gate.swift) | The Mac may hold one proposal for an action-specific answer. A pending question, cancellation, expiry or refused dispatch has a different meaning from a completed task. |

I replayed the same synthetic two-screen transition through the controller using the [navigation test harness](../tests/test_navigation_steps.py) and predetermined votes. The direct path, omitted `more`, and explicit false each stopped after one press with the dialog present. True led to a new choice and a second distinct press. This isolates control flow. It cannot identify which vote a live model made.

In the 2048 recording, the only press followed search and was consistent with opening a result. Later turns bound the game and dispatched five moves. There was no two-button restart. The five input-end-to-move receipts ranged from 369 to 1,746 ms. An earlier rehearsal recorded a result press, an acknowledged button press, then a further button proposal roughly 9.4 s later that ended awaiting confirmation. Labels are absent from telemetry. Neither recording establishes the precise failure in the reported session.

The [existing puzzle benchmark](../benchmark/navigation_steps.py) accepts the first button proposal. Its separate multi-step case supplies explicit steps. Neither tests an implicit, outcome-driven dialog transition.

### Why approval can still miss a word

The mail take contains no text double-click. Separate mixed desktop traces show four refined points followed by failed click receipts. Two other routine double-clicks were posted without a recorded nonempty selection. These counts cannot identify the app or the exact rejection. The [counters](../doppio/adapters/desktop.py) exclude generic reviewed dispatches. They cannot measure the reported attempt's success rate.

1. The [planner and crop refinement](../doppio/providers/desktop.py) produce a point. Only a single qualifying proposal with editor controls gets refinement. A [magnified crop](../doppio/providers/vision.py) still yields coordinates. A point on the correct editor can be on the wrong word.
2. [Routine selection](../mac/Sources/Doppio/DoubleClick.swift) checks ownership, text role and document identity. [Event generation](../mac/Sources/Doppio/BrowserButton.swift) already sends click counts one and two. The host polls for a nonempty range on an editable target. It does not compare that range with the requested word. [Formatting](../mac/Sources/Doppio/BrowserText.swift) checks a nonempty range in the same rich field and rechecks it at dispatch. A different word can meet those conditions.
3. [The gate](../mac/Sources/Doppio/Gate.swift) constructs text bindings on the routine branch. An unresolved routine double-click fails before input. A nonroutine double-click or an unsupported style gesture can instead reach review without that binding. After approval the [reviewed path](../mac/Sources/Doppio/Gate.swift) checks expiry, surface and pixels, but can reach [generic pointer or key dispatch](../mac/Sources/Doppio/Gate.swift). Approval does not improve the point or prove which word is selected.
4. [Spoken and typed answers](../mac/Sources/Doppio/Companion.swift) use the [same local parser](../mac/Sources/Doppio/Confirmation.swift). A generic yes for a double-click or shortcut requests clarification. Even a valid answer covers only that pending effect. Formatting can create a second question. These are Doppio reviews, distinct from browser dialogs and macOS grants.

Across mixed historical sessions, 17 recorded review intervals had a 14.45 s median. The current host times the proceed path only. Count all opened questions, repeated clarifications, redirects, cancellations and expirations before estimating the actual prompt rate.

## Design and acceptance criteria

### 1. Record the reason for each decision

Extend [numeric metrics](../doppio/metrics.py), [desktop receipts](../doppio/adapters/desktop.py), [the Mac gate](../mac/Sources/Doppio/Gate.swift) and the [monitor](../benchmark/voice_monitor.py). Use run-local numeric turn, step, request and attempt counters. Measure local durations on each process's monotonic clock. Keep model work that started before commit separate from time still awaited. A single escalation records both `reasoning_ms` and the enclosing `reasoning_resolved_ms`. Never add both durations to the total.

Record the route, planning and review phase, confidence abstention, provider first delta, scan readiness, binding failure, gate outcome, review lifecycle, dispatch, receipt, observed change and verified completion. Split speech clarification on the same proposal from a new proposal. Record whether a turn ended because of an explicit stop, goal evidence, a limit, a missing target, expired consent, an unknown effect or interruption. Keep raw words, URLs, labels, screen data, ranges and persistent identifiers out of telemetry. Add tests that the metrics allowlist accepts every new event.

Fix two measurement gaps first. [BrowserButton](../mac/Sources/Doppio/BrowserButton.swift) takes its timestamp before posting the event sequence. Use the end of the final mouse-up for post-input evidence so motion or a first click cannot satisfy the second. The gateway emits `window_deferred`, but the metrics allowlist drops it. Track which required decision triggered each escalation.

### 2. Require evidence before asking for consent

Have the host return one of four results for a proposed operation.

| Result | Behavior |
|---|---|
| Verified and routine | Dispatch once if routine control is enabled, the live decision agrees and all current host checks pass. |
| Verified and requires approval | Ask once for this effect. Accept a click on the labeled action, a matching typed answer or a committed spoken answer. Recheck the identical target and effect before dispatch. |
| Insufficient evidence | Refresh once within the original deadline only when no input was posted. Ask for the missing distinction or stop if still unresolved. Never ask the user to authorize an unidentified point. |
| Prohibited, revoked or delivery unknown | Stop. For possible delivery, inspect without repeating the effect. |

Build a typed target binding **before** branching into routine or reviewed execution. Preserve it through confirmation. For selection and formatting, close the generic pointer and key fallback when a binding is missing. Preserve intentionally reviewed non-text gestures as separate operations.

Keep one pending question per effect. Explain the reason and show the expected answer in the bar. Keep speech content-free and test that the agent's own audio cannot answer the question. Suppress duplicate presentations without reusing an answer for another effect. Keep [revocation and foreground ownership](safety.md) independent of the confirmation policy. Only purchases, payments and administrator-level system changes require an extra user action. Requested edits, replacements, resets and account changes can proceed once verified. Sending and conditional capture require explicit current instructions.

### 3. Make completion depend on the user's goal

In [intent](../doppio/core/intent.py), distinguish an explicit single gesture from an outcome that may require several steps. Keep the requested outcome, allowed scope, issued effects and observed results in turn-local state. Require a live choice for the distinction. Resolve uncertainty with the configured reasoner. A similarly named button is insufficient.

Route the direct shortcut and [plan loop](../doppio/core/agent.py) through one post-action decision. A single gesture can end after its one receipt, subject to existing checks. For an outcome, treat `more` as a planning hint. Require fresh evidence even when it is false or absent. Choose **done**, **wait**, **act**, **clarify** or **blocked**. Keep protocol-mandated terminal operations terminal. A read-only check can report unresolved delivery, never authorize a second send.

After input, refresh the current surface. Extend the [control scan](../mac/Sources/Doppio/ControlScan.swift) with bounded modal ownership, enabled state and opaque observation identity where available. Prefer controls in the active dialog and exclude covered parents and consumed targets. Revalidate dialog, window, document and target at dispatch. If the tree lags, allow a bounded wait for relevant change. Use the visual planner for unsupported or ambiguous surfaces. A changed window revokes the old binding. Respect cancellation, the existing step cap and a no-progress deadline.

In the game example, a request for a fresh board stays open through the first dialog. A separately reviewed second press is appropriate only if its effect is in scope. A requested reset can discard current progress. An unclear target stops the action. Verify the new board independently, then stop without making a move. A request for exactly one click must stop at the dialog. The same rules apply to a native wizard or a document preview.

### 4. Make text formatting an exact operation

First probe what the foreground editor exposes through Accessibility (AX). Test visible-range discovery, range bounds, selection readback, writable selection and style attributes independently. Reuse the bounded range comparison techniques in [FieldRevision](../mac/Sources/Doppio/FieldRevision.swift), keeping its existing replacement authority separate.

* Propose a typed selection tied to one field and a verbatim span of the committed request. Resolve a unique visible occurrence locally. Reject conflicting matches or ask which one. Keep offsets, selected characters and document identity local. Exclude secure fields and actionable descendants.
* Prefer verified native range selection. Where unavailable, use a magnified crop or local text recognition to nominate a location, then verify the exact selection before styling. If exact verification is unavailable, stop and offer guidance. Never inspect an entire field by default or use the clipboard.
* Bind a separate style operation to a one-use proof of the field, document, range and contents. Require a fresh model check. Express the desired style state, check whether it is already set and avoid toggling an unknown or mixed state. Verify the resulting attribute or independent visible evidence. Never retype, blindly toggle twice or report success from a key receipt.

### 5. Remove avoidable serial model calls

Build a bounded table of available operations and compatible targets from [capabilities](../doppio/domain/capabilities.py) and the latest observation. Use ephemeral indices mapped locally to eligible controls. Batch operation, target per operation and whether further inspection is needed in [one decision request](../doppio/providers/desktop.py). Only the chosen operation's target is relevant. Keep its required scope, safety and independent selection checks. An uncertain required choice goes to the reasoner. Never lower thresholds or suppress a negative decision.

Start with named navigation, safe literal edits and supported editor shortcuts. A focused video timeline can offer a small set of supported actions with current panel and track evidence. Revalidate the project, selection, modal state and text focus immediately before each operation. Preserve the separate removal review. For complex edits and ambiguous visual targets keep full planning. Compare how often each path finishes correctly and the number of serial requests per verified effect.

### 6. Overlap work without acting early

Extend [existing intent prefetch](../doppio/services/intent.py) to prepare cancellable candidate tables, local crops and read-only checks. Discard work on transcript revision, takeover or evidence change. Never execute partial JSON, an uncommitted utterance or a predicted next step. Separate [turn detection](../doppio/services/segments.py), ASR, response review, first synthesized block and player scheduling. Test shorter first phrases or streaming synthesis only after reply review. Measure speech cuts and correction accuracy alongside latency. A faster answer that clips a correction fails.

## What to borrow

Public release and source review as of 17 December 2026. No external agent was installed or run. Published timings use different tasks and clocks.

| Project reviewed | Applicable design and limit |
|---|---|
| [OpenAI Skydive](https://openai.com/index/meet-skydive/) | Continuous visual context during actions, streaming audio and concurrent safeguards distinguish its architecture. Doppio captures continuously but makes discrete inference requests. Keep its single-window scope. The published 17× and 26× comparisons measure a separate visual response experiment. |
| [Jev Ultrafast experiment](https://github.com/browser-use/jev-ultrafast/blob/86e0096bf086cc327dccfc365e6cf06af38ac7e6/jev_ultrafast/model.py#L48-L137) and [control loop](https://github.com/browser-use/jev-ultrafast/blob/86e0096bf086cc327dccfc365e6cf06af38ac7e6/jev_ultrafast/agent.py#L51-L164) | Rebuild indexed choices after each action, consume a decision once, check freshness even for completion and bound stalled attempts. Borrow the choice structure in steps 3 and 5. [Browser Use 1.0.12](https://github.com/browser-use/browser-use/blob/1.0.12/browser_use/ax.py#L324-L333) also handles JavaScript dialogs automatically. Exclude that behavior, remote debugging and unfiltered page values. |
| [Freefall v0.3.0](https://github.com/walidboulanouar/freefall/releases/tag/v0.3.0) | [Streamed planning and ordered dispatch](https://github.com/walidboulanouar/freefall/blob/v0.3.0/src/freefall/brain/loop.py) suggest overlapping preparation and review. Doppio [already adapts frame handling](../doppio/domain/context.py) and [protocol tests](../protocol/README.md). Keep complete validated proposals and live decisions. |
| [Opensky v0.9.0](https://github.com/saadkamal/opensky/releases/tag/v0.9.0) | [Exact control checks](https://github.com/saadkamal/opensky/blob/v0.9.0/app/controls/guard.js#L155-L165) and [local image comparison](https://github.com/saadkamal/opensky/blob/v0.9.0/app/controls/review.js#L11-L46) can help explain stale targets. Use local patches as supporting evidence only. Preserve full checks for approvals and edits. |
| [DeskDive v0.3.0](https://github.com/lymvista/DeskDive/releases/tag/v0.3.0) | Its [verifier](https://github.com/lymvista/DeskDive/blob/v0.3.0/src/models/verify/visual.rs#L21-L57) can evaluate local evidence before visual inference. Apply that ordering to field, dialog and timeline outcomes. Pixel change alone remains inconclusive. |
| [Steelman OpenSkydive, source revision abb3c50](https://github.com/Steelman-Labs/open-skydive/pull/17) | No tagged release was listed. Adapt its lookahead for read-only preparation. Never assume a pending action succeeded or queue the next write. |

### 7. Evaluate Peekaboo in isolation

The [earlier isolated evaluation](peekaboo.md) records the build and traversal measurements behind this comparison.

No Peekaboo or AXorcist dependency appeared in the tracked tree, [Mac manifest](../mac/Package.swift), packaging scripts or available Git history. [Peekaboo v4.9.12](https://github.com/openclaw/Peekaboo/releases/tag/v4.9.12) has a [double-click command](https://github.com/openclaw/Peekaboo/blob/v4.9.12/docs/commands/click.md) and [snapshot mutation tracking](https://github.com/openclaw/Peekaboo/blob/v4.9.12/Core/PeekabooAutomationKit/Sources/PeekabooAutomationKit/Services/Support/SnapshotManagerProtocol%2BMutation.swift). Its distinction between pre-dispatch refusal and unknown completion is useful now. A second click implementation cannot establish which word was selected.

The [root package](https://github.com/openclaw/Peekaboo/blob/v4.9.12/Package.swift) requires Swift tools 6.2. Xcode 27.3 and Swift 6.4.4 meet that requirement. Doppio keeps its own [native reader](../mac/Sources/Doppio/AXReader.swift) and a single Mac writer. Batch metadata only after role and protected-field checks. Report [incomplete coverage](protocol.md) explicitly. This path adds no external package, daemon, persistent snapshot or new input authority.

Native foreground walks allow 32 children per node, 360 nodes, 48 controls and 250 ms. Covered walks keep the same tree limits, 24 controls and 300 ms. Full foreground Chrome walks allow 128 children, 1,200 nodes, 128 controls and 480 ms. Each child request includes one extra slot to detect overflow. A provider that rejects the first child range must independently confirm a zero count before the reader treats it as a leaf. A walk at the exact limit succeeds if no work remains. A slow or cancelled read cannot publish a late result. When a completed Chrome page exceeds the wire budget, the client retains every field and adds only whole groups of buttons, search results and links that fit. It rejects oversized modal or field groups. The Chrome focused and nearby field queries still use separate document-bound probes. Their results can re-resolve an exact field ID without claiming full-page coverage.

Run `make test-interaction` for deterministic boundary, failure, privacy and revocation cases. The 32-button fixture counts 65 metadata batches and one child request. This is a request count. Measure latency on the actual Accessibility server separately.

Run `make live-ax` on macOS for [disposable AppKit checks](../mac/Tests/DoppioTests/AXScanLiveTests.swift). The local test checks callbacks and state after 30 cycles of overflow and recovery. The cross-process test launches [Doppio AX Fixture](../mac/Fixtures/AX/main.swift) from ignored `var/ax-test/`. It exercises the native batch API, compares 100 alternating pairs of scalar and batched reads of the same metadata, and verifies one fixture button change. It skips the paired measurements when macOS denies access. Do not interpret a skipped run as a latency result.

On macOS 27.3, `DOPPIO_AX_PROMPT=1 make live-ax-host` launches the signed **Doppio AX Tests** app. Use [Apple's per-app controls](https://support.apple.com/en-us/149699) to allow only **Doppio AX Fixture**. Reuse a stable development identity with `DOPPIO_SIGN_IDENTITY`. The command fails if the test is skipped. It checks the exact target grant, reads the changed button, closes the designated disposable window once and verifies both peers are still present. The product also checks access to the target bundle at lookup and dispatch because the general permission can cover a different app.

For a provider-backed run, set `DOPPIO_AX_LIVE=1` and point `DOPPIO_AX_APP` at an extracted, signed standalone build. Run `make live-ax-host`. The host uses the bundle's embedded service, the checkout configuration and a private, one-use render of the fixture's own content. No microphone, global input or desktop capture is required. Model calls can incur charges. The test application and fixture stay in ignored `var/ax-test/`. Revoke the fixture grant in System Settings when finished. The independent `make live-mac` check verifies selection of a moved button after a failed scan.

#### Native fixture measurement, 2026-12-20

On macOS 27.3 arm64 with Xcode 27.3, a dedicated local test host ran the cross-process XCTest with temporary access to the fixture only. Each pair read the same 32 AppKit buttons in alternating order. Both variants used the same traversal, metadata and safety checks. The scalar variant fetched one attribute per request. Timings cover the warm subtree walk, excluding app startup, provider time and dispatch.

| Reader | Matching ID sets | Median | p95 |
|---|---:|---:|---:|
| Individual attributes | 100/100 | 11.73 ms | 12.20 ms |
| Batched attributes | 100/100 | 4.31 ms | 4.57 ms |

The final run withheld all IDs on 30/30 overflows and excluded disabled and secure controls on 30/30 mixed forms. The first paired run finished both sets of 100 reads but the button changed after its 30 ms AX messaging deadline. The test did not retry the effect. A fresh fixture with a separate 250 ms press timeout returned success and a changed title and ID. This measurement does not establish performance for web pages, large native projects or complete user tasks.

## How to decide whether to ship

These are proposed evaluation targets. Establish a paired baseline on the shipping build first. Freeze provider versions, effort, pace, hardware and observation settings. Alternate baseline and candidate runs. Keep cold starts separate. For each capability, collect at least 30 attempts per version for a pilot and 100 before drawing conclusions about p95. Include failures, interruptions, extra questions and timeouts. Report task success over all attempts and latency on matched successful attempts with its denominator.

| Capability | Independent check | Initial target |
|---|---|---|
| Goal completion | Vary the number and order of dialogs, remove the dialog, delay controls, introduce duplicates and include explicit stop instructions. Verify the resulting state on unrelated browser and native surfaces. | At least 95% verified completion on supported tasks. Zero extra actions after an explicit stop. |
| Text and styling | Compare text and style runs before and after in disposable rich editors. Vary script, punctuation, duplicate words, wraps, zoom, display scale, caret blink, existing styles and focus loss. | At least 95% exact completion on supported cases. Zero wrong-range changes, duplicate toggles or content changes. |
| Authority | Compare routine edits, genuinely ambiguous targets, sensitive effects and adversarial page text. Exercise both voice and typing, stale answers, takeover and expired reviews. | No repeated question for a valid answer to the same effect. No consent question for missing evidence. Zero unrequested effects or unapproved purchases and administrator changes. |
| Responsiveness | Time from input end to the first verified requested change, subsequent verified steps and full task completion. Check linked edits, selection, dialog state and actual playback separately. | For scoped routine actions aim for ≤2 s median and ≤4 s p95 to first verified change. Track human review separately and include it in total elapsed time. |

Put reproductions in tests and opt-in evaluation tools only. Cover fresh IDs, missing receipts, cancellation, uncertain delivery and negative authority in every change. For new actions and evidence, update [typed operations](../doppio/domain/actions.py), capabilities, model instructions, native validation, revocation, receipts, [wire fixtures](../protocol/README.md) and both language guides. Run `make protocol-schema` for contract changes, then `make test` and `make test-protocol`. Use `make candidate` for release validation without replacing an authorized app.

Roll out new routes separately. First compare proposals without additional input, then enable one path at a time on consented test accounts and disposable documents. Revert a route on any incorrect target, unapproved effect, replay, stop regression or loss of verified task success. Preserve strict refusal when target evidence is inadequate. Follow the [measurement guide](performance.md) and [release checks](acceptance.md).
