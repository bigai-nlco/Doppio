# Automatic task windows

Doppio starts a desktop session automatically on launch after setup. It shares the selected window or a clear Finder desktop and waits for your instruction. The badge identifies the selected app and, for a covered window, shows **Background**. **Settings → Desktop → Task window** reports that selection. The former **Follow active windows** switch combined starting screen capture with following the frontmost application. The session now controls capture and the task determines focus.

Once Doppio starts capturing a window, it allows four seconds for the first usable frame, including content discovery and encoding. If macOS brings its system notification forward during startup, answer it on the Mac. Doppio waits up to 45 seconds without sharing the notification or submitting the queued command. When the exact original window returns, Doppio waits for a fresh frame with the usual four-second limit. A clear Finder desktop has a separate three-second fallback.

If capture stalls, access is revoked, or a different window returns after the notification, Doppio discards the stream, pauses the session and clears any queued submission. The draft stays in the bar. Check screen sharing, then submit again. A late frame cannot start the old task.

The microphone stays off until you click it. A keyboard session opens the system output only when a spoken reply arrives. Neither starting the session nor changing focus submits a command. **Proactive hints** starts off. **Run routine actions** starts on and remembers an explicit opt-out. Choose **Pause Doppio** in the menu bar or hide Doppio to stop sharing and listening. Press Escape twice to end the session. The square Stop button cancels a task and leaves the session active. Dedicated microphone diagnostics and generated evaluation surfaces have their own explicit scopes.

## Launch and suspension

The [Mac app](../mac/Sources/Doppio/main.swift) arms startup once when the bar becomes available. If setup leaves System Settings in front, Doppio waits for a shareable window. A command or microphone click during service startup takes precedence over that initial launch. No automatic microphone request occurs. A paused, hidden, locked or stopped session stays suspended even if a late service message or a permission refresh arrives. For a paused session, **Resume Doppio** shows the bar and restores sharing without opening the microphone. Submitting a new typed task also resumes sharing. Clicking the microphone restores both sharing and listening. No previous input is replayed. Reopening the application starts a new session.

## Starting with no window open

When Finder is in front and no other normal window is visible, the app shares the main display’s desktop layers. The [filter](../mac/Sources/Doppio/DesktopShare.swift) includes wallpaper and icons from known system owners. It excludes application windows, the menu bar, alerts, the cursor and the companion. Desktop icons can contain private names. The badge says **Desktop**. If the selected layers are unavailable, the badge says **Desktop · No image** and the controller receives no pixels.

This scope supports questions, captions, registered app launches and public searches. It has no pointer target, keyboard input or control tree. Opening an app requires a new window frame before operations inside it. The fallback never captures a blocked foreground app.

## What happens during a conversation

| Request or event | Expected behavior |
|---|---|
| “What does this dialog mean?” | Start from the current permitted foreground view. A sheet or changed window gets its own geometry and fresh frame. |
| “Read the total in Preview while I work here.” | Select Preview and read its own window. The focused application stays in front. |
| “Press Next in that window.” | Try one verified background button. If it is unavailable before activation, Doppio can present the window once and review a fresh view. An explicit request to keep it covered rules out presentation. |
| “Show me where to rotate this picture.” | Present the selected window, verify actual foreground ownership, wait for fresh pixels and ground the annotation. View-only users can bring it forward manually. |
| A task inside an active dialog | A complete, sequenced Accessibility scan can mark the selected foreground view as a dialog. No control text or IDs enter that hint. The router must still resolve the window and its distinguishing detail. A changed view or lost dialog invalidates the hint. |
| Two similar windows | Use an explicit ordinal in front-to-back order, an explicit foreground reference or an unambiguous continuation. If the choice remains ambiguous, leave the windows unchanged and report that outcome. App names alone cannot distinguish two documents. |
| “Choose the first one” while editing a field | An ordinal can refer to a suggestion in the current document. Check the list in the existing task before considering a window switch. |
| A click, scroll, key press or focus change during guidance | Remove the window marks locally and revoke the old task. Independent [captions](captions.md) can remain visible. |
| A spoken interruption | Stop the existing response, retire pending work and keep the correction audio. Re-evaluate the intended window on the next committed turn. |
| A protected field, permission loss or an unavailable covered target | Suspend work. No switch to an arbitrary replacement window. |

