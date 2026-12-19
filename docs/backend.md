# Backend development guide

## Composition and dependency direction

`python -m doppio` owns the process boundary. The entry point validates [configuration](models.md) once. It creates a [Models](../doppio/providers/gateway.py) instance in an async context, starts service diagnostics or a private stdio loop, then releases the role-specific connectors and detector worker on exit. `AsyncExitStack` also unwinds partial startup. The launcher passes no endpoint secrets in protocol commands.

[Session](../doppio/runtime.py) assembles a [SessionController](../doppio/services/session.py) from the provider gateway, a Qwen speech implementation, a message sink and a numeric metrics sink. Controller state is confined to a single asyncio event loop. A fresh immutable [Settings](../doppio/domain/context.py) is created at the start of each epoch. A turn receives a frozen [Work](../doppio/core/workflows/context.py) context with access to the policy, desktop, presenter and session conversation. Only the transport layer needs credentials.

| Contract | Implemented by | Consumer |
|---|---|---|
| `Reasoning`, `Decisions`, `Policy` | Responses and Choice adapters composed by Models | Plan loop, intent classification, visual selection, guest policy |
| `Voice` | QwenVoice | Recognition and playback services |
| `TurnDetector` | Detector process client | Batch speech segmentation |
| `Desktop` | NativeDesktop | Direct controls, ordinary planning and delegated workflows |
| `Presenter` | SessionController | Replies, retained overlays and ownership checks |

The `doppio.core` package owns the turn loop and workflows. Its [protocol classes](../doppio/core/ports.py) define the minimum interface for each consumer. `Policy` combines the two decision interfaces and adds plan selection. Shared implementation uses inheritance where one invariant spans multiple implementations. All typed messages, provider configurations and proposed actions derive from the [strict schema](../doppio/domain/schema.py). `Responses` and `Choices` derive from the deadline-bound [JsonProvider](../doppio/providers/http.py). Each client owns its wire payload and response semantics.

## Request paths

### Decision recovery

The desktop `serve` process uses [DesktopModels](../doppio/providers/desktop.py). The base gateway keeps provider diagnostics and independent benchmark measurements separate. The desktop limits the first choice request to 1.4 seconds for text or 2.5 seconds with an image, subject to the configured provider deadlines. Timeouts, invalid responses and low confidence on required choices invoke the configured reasoning API. A direct decision retains explicit restrictions. For a plan from Terra, Jev can corroborate the proposal in one batch. A disagreement on the chosen action goes to a separate constrained Terra call before dispatch. Only disputed or unresolved decisions that affect the selection need resolution. A malformed final answer stops the step.

A single planned click, key, press or typing action on a visible surface needs a check of the immediate target, scope and safety. The click review includes an overview and a magnified detail from the same frame. The coordinates still refer to the original. With one candidate there is no ranking question. An unverified target may receive one new plan on changed pixels before any dispatch. A single silent pause performs no input and needs no review.

The [turn loop](../doppio/core/agent.py) keeps six recent operations in the planner context. Starting at step seven of continuous control, `turn_steps_left` counts the current step and remaining opportunities to observe and act. A verified single insertion or a silent completion on a fresh post-input view can end the turn without another decision call. The controller records `silent_finish` for that path and `turn_step_limit` if the turn runs out of steps with work still pending.

The reasoner receives the same task evidence and candidate descriptions without probability scores. The only valid result is a flat JSON object with exactly the outstanding keys and one permitted value per key. The user message must explicitly request JSON for this response format. Recovery cannot supply new tool arguments. The private session records numeric `reasoning_escalation`, `reasoning_resolved_ms` and `decision_unavailable` events when measurement is enabled. The [live threshold check](../benchmark/decision_recovery.py) uses an isolated process and never changes operator configuration.

### Direct and general control

