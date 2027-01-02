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
  Controller --> Intent[Utterance and intent]
  Intent <--> VAD[Local detector for batch speech]
  Intent <--> ASR[Qwen3 or ElevenLabs ASR]
  Intent --> Choice[Jev router]
  Memory[(Session memory)] --> Choice
  IPC --> Directory[Focus and eligible windows]
  Directory --> Choice
  Choice -->|Direct| Executor[Action executor]
  Choice -->|Complex| Plan[Streaming reasoner]
  Intent -.->|Eligible speculative draft| Plan
  Memory --> Plan
  Plan -->|Adopted typed actions| Executor
  Executor --> IPC
  IPC --> Gate
  Gate -->|Stale target| Observe[Observe again]
  Writer --> Receipt[Native receipt]
  Receipt --> Memory
  Receipt -->|Verified field, range or editor dependency| Executor
  Receipt -->|Exact result of single direct edit| End
  Receipt -->|New evidence or end of batch| Observe
  Observe --> Outcome[Jev completion]
  Memory --> Outcome
  Outcome -->|Next direct action| Executor
  Outcome -->|Plan remaining work| Plan
  Outcome -->|Done| End[Finish]
  Choice -->|Conversation| Reply[Playback queue]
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

## Continuous control

After setup, app launch automatically starts a keyboard session sharing one eligible window or the filtered Finder desktop when no window is open. The microphone stays off until requested. Routine control defaults on and remembers an opt-out. A pause cancels pending startup. The [window policy](windows.md) uses the foreground view, a previous task or a named background app depending on the committed request. Launch capabilities come from the intersection of installed destinations and registered keys. The foreground UI vocabulary also works in unfamiliar apps. Ordinary app activation and searching need no embedded browser. The [navigation workflow](../doppio/core/workflows/navigation.py) can open a named app by asking for the destination and action scope together in the intent batch without uploading the current document. The public search path can plan a query without pixels, wait for fresh Chrome results and independently check which link fits and whether the user asked to open one.

The [Mac session](../doppio/runtime.py) supplies a streaming computer-use port. The [executor](../doppio/core/workflows/computer.py) accepts a direct choice or consumes an ordered batch. Only the committed task can send an effect. The Mac independently verifies consent, the foreground surface, the control or selection, protected fields, and current user activity before each input. Its approval and revocation rules apply to both paths.

### Structured window decisions

Jev sees a nullable focus prior, the complete eligible window directory in stacking order, and fresh [conversation memory](../doppio/domain/context.py). Temporary choice indices replace native keys. A matching foreground view is preferred for local tasks. A named destination or verified cross-turn reference can select another window. A switch must have its own receipt and a fresh observation before planning from the new surface.

## Latency and cancellation

For an eligible committed multi-step instruction, routing and planning can overlap on an already shared foreground view. A speculative stream owns a private queue. Changing its window list, focus, task context or evidence discards the draft. A spoken partial by itself never starts desktop execution. A speculative request can use provider capacity and upload the currently shared image even if discarded.

1. ScreenCaptureKit requests up to 20 frames per second. A three-buffer queue feeds a serial encoder. One frame waits for acknowledgement. Newer frames replace pending image data. A repeated image can reference the previous bytes for the same app and window.
2. Decision, reasoning, recognition and synthesis have independent reusable connection pools. Slow inference does not acquire the desktop gate or stop mic ingestion. Provider operations have their own deadlines.
3. By default, Silero onset pauses playback and blocks desktop dispatch during an eligible turn. [Selective interruption](turns.md#selective-interruption) holds that output while the service predicts both interruption and ordinary intent. Only matching final text can commit predictions. While a native question is pending, onset stops playback and reserves the next committed utterance for that question. At a plausible pause ASR and DoppioTurn run concurrently. The provisional ASR result can start intent classification immediately. Realtime token deltas use an 85 ms stabilization delay. A matching committed transcript reuses the same decision. Revisions invalidate the candidate. The [desktop gateway](../doppio/providers/desktop.py) asks the configured reasoner to resolve outstanding choices if the decision service abstains, stalls or returns invalid predictions. A resolved choice still needs the usual authorization checks. Cancellation retires both requests.
4. The first complete, validated operation can reach the gate while later operations stream. Each receipt updates memory before the consumer waits for another token or frame. Field focus, a verified caret change, a verified exact selection or an unchanged document viewport can support the next scoped operation. The Mac checks every proposal. A new coordinate, dialog or changed target requires observation.
5. An exact native readback can complete a single direct edit. Otherwise Jev evaluates the observed result once at the boundary and can finish, choose a grounded direct continuation or request a new plan. For a foreground native button in a regular window, a read-only comparison replaces the direct continuation menu. The reasoner can resolve an abstention with the same before and after views. No new planner starts from the receipt while the completion decision is pending. Unknown delivery never permits replay.
5. The Mac timestamps captured pixels and the last input event on one host clock. After a successful receipt, the controller checks the latest image and its last distinct change, including changes received before the receipt. It respects the selected pace, bounds the wait and stops on missing evidence. A receipt confirms local dispatch or adapter readback. Only independently verified application state can establish the final effect. See [screen evidence after input](protocol.md#screen-evidence-after-input).
6. Local stop revokes authority at the Mac before any network round trip. The server invalidates the active turn, cancels outstanding work, and ignores late provider responses and mismatched receipts. A delivered click or Apple event can still complete.

This is asynchronous coordination of discrete multimodal API requests. It does not provide a continuous end-to-end audio/video model, guaranteed transactional GUI writes or automatic recovery of unknown external effects. See [safety](safety.md), [the protocol](protocol.md) and [release checks](acceptance.md).