**Run routine actions** enables automatic foreground presentation and eligible input. Raw pointer, keyboard and field operations still require the exact foreground surface. A covered window cannot receive those operations. No background link navigation, drag, arbitrary coordinate click or send is allowed. A button can cause its own app to raise a window or change state. Inspect any unconfirmed effect before continuing.

## Selection and capture

1. The [Mac directory](../mac/Sources/Doppio/WindowDirectory.swift) enumerates all eligible, on-screen application windows in front-to-back order. An obscured window may qualify. Hidden apps, minimized windows, other Spaces, protected apps and Doppio itself are outside the intended scope. A browser tab inside a window is a separate navigation problem. No inactive tab inventory is read.
2. The Mac derives a process-local opaque key from the app, PID, window ID and bounds. The private [frame record](protocol.md) includes the selected key, foreground flag, the candidate list and a local surface identity. The model-facing list has application names, ordinals and focus or task hints. It omits keys, document titles, URLs, bounds, native handles and screenshots of other windows. App names are untrusted. A selected image can expose sensitive information. Pause before opening private documents.
3. [WindowRoute](../doppio/core/workflows/windows.py) adds the target and required visibility to the existing intent request. The focus prior may be absent. Each entry has an opaque per-request choice index. Local actions prefer the focused view when the user has given no stronger reference. Jev can classify a provisional utterance. Only a matching, committed turn may cause a switch. [The reasoner resolves outstanding decisions](backend.md#decision-recovery) if the decision provider abstains, times out or returns an invalid result. When several windows share an app, an ambiguous or inconsistent target and reason go to the reasoner together with the visibility choice. The controller checks references to the foreground and previous task against the current directory. A subsequent visual plan uses the selected window. In a continuous session the router can nominate an earlier task through `look_back`. Its window must resolve uniquely in the latest directory. When presenting a referenced window for an explicit window operation, the host must discover its standard button again on the new foreground surface. The previous foreground button is discarded. Proactive guidance never selects another app or raises a window.
4. A switch uses one `target_window` message bound to an epoch, turn, fresh source sequence, source window, target key, presentation request and random receipt ID. The Mac rechecks grants, secure input, target membership, source ownership and age. Presentation additionally requires routine control, the input monitor and a unique matching Accessibility window. The Mac checks actual foreground ownership after raising it. A failure never authorizes a second activation attempt.
5. The [desktop adapter](../doppio/adapters/desktop.py) waits up to four seconds for both a successful receipt and a new image of the exact requested window. A reused heartbeat cannot supply the first frame. No foreground operation can proceed on an old background frame. New pixels invalidate old control IDs. A switch revokes outstanding proposals and clears stale marks.
6. [ScreenCaptureKit](../mac/Sources/Doppio/Capture.swift) streams only the selected window. Foreground capture uses a single-window display crop when possible to preserve sheet coordinates. Covered windows use an independent window filter. The stream excludes system audio and the cursor. Frame delivery and microphone processing continue independently.

## Cross-turn references

A discussion of a specific window can establish a subject for 90 seconds. When the controller observes a destination after navigation, it updates the task window and the subject together. A launch request alone cannot establish which window opened. A follow-up can use the registered destination when the application and current window still match. If a launch cannot be resolved, the controller leaves the desktop unchanged without asking the user to choose an application. A second opaque reference identifies the same app, process and window independent of bounds. The reference remains local and carries no control authority. After a move, resize or manual takeover the controller requires a unique current match. A new explicit destination takes precedence. A missing window has no substitute. Stop and suspension clear the subject.

If the surface changes before any output or dispatch, the controller can reacquire the same window once within one second and decide again from fresh evidence. It cannot repeat an uncertain press. Native close, minimize and zoom require the corresponding enabled title-bar control. No label can grant that capability. A save or discard dialog is a new decision.

A foreground sheet may close on a routine button press. The Mac revokes input immediately and detaches the old stream. During the existing 120 ms transition it accepts no task input. The sheet can still appear in the first WindowServer sample. Only the exact standard parent identified before the press can receive a read-only result check. A second window with a similar title cannot substitute for it.

When several windows fit a read request, the controller gives feedback and leaves the desktop unchanged. A volunteered ordinal within 30 seconds can complete the pending read on the matching directory. An ambiguous action never becomes a pending write.

## Sharing a Mac and handing off

During a committed task, changing to another permitted application keeps the original task window selected. Its badge changes to **Background**. Doppio can read it and use a verified button while you work elsewhere. Pointer motion alone can change a hover state. The writer checks the target again. A response delivered to the macOS system notification counts as activity elsewhere, even though the notification is excluded from the window list. A click, key or scroll in the task window, ambiguous input, a correction or Stop cancels pending recovery.

When the next step needs focus, Doppio can bring the selected window forward once. An idle handoff proceeds immediately. Input in another app starts a 500 ms quiet interval. During this wait, **Bring forward and continue** signals a handoff. A held modifier or mouse button still delays presentation. If activity continues for two seconds, Doppio yields and leaves focus alone.

If a floating panel or suggestion covers the center of a named field, Doppio checks up to two other points inside the field. Each point must resolve to the same editable control in the selected window. If none does, the edit stops before typing.

A move or resize must match the original app, process and window ID. The Mac refreshes the capture, geometry and control scan. A new document window in the same app cannot inherit the old command. A focus change invalidates coordinates, pending approvals and selection proofs. The [controller](backend.md#recovering-before-input) reviews the new view within the original time budget.

## Covered controls

The controller intersects available actions with read-only responses, captions, waiting and a possible `press`. [BackgroundControls](../mac/Sources/Doppio/BackgroundControls.swift) exposes only recognized, enabled, uniquely labeled routine buttons. The host checks the owner, Accessibility tree, role, allowed labels, geometry and process-specific hit test. A Chrome button also requires a matching document and a permitted page. The local identifier binds the page, window, element and label. The host resolves the control again before one `AXPress`. An unrelated foreground change can proceed while the target remains covered. A failed lookup can allow a fresh foreground review. The host allows up to 250 ms for the button to acknowledge activation, including its animation. Once the host calls AXPress, a timeout or error stops further input.

Some apps lack suitable Accessibility controls. Coincident windows, complex nested views and unsupported controls can make background input unavailable. A successful local dispatch still needs [fresh evidence](protocol.md#screen-evidence-after-input). Sensitive actions retain their [existing review rules](safety.md).

## Verification

Run `.venv/bin/python -m unittest tests.test_window_routing` and `make test-mac` for hardware-free regressions. The following checks use the configured APIs and can incur charges. Their windows are generated. No microphone, speakers, real desktop input or mailbox is used.

```sh
.venv/bin/python -m benchmark.window_tasks --source
.venv/bin/python -m benchmark.window_voice --source
make live-mac
make live-edit
```

For a physical acceptance run, prepare two disposable documents with different unique labels. Keep personal windows closed. Check the badge before submitting. Ask about the covered document and verify both the label and unchanged foreground. Interrupt the spoken reply by requesting a circle around a control in that same app. Check that the right window came forward and the circle surrounds the control. Click or switch applications and check that only the guidance clears. Repeat with two windows of the same app and verify that an ambiguous request leaves both windows alone and produces a status update without a question. Use a harmless, uniquely labeled navigation button for a separate covered press trial. Confirm the effect in the target app and check that the foreground document received no input. End the session and check that sharing stopped. Record outcomes and timings only. See [release checks](acceptance.md).