The [window selector](../doppio/core/workflows/windows.py) adds target and visibility choices to the existing intent request. It exposes numbered app names to the model and keeps the window keys on the private pipe. Unresolved choices use the same fallback. A lone optional routing miss on an admitted command can proceed directly to general planning. Only the committed request may bind a target. See [window selection](windows.md).

[Direct choices](../doppio/core/shortcuts.py) join the intent batch. Registered launches and unique named buttons share a scope check with the [operation table](../doppio/core/candidates.py). It offers indexed field and literal pairs or supported tools from the current workspace. Unrelated labels, IDs and pixels stay out of this request. A nomination still needs a committed command. A field edit or tool receives separate field or visual review. Removal stays out of the table. A missing required vote for the chosen operation goes to constrained resolution. Unused target votes cannot trigger extra calls.

[Intent prefetch](../doppio/services/intent.py) can prepare these choices during recognition. Revised speech, interruption or changed evidence invalidates a prediction. Check the window, image, controls and workspace again after awaiting a prediction and before dispatch. If a control scan arrives during an ambiguous first window choice, the controller can resolve the window once more using the new evidence. A bound window never moves through that path.

When exactly one editor candidate is visible, the [operation table](../doppio/core/candidates.py) offers a bounded choice of quoted passages or single tokens from the request. The decision must identify a complete literal and selection or style operation. A compound instruction qualifies only when an additional vote confirms that selecting and styling the same passage fulfills the entire request. Before selection, the reviewer checks the requested operation and editor without requiring an existing highlight. The Mac locates the range and verifies it. A second decision checks the exact requested style after native selection readback. A table miss can go to planning without a second shortcut attempt.

A coordinated phrase can describe multiple objects of one tool operation. Only a known workspace command is eligible for that shortcut. The model must confirm that one operation covers the entire request. The controller resolves missing tool choices together and supplies the command meaning to the visual reviewer. A repaint before dispatch can trigger one fresh review of that same command if the foreground surface, workspace and controls still match. This path never runs after dispatch. Run `make test-interaction` to check the call sequence with offline votes.

The intent request contains no pixels. If the view repaints while an admitted command is being classified, [DirectChoices](../doppio/core/shortcuts.py) can wait up to 400 ms for a current control scan. Reuse only a nominated tool on the same workspace with matching controls or the same literal and operation in a uniquely identified editor. Review the latest image independently. A repaint during review discards the first vote and permits at most one fresh review before dispatch. A denied request cannot enter this path. A partial literal or style nomination can send the outstanding finite choices to the configured reasoner together.

The general planner can also finish after the window repaints. Before the first visual review, [editor review](../doppio/core/workflows/editing.py) checks the capture clock, foreground window and latest control scan. It waits up to 350 ms for a missing scan. Only a single silent proposal for a known workspace command or a verbatim selection in the same uniquely identified editor can move to the new image. The reviewer receives the current image with a fresh proposal. The controller discards the old plan’s memory and checks the editor identity again after review. Coordinates, arbitrary shortcuts, approvals and prior votes never transfer. The Mac still verifies exact selection and any requested style.

After native range readback, a highlight and toolbar can appear in separate frames. [SelectionView](../doppio/core/workflows/editing.py) accepts a newer capture for the style review only on the same uninterrupted surface with the same editor identity. The native selection proof is still required. Neither the proof nor the prior selection can authorize a second selection.

The [turn goal](../doppio/core/workflows/outcomes.py) distinguishes a single gesture, a state to reach and a larger sequence. The direct button route asks for the stopping condition separately from the control choice. For an outcome, observe the same surface after input, remove consumed controls and independently review the next step or completion. The planner’s `more` flag cannot establish success. The step limit and a 12-second deadline after the last observed action bound progress. A changed surface, unknown delivery or duplicate input stops the attempt. Newly visible buttons are compared against all previous steps, so returning parent controls do not look like a fresh dialog.

