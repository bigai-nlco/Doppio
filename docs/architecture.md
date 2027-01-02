# Doppio architecture

Doppio is a continuous desktop companion. A task may start in any permitted foreground app. Normal navigation, editing, observation and correction share one controller. An integration adds a bounded operation to that controller when the application offers a more precise interface. Evaluation fixtures stay outside the shipped policy.

[View the architecture diagram](../assets/doppio-architecture.svg) · [Static image](../assets/doppio-architecture.png)

## Ownership

The portable Python service has no host input primitive. The Mac controls consent, scope, capture, interruption, presentation and all OS input. The four inference services use explicit API addresses. For request-based Qwen speech the operator can install an isolated CPU worker with Silero VAD for onset and DoppioTurn v1 mini for turn completion. [Turn detection](turns.md) describes that deployment and its licensing boundary.

```mermaid
flowchart LR
  User --> Panel[Mac session bar]
  User --> Monitor[Local interruption monitor]
  Monitor --> Gate[Native permission gate]
  Panel --> Gate
  Gate --> Writer[Mac input and editor adapters]
  Writer --> App[Foreground application]
  Writer --> Pointer[AgentPointer]
  Pointer -->|Window-bound mouse events| App
  Pointer -->|Posted positions| Glyph[PointerOverlay]
  App --> Capture[ScreenCaptureKit and Accessibility]
  Capture --> IPC[Inherited pipes]
  Panel --> IPC
  Mic[AVAudioEngine] --> IPC
  IPC <--> Controller[LiveSession]
  Controller --> Intent[Utterance and intent]
  Intent <--> VAD[Local detector for batch speech]
  Intent <--> ASR[Qwen3 or ElevenLabs ASR]
  Controller --> Agent[Turn execution]
  Agent <--> Reason[Configured reasoner]
  Agent <--> Choice[Jev or GS1]
  Intent <--> Choice
  Agent --> Desktop[Proposals and receipts]
  Desktop <--> IPC
  IPC --> Gate
  Gate --> IPC
  Agent --> Reply[Playback queue]
  Reply <--> TTS[Qwen3 or ElevenLabs TTS]
  Reply --> IPC
  IPC --> Presentation[Overlays, sound and avatar]
```

## Live execution path

The Mac starts [serve](../doppio/__main__.py) over inherited pipes. [LiveSession](../doppio/runtime.py) owns the current workspace. The [intent service](../doppio/services/live_intent.py) handles new speech while playback is held. A confirmed interruption invalidates pending work. An acknowledgment can resume speech without dropping the task.

[LiveModels](../doppio/providers/live.py) can resolve a single scoped step directly. For longer work the [Live controller](../doppio/core/live/agent.py) consumes typed proposals from a [bounded stream](../doppio/core/workflows/sequence.py). The [workspace adapter](../doppio/adapters/workspace.py) extends the native desktop's observation and receipt handling. Each subsequent step must still bind to the current surface and satisfy review. A conditional wait spends one bounded local observation budget. Repeated waits with unchanged evidence stop before further input.

Programmatic clients can still construct `Session` or `NativeSession` for the single-plan and native action-array interfaces. Their plan decoders have different contracts. All three use the same domain validation and the Mac retains final authority over input. Live session evaluations explicitly select the same controller and model adapter as the desktop process.

## Python packages

The code separates policy decisions from external APIs and process lifetime. The domain package stays independent of the controller and adapters. The `doppio.core` package defines its interfaces in [ports.py](../doppio/core/ports.py) and can run without a provider SDK, Swift or OS input privileges.

