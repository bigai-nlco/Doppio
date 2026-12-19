# Recovering desktop input when the view changes

Implementation plan for [issue #7](https://github.com/bigai-nlco/Doppio/issues/7) · Baseline `74f8d17`

The [offline replays](../tests/test_input_recovery.py) and [native tests](../mac/Tests/DoppioTests/InputRecoveryTests.swift) cover the recovery paths below. Named controls and single-field edits have local checks. Unscoped gestures still require the reviewed view or a new plan. The supervised acceptance targets below remain to be measured on disposable documents.

**Keep the requested task active across harmless repaints and changes of focus.** Recheck the target locally, work in the background when possible, and bring the task window forward when the step needs it. The user should rarely need to repeat an instruction.

## Behavior to ship

| Situation | Doppio’s response |
|---|---|
| The window and target are unchanged | Use the existing fast path immediately. |
| A caret blinks, a spinner runs, or an unrelated control highlights | Continue if the evidence for this action still matches. Avoid another model call. |
| The user works in another app | Keep observing the task window. Use a supported background action without moving the pointer or activating the app. Defer work that needs the foreground. |
| The user hands off and the target is covered | Try the background action first. If it needs focus, raise the intended window once, inspect it again and continue automatically. |
| The user clicks, types or scrolls in the task window, stops, or gives a correction | Yield immediately. Cancel pending recovery and keep the new instruction. |
| The target is ambiguous or an effect might already have started | Explain the specific obstacle or possible partial result. Inspect the result before considering another action. |

Use one automatic policy. An explicit request to stay in the background takes precedence. A direct request to show the window can go straight to presentation. No new mode switch is needed.

## Implementation order

### 1. Identify why the action stopped and whether it started

At baseline the [desktop adapter](../doppio/adapters/desktop.py) could time out waiting for identical pixels before sending a proposal. The exact message in #7 came later, from a native `View changed before dispatch` receipt. [Gate](../mac/Sources/Doppio/Gate.swift), [FieldWriter](../mac/Sources/Doppio/FieldWriter.swift) and [BrowserButton](../mac/Sources/Doppio/BrowserButton.swift) collapsed unrelated failures into that result. The aggregate `receipt_stale` count could not measure this bug.

- First add deterministic replays for both stages. Include the case where [Capture](../mac/Sources/Doppio/Capture.swift) has frame B locally while Python still sees frame A pending acknowledgement. Keep the latest local observation authoritative.
- Give native failures a bounded reason and an effect state. Distinguish repaint, held input, obscured point, foreground required, changed target, loss of permission and expiry. Track whether **nothing started**, **an effect started**, or **delivery is unknown**. Mark the first possible effect before the first mutating Accessibility call or posted event, including a focus click, tool change or first field of a form.
- After a proposal crosses the pipe, only a matching receipt that explicitly confirms nothing started can allow another attempt. A missing timestamp is insufficient. Treat a timeout after calling `AXPress` as uncertain. Never follow it with a click. Keep transient refusals out of the status bar while recovering. Report partial work accurately, for example “The first field was filled. I couldn’t verify the second.”
- Update [both protocol peers and fixtures](../protocol/README.md), including negative cases for inconsistent or missing fields. Use allowlisted numeric counters for reason, operation, route, recovery time and result. Keep window contents and control labels local.

### 2. Make a local target check the common path

Change both Python’s `_reviewed_frame` / `dispatch` and Swift’s `Gate.propose` / final writer checks. A change on only one side leaves the other full-image check in place. An identical image remains a fast path. A different image triggers a check specific to the operation.

| Operation | Evidence to recheck on the latest view |
|---|---|
| Named button or link | Resolve the same document, control, role, effect, enabled state and live hit point. Extend the existing [named press](../doppio/core/workflows/navigation.py) behavior. |
| Text entry, selection or formatting | Verify the editor, requested field or range, caret or selection and required document state. A blinking caret alone should not block the edit. |
| Shortcut | Check the active workspace, focused control, modal state and any selection the command depends on. |
| Coordinate click, scroll or drag | Recheck the window geometry, viewport, hit target and relevant image region, including the drag path. If the point moved or context is unclear, locate and review it again on a fresh frame. |

Start with named controls and single-field edits. For unsupported cases, keep the existing exact-view check until a stronger target check is available. A visual similarity score alone cannot identify an action. If Doppio’s own bar covers the point, move it out of the way and repeat the hit test.

Replace stacked waits for identical frames with a single recovery budget per step. Try a short local settle only for transient input or rendering conflicts. Allow at most one fresh plan and review within the original 12-second observation budget and any shorter task deadline. In [the controller](../doppio/core/agent.py), separate preflight attempts from issued effects so `Progress.check` does not count a refused edit as a completed write. Preserve prior effects and replay protection across recovery.

### 3. Keep the task window available while the user works elsewhere

Today [WindowFollow](../mac/Sources/Doppio/WindowShare.swift) can follow the newly focused app, and [Companion](../mac/Sources/Doppio/Companion.swift) or [SessionController](../doppio/services/session.py) can cancel the turn before it can recover. Handle the physical event and focus notification in either order.

1. Bind the committed task to its window even when that window starts in front. Keep a local reference to the original window and document. On a move or resize, refresh the geometry and window key. Never guess between two documents by app name.
2. Suspend pending foreground dispatch as soon as focus is contested. Use the event recipient and the window under the pointer to distinguish work in another app from takeover in the target. If the user only moves the pointer, refresh any affected hover state. If the destination of a click or keystroke is unclear, yield.
3. When the task window becomes covered, switch its capture to the existing background filter. Send a distinct visibility transition tied to the turn and original target. Invalidate old proposals, coordinates, controls and approvals. Resolve any outstanding proposal’s delivery state before resuming. After a fresh frame and control scan, restart planning for the remaining goal. Keep the deadline, history and consumed effects. Start fresh visual comparisons in [TurnGoal](../doppio/core/workflows/outcomes.py) because the foreground flag participates in `Frame.same_surface`.
4. Recompute available actions for the covered window. Start with reading, inspection and one routine [Accessibility button press](../mac/Sources/Doppio/BackgroundControls.swift). Resolve the control again because foreground and background IDs differ. Let unrelated foreground changes proceed while that control remains valid. Check the effect in the target app and record any unexpected focus change.

### 4. Recover foreground access once when necessary

In [WindowRoute](../doppio/core/workflows/windows.py), distinguish **stay in background** from **prefer background** and **show window** in the existing intent batch. If the user requires background execution and the next step needs focus, explain that conflict once. Otherwise, request presentation as soon as the controller knows the next step requires it, even when the covered window exposes no buttons.

For keyboard input, pointer gestures, edits requiring focus, or unsupported background operations, reuse `target_window(present=true)` and [WindowDirectory.raise](../mac/Sources/Doppio/WindowDirectory.swift). A background lookup failure can take this route only when the intended window is unambiguous and no action started.

- During handoff, raise immediately if the user is already idle. During shared use, defer while the user is typing, dragging or holding modifiers. Start with a proposed 500 ms quiet interval, measured from the last competing input. If activity continues, offer **Bring forward and continue** instead of repeatedly taking focus.
- Require the switch receipt and a new foreground image in either order, within the existing four-second switch budget and remaining step deadline. Refresh controls, recalculate the action and recheck its scope. Discard stale responses from the old view. Never transfer an approval or paste old coordinates into the new view.
- Limit automatic recovery to one raise per interruption. If focus is lost again before progress, yield. A new instruction, deliberate takeover, lost permission, secure input or an uncertain effect ends automatic recovery. Keep local Stop independent of the service.

## Verification and rollout

Land the receipt changes first, then repaint handling, background continuity and foreground recovery separately. Measure each against the same baseline. Update the [window guide](windows.md), [protocol](protocol.md) and [authority guide](safety.md) as behavior ships.

- **Offline** — Test both frame acknowledgement orders, repeated repaints, moved and replaced controls, same-app windows, modal changes, held modifiers, partial forms, delayed receipts and cancellation during a raise. Run `make protocol-schema`, `make test-protocol`, `make test-core`, `make test-mac` and `make test-interaction`.
- **Supervised** — Use disposable browser and native documents. Repeat the same tasks on a still view, during animation, while typing elsewhere, after handoff and during deliberate takeover. Test both keyboard and synthetic speech entry. Verify the document result, foreground app, pointer and input counts independently.
- **Proposed acceptance** — At least 95% verified completion on supported benign scenarios, zero wrong-window or duplicate effects, zero automatic raises during active typing, and zero inputs after observed cancellation. The unchanged path adds no waits or model calls. Report attempts, verified successes, skips, refusal reasons, focus changes and median and p95 time to completion per scenario. Keep [post-input outcome verification](https://github.com/bigai-nlco/Doppio/issues/5) separate.