When a continuation has no nominated button or active modal, the controller can compare the original and current view. The paired image is used only for a read-only completion decision. A positive decision requires fresh matching pixels and control data at return. An inconclusive comparison cannot be overruled by a terminal proposal on that same view. Ordinary planning can inspect what remains. No operation can be dispatched using coordinates from the paired image.

An outcome waits for 120 ms without a distinct repaint. A pixel change or a change to the service, workspace or control identities invalidates a pending comparison. The comparison uses no control indices, so a scan that only reorders the same controls leaves the evidence valid. A second read-only comparison requires the same uninterrupted foreground surface. Its 350 ms scan budget includes waiting for 120 ms of stable pixels. Heartbeats leave this interval unchanged. Both comparisons, including time waiting for providers, share the original 12-second outcome deadline.

The second comparison can only finish the goal or stop for clarification. Reverted images, a new modal, stale capture time, loss of authority and a safety denial stop recovery. The controller never seeks a second opinion about the same inconclusive image. Numeric diagnostics distinguish a changed image or scan, missing comparison image, continued animation, timeout and inconclusive verdict. They contain no request text or screen data.

[Selection](../doppio/core/selection.py) separates a verified effect from an unresolved proposal. Only purchases and privileged system changes carry a request for human approval. The planner cannot populate the private scope fields. A new visual review can retain a restriction but cannot inherit an approval. Explicit checks on the requested send, conditional capture and linked removal are binding. A missing vote may go to the configured reasoner, while a denial blocks the effect.

A user span is admitted only after intent routing. Direct control selection requires a unique current Accessibility identifier. The general loop builds a snapshot, derives the allowed operations from mode, selected application and presentation state, requests a plan, asks the decision service to review it, and validates the selected operation again before release. Ordinary input receives a random request ID and waits on exactly one future. The helper cannot invoke CGEvent, Apple Events or privileged scripts.

### Recovering before input

[Window routing](../doppio/core/workflows/windows.py) asks about visibility in the existing intent request. `inspect` preserves focus, `prefer` tries a named button while covered and `present` allows showing the target for a gesture, edit or guidance. Only committed tasks with desktop control can present a window.

The desktop adapter accepts a new scan of the same unique, enabled, nonmodal control on the uninterrupted surface. The Mac independently rechecks the live element. For a visibility change the controller discards the old plan and control IDs. It waits for the new image and controls and recomputes available operations. A foreground switch additionally needs its matching receipt. One new review is allowed per unissued step within the earlier of the observation and goal deadlines. History, consumed effects and the goal deadline survive the change. The next comparison starts on the new surface.

Local review failures and [native refusals](protocol.md) are separate from an issued effect. Only successful dispatch advances repeat detection. An uncertain result ends the attempt. Numeric metrics include `input_revalidated`, bounded `input_*` reasons, `delivery_*`, `recovery_background`, `recovery_present`, `recovery_refresh`, `recovery_ms` and `recovery_dispatched`. See the [offline controller replays](../tests/test_input_recovery.py) and [isolated Mac checks](../mac/Tests/DoppioTests/InputRecoveryTests.swift).

### Navigation and reaction checks

The [navigation workflow](../doppio/core/workflows/navigation.py) derives nested editor availability from the parent service. It reuses a matching tab, asks if the current browser page is unidentified, or launches the parent once and waits for its buttons. The Mac resolves the chosen label again at dispatch. Verification checks the editor state on the same surface after observing a change in pixels. A timeout produces a question and never invokes a second click or a standalone editor link. For editing, a `fill` proposal binds each insertion to a specific visible empty field. The Mac rechecks ownership before each entry and reads the resulting length. When screen evidence times out during an ordinary continuous turn, the controller can request one reviewed question. It supplies no screenshot, keyboard event or control ID to that recovery request. The original operation stays unconfirmed.