| Area | Responsibility | Main entry points |
|---|---|---|
| Domain | Strict event and operation schemas, validated model choices, immutable session settings, application capabilities, bounded conversation | [domain/](../doppio/domain/) |
| [Core](../doppio/core/) | User intent, accessible control resolution, plan execution, risk review, progress checks and target selection | [agent.py](../doppio/core/live/agent.py), [intent.py](../doppio/core/live/intent.py), [selection.py](../doppio/core/live/selection.py), [targeting.py](../doppio/core/targeting.py) |
| Workflows | Bounded delegated operations sharing the same desktop approval path and evidence | [core/workflows/](../doppio/core/workflows/) |
| Session services | Epoch transitions, replaceable jobs, ASR overlap, intent prefetch, interruption and paced playback | [session.py](../doppio/services/session.py), [jobs.py](../doppio/services/jobs.py), [segments.py](../doppio/services/segments.py), [voice.py](../doppio/services/voice.py), [playback.py](../doppio/services/playback.py) |
| Provider clients | Independent HTTP pools, SSE parser, choices, image normalization, realtime speech and detector process management | [gateway.py](../doppio/providers/gateway.py), [http.py](../doppio/providers/http.py), [responses.py](../doppio/providers/responses.py), [choices.py](../doppio/providers/choices.py), [realtime.py](../doppio/providers/realtime.py), [batch.py](../doppio/batch.py) |
| Desktop adapters | Private stdio, observation replacement, one-shot receipts and service probes | [stdio.py](../doppio/adapters/stdio.py), [desktop.py](../doppio/adapters/desktop.py), [doctor.py](../doppio/adapters/doctor.py) |
| Process assembly | Load credentials, compose the live services, bind the desktop sink and select doctor or serve mode | [entry point](../doppio/__main__.py), [runtime.py](../doppio/runtime.py), [speech.py](../doppio/speech.py) |
| Operational tools | Private configuration and opt-in numeric telemetry | [config.py](../doppio/config.py), [metrics.py](../doppio/metrics.py) |

The [backend development guide](backend.md) covers interface contracts, ownership rules, extension examples and checks. Existing integrations can keep importing the public `doppio.runtime.Session`, `doppio.models.Models`, `doppio.actions` and `doppio.speech` APIs. The OSWorld worker uses the same model gateway and typed GUI vocabulary with an isolated guest transport.

## Mac boundary

| Component | Responsibility |
|---|---|
| `main.swift`, `Views.swift` | Launch checks, session panel, menus, overlays and visual state |
| `SettingsWindows.swift`, `Settings.swift`, `ModelSettings.swift`, `Permissions.swift` | Settings dashboard, model service editors, mandatory setup window and links to macOS privacy controls |
| `Companion.swift`, `Bridge.swift`, `ActivityMonitor.swift` | Session lifecycle, task takeover, sensor settings and helper process |
| `WindowDirectory.swift`, `WindowShare`, `BackgroundControls.swift` | Enumerate eligible surfaces, verify presentation and constrain covered buttons |
| `Audio.swift`, `Capture.swift`, `Accessibility.swift` | Voice processing, 16 kHz input, 24 kHz playback, window frames and bounded control labels |
| `Gate.swift`, `RoutineInput.swift`, `BrowserButton.swift`, `Input.swift`, `Adapters.swift` | Consent, scope, desktop dispatch and typed integrations |
| [AgentPointer](../mac/Sources/Doppio/AgentPointer.swift), [PointerOverlay](../mac/Sources/Doppio/PointerOverlay.swift) | The gate owns one pointer. It posts to a validated process and window. A separate panel shows the gesture and ignores mouse input. |

## Continuous control

After setup, app launch automatically starts a keyboard session sharing one eligible window or the filtered Finder desktop when no window is open. The microphone stays off until requested. Routine control defaults on and remembers an opt-out. A pause cancels pending startup. The [window policy](windows.md) uses the foreground view, a previous task or a named background app depending on the committed request. Launch capabilities come from the intersection of installed destinations and registered keys. The foreground UI vocabulary also works in unfamiliar apps. Ordinary app activation and searching need no embedded browser. The [navigation workflow](../doppio/core/workflows/navigation.py) can open a named app by asking for the destination and action scope together in the intent batch without uploading the current document. The public search path can plan a query without pixels, wait for fresh Chrome results and independently check which link fits and whether the user asked to open one.

The [Mac session](../doppio/runtime.py) supplies a streaming computer-use port. The [executor](../doppio/core/workflows/computer.py) accepts a direct choice or consumes an ordered batch. Only the committed task can send an effect. The Mac independently verifies consent, the foreground surface, the control or selection, protected fields, and current user activity before each input. Its approval and revocation rules apply to both paths.

### Structured window decisions

Jev sees a nullable focus prior, the complete eligible window directory in stacking order, and fresh [conversation memory](../doppio/domain/context.py). Temporary choice indices replace native keys. A matching foreground view is preferred for local tasks. A named destination or verified cross-turn reference can select another window. A switch must have its own receipt and a fresh observation before planning from the new surface.

## Latency and cancellation

