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
  App --> Capture[ScreenCaptureKit and Accessibility]
  Capture --> IPC[Inherited pipes]
  Panel --> IPC
  Mic[AVAudioEngine] --> IPC
  IPC <--> Controller[Session controller]
  IPC --> Scene[Session perception]
  Scene --> Intent
  Scene --> Agent
  Scene --> Tasks
  Controller --> Intent[Utterance and intent]
  Intent <--> VAD[Local detector for batch speech]
  Intent <--> ASR[Qwen3 or ElevenLabs ASR]
  Controller --> Agent[Turn execution]
  Agent <--> Reason[Terra]
  Agent <--> Choice[Jev or GS1]
  Intent <--> Choice
  Intent <--> Reason
  Intent -->|Interruption decision or ordered intents| Controller
  Controller <--> Tasks[TaskManager]
  Agent --> Desktop[Proposals and receipts]
  Desktop <--> IPC
  IPC --> Gate
  Gate --> IPC
  Agent --> Reply[Playback queue]
  Reply <--> TTS[Qwen3 or ElevenLabs TTS]
  Reply --> IPC
  IPC --> Presentation[Overlays, sound and avatar]
```

## Python packages

The code separates policy decisions from external APIs and process lifetime. The domain package stays independent of the controller and adapters. The `doppio.core` package defines its interfaces in [ports.py](../doppio/core/ports.py) and can run without a provider SDK, Swift or OS input privileges.

| Area | Responsibility | Main entry points |
|---|---|---|
| Domain | Strict event and operation schemas, validated model choices, immutable session settings, application capabilities, bounded conversation | [domain/](../doppio/domain/) |
| [Core](../doppio/core/) | User intent, accessible control resolution, plan execution, risk review, progress checks and target selection | [agent.py](../doppio/core/agent.py), [intent.py](../doppio/core/intent.py), [selection.py](../doppio/core/selection.py), [targeting.py](../doppio/core/targeting.py) |
| Workflows | Bounded delegated operations sharing the same desktop approval path and evidence | [core/workflows/](../doppio/core/workflows/) |
| Session services | Epoch transitions, replaceable jobs, ASR overlap, intent prefetch, interruption and paced playback | [session.py](../doppio/services/session.py), [jobs.py](../doppio/services/jobs.py), [segments.py](../doppio/services/segments.py), [voice.py](../doppio/services/voice.py), [playback.py](../doppio/services/playback.py) |
| [Saved memory](interface.md#saved-memory) | User-approved notes for questions, optional intent matches and verified workflow phases for planning | [Commands](../doppio/core/saved_memory.py), [validation](../doppio/domain/saved_memory.py), [local storage](../doppio/adapters/saved_memory.py) |
| [Session memory](backend.md#session-memory) | Task status for routing, ranked context for planning, versioned events and short-lived visual recall for questions | [WorkingMemory](../doppio/domain/memory.py), [context selection](../doppio/core/memory.py), [visual window](../doppio/core/workflows/visual_memory.py) |
| Task management | Goal admission, versioned requirements, stage planning, evidence, explicit queue selection, interruption checkpoints and idle review | [TaskManager](../doppio/services/tasks/manager.py), [TaskBook](../doppio/domain/tasks.py), [TaskPlan](../doppio/domain/planning.py), [resume checks](../doppio/core/workflows/task_review.py) |
| Provider clients | Independent HTTP pools, SSE parser, choices, image normalization, realtime speech and detector process management | [gateway.py](../doppio/providers/gateway.py), [http.py](../doppio/providers/http.py), [responses.py](../doppio/providers/responses.py), [choices.py](../doppio/providers/choices.py), [realtime.py](../doppio/providers/realtime.py), [batch.py](../doppio/batch.py) |
| Perception | Latest shared view, control inventory, bounded change history and revocable waits | [service](../doppio/services/perception.py), [snapshots](../doppio/domain/perception.py), [review evidence](../doppio/core/evidence.py) |
| Desktop adapters | Private stdio, host messages, dispatch, one-shot receipts and service probes | [stdio.py](../doppio/adapters/stdio.py), [desktop.py](../doppio/adapters/desktop.py), [doctor.py](../doppio/adapters/doctor.py) |
| Process assembly | Load credentials, compose the live services, bind the desktop sink and select doctor or serve mode | [entry point](../doppio/__main__.py), [runtime.py](../doppio/runtime.py), [speech.py](../doppio/speech.py) |
| Operational tools | Private configuration and opt-in numeric telemetry | [config.py](../doppio/config.py), [metrics.py](../doppio/metrics.py) |

The [backend development guide](backend.md) covers interface contracts, ownership rules, extension examples and checks. Existing integrations can keep importing the public `doppio.runtime.Session`, `doppio.models.Models`, `doppio.actions` and `doppio.speech` APIs. The OSWorld worker uses the same model gateway and typed GUI vocabulary with an isolated guest transport.

## Mac boundary

| Component | Responsibility |
|---|---|
| `main.swift`, `Views.swift` | Launch checks, session panel, menus, overlays and visual state |
| [TaskPanel.swift](../mac/Sources/Doppio/TaskPanel.swift) | Live task list, return preferences and opt-in restoration of saved guidance tasks |
| `SettingsWindows.swift`, `Settings.swift`, `ModelSettings.swift`, `Permissions.swift` | Settings dashboard, model service editors, mandatory setup window and links to macOS privacy controls |
| `Companion.swift`, `Bridge.swift`, `ActivityMonitor.swift` | Session lifecycle, task takeover, sensor settings and helper process |
| `WindowDirectory.swift`, `WindowShare`, `BackgroundControls.swift` | Enumerate eligible surfaces, verify presentation and constrain covered buttons |
| `Audio.swift`, `Capture.swift`, `Accessibility.swift` | Voice processing, 16 kHz input, 24 kHz playback, window frames and bounded control labels |
| `Gate.swift`, `RoutineInput.swift`, `BrowserButton.swift`, `Input.swift`, `Adapters.swift` | Consent, scope, desktop dispatch and typed integrations |

## Continuous control

After setup, app launch automatically starts a keyboard session sharing one eligible window or the filtered Finder desktop when no window is open. The microphone stays off until requested. Routine control defaults on and remembers an opt-out. A pause cancels pending startup. The [window policy](windows.md) uses the foreground view, a previous task or a named background app depending on the committed request. Launch capabilities come from the intersection of installed destinations and registered keys. The foreground UI vocabulary also works in unfamiliar apps. Ordinary app activation and searching need no embedded browser. The [navigation workflow](../doppio/core/workflows/navigation.py) can open a named app by asking for the destination and action scope together in the intent batch without uploading the current document. The public search path can plan a query without pixels, wait for fresh Chrome results and independently check which link fits and whether the user asked to open one.

A routine candidate carries a private attribute set after validation. The Mac independently checks the current control and binding. An unresolved routine text double-click stops before input. Consequential actions use a [typed or spoken question](protocol.md#answering-an-action-question). A model cannot add authority to its JSON output. The [authority guide](safety.md) describes exceptions and revocation.

### Structured window decisions

The controller converts the current Accessibility scan into a short list of eligible operations. For a form, the decision API sees temporary indices, field names, roles and the available type of edit. A separate choice identifies a verbatim excerpt of the request. Local control identities, values and pixels stay out of both the nomination and the independent review. The Mac resolves the selected identity again before acting. This works across languages and applications that expose suitable controls.

A new editor inside a registered service requires two decisions about two different observations. The controller first verifies a request to start a new item and the button that opens it. Only after observing the new editor does it offer its fields. An instruction to fill a field grants no authority to send or submit. Visual review remains available for spatial tasks and for peers without sufficient focus evidence.

## Desktop perception

Each native desktop owns one [perception service](../doppio/services/perception.py) on the session event loop. The adapter supplies accepted frames and permitted control scans even during inference. Intent prediction reads the environment through a separate reader with no dispatch, ingestion or revocation methods. Scan coverage can change independently of pixels and control identity. Workflows and idle task review share the same revisions. The [read-only interface](backend.md#desktop-perception) can report a transient change even after the original view returns.

The service keeps one current frame and a bounded history of change metadata in memory. It does not record a sequence of screenshots, start a model request or authorize input. A workflow can still hold its own short-lived comparison frames. Action receipts and the host clock checks for post-input evidence stay with the desktop adapter.

[Scene comparisons and condition waits](backend.md#desktop-perception) use the active observation generation. [Attention](../doppio/core/attention.py) combines local visual differences with Accessibility scan coverage and speech timing. It supplies a bounded hint to existing planning calls. Foreground planning and opted-in idle guidance each own their comparison view. [Evidence checks](../doppio/core/evidence.py) separately govern intent reuse, task review and control revalidation.

## Intent, interruption and task ownership

The [intent classifier](../doppio/core/intent.py) handles task routing and returns a typed interruption decision. [Desktop choices](../doppio/core/intent_shortcuts.py) supply optional game, annotation, application, window and control choices in the same batch. It has no desktop or cancellation handle. The [session controller](../doppio/services/session.py) owns one hold for typed questions and selective speech. While it waits, it blocks new desktop input and audio. A progress question can read a local record without changing the active goal. A correction retires the old execution and routes the full request through ordinary intent handling.

An uncertain text-only decision can defer directly to structured interpretation at commit. A single operation can refer to the entire committed utterance. For a compound request the [turn service](../doppio/services/turns.py) binds ordered intents to a snapshot of the unfinished tasks. [TaskManager](../doppio/services/tasks/manager.py) checks the group, records changes and manages interruption checkpoints. The controller checks ownership again before execution. The Mac retains responsibility for target, scope and approval checks. See [interruption timing](turns.md#selective-interruption) and [task admission](backend.md#structured-intent-and-admission).

## Latency and cancellation

The [turn goal](../doppio/core/workflows/outcomes.py) separates what would satisfy the user from the method proposed on a particular screen. The controller retains the original view, attempted operations and consumed controls for this turn. A new view can invalidate a decision without erasing the goal. Each proposed input still requires current evidence and the Mac's own checks.

The controller uses native readback for exact selection and style, a change of controls to identify a possible next step, and a read-only comparison for a visual outcome. A transition alone cannot prove success. Doppio can cancel a superseded comparison while the original observation deadline is running. See [paired controller replay](performance.md#paired-controller-replay).

1. ScreenCaptureKit requests up to 20 frames per second. A three-buffer queue feeds a serial encoder. One frame waits for acknowledgement. Newer frames replace pending image data. A repeated image can reference the previous bytes for the same app and window.
2. Decision, reasoning, recognition and synthesis have independent reusable connection pools. Slow inference does not acquire the desktop gate or stop mic ingestion. Provider operations have their own deadlines.
3. By default, [selective interruption](turns.md#selective-interruption) holds eligible output at speech onset while the service predicts interruption and ordinary intent in parallel. Only matching final text can commit predictions. While a native question is pending, onset stops playback and reserves the next committed utterance for that question. At a plausible pause ASR and DoppioTurn run concurrently. The provisional ASR result can start intent classification immediately. Realtime deltas wait 85, 170 and 255 ms for stability across at most three speculative starts per utterance. Final text bypasses this delay. A matching committed transcript reuses the same decision. Revisions invalidate the candidate. The [desktop gateway](../doppio/providers/desktop.py) asks the configured reasoner to resolve outstanding choices if the decision service abstains, stalls or returns invalid predictions. A resolved choice still needs the usual authorization checks. Cancellation retires both requests.
4. A live choice can directly select a unique visible control or a retained annotation edit. A small foreground button menu can share one visual choice with independent checks of each target. The [turn loop](../doppio/core/agent.py) consumes only the selected target’s decisions. A verified range can continue to one previously reviewed style after local checks. When a finite choice cannot describe the work, the reasoner proposes a typed plan for fresh review. A reply can start synthesis while a desktop receipt is pending. A subsequent command cancels both paths. Onset immediately revokes an outstanding desktop proposal unless its native question is awaiting an answer. The 256 ms audio pre-roll and remaining speech stay with the recognizer. A committed correction starts a new turn with retained document state and references to earlier accepted turns. The controller tags the interrupted request and any uncertain dispatch. Local annotation and simultaneous spoken explanation receive a joint fit and safety review. A simple correction to a single retained mark can use the live decision service directly.
5. The Mac timestamps captured pixels and the last input event on one host clock. After a successful receipt, the controller checks the latest image and its last distinct change, including changes received before the receipt. It respects the selected pace, bounds the wait and stops on missing evidence. A receipt confirms local dispatch or adapter readback. Only independently verified application state can establish the final effect. See [screen evidence after input](protocol.md#screen-evidence-after-input).
6. Local stop revokes authority at the Mac before any network round trip. The server invalidates the active turn, cancels outstanding work, and ignores late provider responses and mismatched receipts. A delivered click or Apple event can still complete.

This is asynchronous coordination of discrete multimodal API requests. It does not provide a continuous end-to-end audio/video model, guaranteed transactional GUI writes or automatic recovery of unknown external effects. See [safety](safety.md), [the protocol](protocol.md) and [release checks](acceptance.md).