Use `Desktop.settle` after a successful input that needs a visible response. It consumes the dispatch timing once and rescans the latest frame before waiting. The adapter stores the latest pixels and the metadata of the last distinct change. A stream of heartbeats cannot displace that evidence. Keep `next_frame` for observations without a preceding native input, such as the first frame of a new lease. See the [wire rules](protocol.md#screen-evidence-after-input), [controller race tests](../tests/test_settling.py) and [Mac timing tests](../mac/Tests/DoppioTests/FrameTimingTests.swift).

Move, target, seek and gesture operations are [bounded workflows](../doppio/core/workflows/). Every desktop effect requires a live model decision and crosses the native gate. Target tracking uses visible connected components. For an isolated object, a measured color and shape drive a fresh model choice. The local mapper uses that object's current center. With multiple objects the selector receives each candidate's normalized center, shape and RGB color. After three consecutive uncertain observations it stops. No target coordinate passes from the benchmark to the runtime. See [the evaluation protocol](../benchmark/README.md).

### Literal edits and guidance

In a continuing conversation, a request to put text in a field is an instruction even when it includes the entire passage. Standalone material supplied for a dictation task stays on the restricted content path. If speech recognition places a comma immediately after an entry verb, the model can choose either the full suffix or the excerpt after the pause. Internal punctuation and quoted literals are preserved. The presence of a verb or delimiter alone never authorizes an edit.

When no table was available for a single ordinary edit, [direct editing](../doppio/core/workflows/direct_edits.py) offers Jev a bounded choice of visible field labels and verbatim excerpts from the committed request. The first vote has a 700 ms budget and requires at least 0.90 confidence or the configured threshold, whichever is higher. A separate review checks the field, exact words, scope and safety. An accepted insertion needs no generated reply. Ambiguity or a missed deadline returns the request to Terra for planning. An explicit safety refusal stops the edit.

The [scope checks](../doppio/core/scope.py) can restrict a clear how-to question to guidance. If visual inspection cannot locate a proposed pointer, Terra can offer a reviewed explanation or ask one question without displaying the mark. A safety refusal cannot trigger that recovery.

### Verifying a named insertion

The command panel can retain keyboard focus while another app owns the foreground window. For a process-directed edit, the Mac can accept its own panel as the temporary focus holder only when Chrome still identifies the same focused field and current document. A competing application or different field fails the check.

If the native writer explicitly reports that a single routine fill failed before any input, the controller can inspect the form again. When the model sees a caret already in the unique, unobstructed target, the controller requests a newer frame and independent review of the same field ID and text. That path never presses Tab. A different field, selection, popup, changed page, conflicting decision, missing receipt or second refusal stops recovery. An uncertain or possibly delivered write cannot enter this path.

The Mac can confirm the exact inserted range in a named Chrome editor or report positional evidence from the caret and field length. Only an exact native readback with supported selection editing can enable a [reviewed revision](protocol.md#named-fields-and-revisions).

If every chunk of a final routine `insert` was posted with focus intact but the caret or length check failed, [visual verification](../doppio/core/workflows/editing.py) waits up to 900 ms for a newer observation on the same foreground surface. Pixels must have changed since dispatch. Terra receives cropped before and after images without the target string or task history and has four seconds to transcribe the addition. The controller compares the returned text exactly and rechecks the service and unique editor label. A match ends the turn. An inconclusive result can trigger a question. Neither outcome can authorize another write.

### Manual directions

The [movement workflow](../doppio/core/workflows/delegation.py) separates the requested arrow from the visual check for a playable board. An uncertain board goes to the reasoner. A confirmed obstruction blocks input. If Chrome animates during that check, the controller can refresh the frame within eight seconds on the same foreground surface only for service `other`, with at least two matching page-bound button or link IDs and no field controls. The [native gate](safety.md#authority) still checks every move.

### Voice and interruption

One ASR queue belongs to a session epoch. An old service callback cannot write into its replacement. The [turn segmenter](../doppio/services/segments.py) retains pre-roll, accumulates speech, and starts independent recognition and endpoint scoring jobs. Every revision has a ticket. A resumed utterance cancels the outstanding candidate and clears the speculative intent. A rejected or unaddressed transcript never enters the planning history. User submission and voice onset both invalidate older work.

During a current game lease, the [intent cache](../doppio/services/intent.py) can shorten a batch pause for an already resolved arrow. It requires an exact one-word transcript of at most eight characters, a foreground target and no pending question. The segmenter requires at least 448 ms of silence, at most 1,100 ms of speech and a VoxTurn invalid score below 0.2. The hint never dispatches input. Only a committed turn can request a key.

The [playback service](../doppio/services/playback.py) caps individual blocks at 80 ms and aims for 400 ms of queued audio. It closes the provider generator on cancellation, including a prefetched next phrase. The Mac player independently flushes queued audio on turn invalidation. Actual audible delay depends on device buffering. [Speech setup](turns.md) explains the detector and audio profiles.

### Background observation

Only the explicit proactive option starts the [observation policy](../doppio/services/observation.py). The initial static scene waits one configured interval. A changed view becomes eligible after 550 ms of stability and a second of user inactivity. A 150 ms local check does not send additional images to a model. Guidance requests are separated by at least `runtime.proactive_seconds` (12 seconds by default). Work, speech and playback jobs defer a request. If the view changes during inference the reply is discarded. Foreground commands preempt background work. Guidance remains subject to the same model validation and grants no desktop write authority.

## Failure and retry policy

| Failure | Response |
|---|---|
| Invalid or oversized input | Disarm the session. Terminate on an oversized pipe record to avoid interpreting fragments. |
| Truncated reasoning stream, refusal or unsupported operation | Discard the step. Never dispatch a partial plan. |
| Completed but malformed plan | Record `invalid_plan`. In an active visual control turn, a view under six seconds old may receive one format correction with a four-second deadline. Recheck the view and apply normal selection. Never send back the invalid output. |
| Low-confidence prediction | Abstain. A matching prefetch is consumed once. Direct control ambiguity can defer to full planning. |
| Changed app, invalid window or expired evidence | Reject before the desktop request. The host independently rechecks focus and scope. |
| Missing detector, failed recognition, [stalled batch audio](turns.md#timing-and-interruption) or audio backlog | Notify the client and disarm. Keep the local stop independent. |
| Declined action or expired receipt | End the step and request inspection. Preserve unresolved effects. |
| Missing Chrome or unchanged page after a site launch | Exclude unavailable destinations. Wait for changed Chrome pixels before planning further browser input. Stop on timeout. |
| Replaced job still exiting | Revoke its ownership immediately. Supervise cleanup until completion without publishing stale status. |

The [job registry](../doppio/services/jobs.py) holds strong references to retiring tasks until completion. Each side-effect path checks that the submitting task still owns the work slot. A callback from a superseded task cannot revoke its replacement. Offline tests intentionally delay cancellation and replay receipts to exercise these invariants.

## Extending the system

- To add a provider, implement the relevant protocol, use an isolated role-specific connection pool, validate complete payloads, emit only approved numeric timings and wire the adapter at the composition root. Add a parser test, cancellation test and an opt-in live check.
- To add a desktop capability, define a bounded [action](../doppio/domain/actions.py), register its availability in [capabilities](../doppio/domain/capabilities.py), document it in the model instructions, and implement the host-side approval, execution and readback. Test denial, target changes and duplicate receipts. Do not add generated code to an action.
- To add a host, implement the [pipe protocol](protocol.md), sensor ownership, protected-input handling, foreground validation, independent stop and a single trusted writer. Keep guest benchmark input isolated from the desktop.

Use `make test-core` for offline transport and controller checks, `make test-mac` for the native client, and `make live` and `make live-mac` for opt-in model checks. The [backend regressions](../tests/test_backend.py) cover lifecycle and trust boundaries. [Deployment](deployment.md) includes the packaging process.