For an eligible committed multi-step instruction, routing and planning can overlap on an already shared foreground view. A speculative stream owns a private queue. Changing its window list, focus, task context or evidence discards the draft. A spoken partial by itself never starts desktop execution. A speculative request can use provider capacity and upload the currently shared image even if discarded.

1. ScreenCaptureKit requests up to 20 frames per second. A three-buffer queue feeds a serial encoder. One frame waits for acknowledgement. Newer frames replace pending image data. A repeated image can reference the previous bytes for the same app and window.
2. Decision, reasoning, recognition and synthesis have independent reusable connection pools. Slow inference does not acquire the desktop gate or stop mic ingestion. Provider operations have their own deadlines.
3. For request-based recognition, Silero onset holds playback. Desktop work and pending receipts continue until an intent decision changes the task. An empty final releases only the speech hold. A pending native question reserves its next committed answer for the exact action ID. At a plausible pause ASR and VoxTurn run concurrently. The provisional ASR result can start intent classification immediately. Realtime token deltas use an 85 ms stabilization delay. A matching committed transcript reuses the same decision. Revisions invalidate the candidate. The [desktop gateway](../doppio/providers/desktop.py) asks the configured reasoner to resolve outstanding choices if the decision service abstains, stalls or returns invalid predictions. A resolved choice still needs the usual authorization checks. Cancellation retires both requests.
4. A live choice can directly select a unique visible control or a retained annotation edit. Other work uses a streamed, validated plan followed by a batched decision and risk check. A reply can start synthesis while a desktop receipt is pending. Speech onset holds playback. Only the committed intent may cancel or change the writer. When playback is all that remains and a new command is admitted, a missing relation to a finished task can no longer drop the command. The 256 ms audio pre-roll and remaining speech stay with the recognizer. A committed correction starts a new turn with retained document state and references to earlier accepted turns. The controller tags the interrupted request and any uncertain dispatch. Local annotation and simultaneous spoken explanation receive a joint fit and safety review. A simple correction to a single retained mark can use the live decision service directly.
5. The Mac timestamps captured pixels and the last input event on one host clock. After a successful receipt, the controller checks the latest image and its last distinct change, including changes received before the receipt. It respects the selected pace, bounds the wait and stops on missing evidence. A receipt confirms local dispatch or adapter readback. Only independently verified application state can establish the final effect. See [screen evidence after input](protocol.md#screen-evidence-after-input).
6. Local stop revokes authority at the Mac before any network round trip. The server invalidates the active turn, cancels outstanding work, and ignores late provider responses and mismatched receipts. A delivered click or Apple event can still complete.

This is asynchronous coordination of discrete multimodal API requests. It does not provide a continuous end-to-end audio/video model, guaranteed transactional GUI writes or automatic recovery of unknown external effects. See [safety](safety.md), [the protocol](protocol.md) and [release checks](acceptance.md).

### Continuous interaction

[The movement loop](../doppio/core/workflows/delegation.py) admits only one outstanding input for an observed state. Once a post-input view arrives, read-only inference overlaps the quiet interval and requested pace. A different image revision invalidates the read even if the pixels later return. Focus, document, activity and delegation must still match at delivery. The decision service checks readiness and each offered movement independently in one batch. Only a confident positive choice on a ready view can move. Explicitly excluded movements stay excluded during resolution. Repeated misses trigger a bounded cooldown before another fast decision.

[The proposal stream](../doppio/core/workflows/sequence.py) separates predictable parts of the request from decisions that need a future view. One reasoning response may supply several actions, each with a new binding, risk review and receipt. Review can run while the provider finishes a proposal stream. A form edit also waits for a valid terminal response. See [execution and measurement](../benchmark/browser_use/README.md#evidence) for how to distinguish concurrent review, concurrent dispatch and several receipts from one completed plan.

## Optional Chrome writer

The [Chrome extension and native host](../browser/README.md) provide a two-phase
input path in the separate Live build. The Mac retains control of window binding,
consent, stop and cancellation. Chrome validates the document and visible target,
posts a fixed CDP operation and returns scoped evidence. The controller joins
that evidence with the screen and asynchronous control scans. The commit check
rejects a changed parent, form, role, type, field occupancy or selection state,
even when the pointer and accessible name still match. Deferred semantic
steps can reuse a single reasoning stream after each verified transition.
The browser receives no model-generated code and exposes no network port.
