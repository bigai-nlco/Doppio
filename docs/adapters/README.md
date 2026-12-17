# Application integrations

## General computer use

The desktop model works from the [selected task window](../windows.md), a current frame, bounded conversation and recent attempted actions. With control enabled the native Accessibility reader samples the focused window on a background queue. It visits at most 360 elements or 250 ms per pass and returns up to 48 short labels for buttons, links and related UI roles. IDs derive from process/window, role, label, center and link URL when present. Link labels can include a host. The URL itself stays on the Mac. Values of text fields are excluded. The writer re-resolves labeled controls and performs a process hit test near dispatch.

The general vocabulary includes launch, press, click, double-click, secondary click, drag, scroll, hotkey (including `backslash`), Unicode text, wait, finish and overlays. Launch is limited to installed, registered bundles and fixed web destinations. A user can bring an unregistered application forward and resume to work inside it. Use these operations for file browsing, calendars, spreadsheets, presentations, video editing and holdout apps. The model must check that the next view actually changed. Generic OS-level undo can affect user edits, so inspect ownership before approving an undo.

## Excalidraw in Chrome

1. Use a disposable Chrome profile and a non-sensitive foreground window. Check the automatic sharing badge and keep **Run routine actions** enabled. Leave **Assisted editor commands** off.
2. Ask “Open Excalidraw” or bring the intended tab forward. The fixed `open` target `excalidraw` opens [the public site](https://excalidraw.com/) in the installed Chrome app. Verify the address, the active drawing and the app badge. The site can display a previous drawing.
3. Ask for one change and inspect the result before requesting a correction. Doppio uses visible controls, mouse gestures and text input. The normal permission checks apply. Keep the drawing in front and pause before switching to private content. Sharing follows the foreground window and can expose browser tabs, dialogs and account details to the configured visual models.
4. To check editability, select a shape, move it and confirm that attached arrows still follow. Verify any requested export by opening the copy separately. See [desktop and editor checks](../acceptance.md#supervised-checks).

This workflow requires no JavaScript from Apple Events or local web server. The browser and site own document storage. A launch receipt confirms the request, and a changed image lets the controller inspect the next view. Neither establishes the page identity, the document contents or a successful save.

## Typed editor capabilities

The following capabilities are optional. Their programs ship as fixed resources. No model output enters an executable script body as code.

| Capability | Implementation | Acceptance boundary |
|---|---|---|
| Gmail compose and send | Chrome Apple events and a fixed page adapter. Single visible English compose view, saved draft ID, recognizable account and recipient chips. Construct paragraphs using text nodes and explicit style fields. | Subject stays plain. Reject complex recipients, images or attachments detected by the adapter. UI selectors are version dependent. Operator must verify sender, all recipients and actual delivery. |
| Visible video search | [QuickTime transport](../../mac/Sources/Doppio/QuickTimeTransport.swift) reads the focused movie's duration, timeline and play state through Accessibility. The decision model checks visible frames after seeks. | The local review bounds the window, document, interval, duration and seek count, including refinement and final confirmation. The slider can round a requested time. Judge the actual image. |
| Conditional observation | Visual Choice questions evaluate both players against one Photo Booth preview. A deterministic rule compares the two live selections. | No face identification. Labels are fixed by side. Crossing, continuous head tracking and hand relaxation remain unverified. Hold gestures until scoring. |
| Editable vector clock | A fixed Illustrator script creates a dedicated layer and group, editable index marks, numerals, hands and alternate styling. A native timer advances the owned hands and checks endpoints. | Use a new disposable document. Editing inside the owned group can be replaced on style change. Other layers remain separate. Verify reopen and drift independently. |
| Premiere Pro | [Editor shortcuts](../../mac/Sources/Doppio/EditorShortcut.swift) and [timeline focus checks](../../mac/Sources/Doppio/PremiereWorkspace.swift) support navigation, splitting, selection and verified ripple deletion. | Check the active sequence, linked selection and new duration in Premiere. A posted shortcut alone cannot establish that an edit succeeded. See [timeline checks](../protocol.md#editing-a-premiere-timeline). |

For assisted Gmail commands enable **View → Developer → Allow JavaScript from Apple Events** only in a trusted test profile. macOS may also request Automation permission. Disable the option when done. The page adapter checks the expected origin and a single visible target. If that permission is undesirable use ordinary UI mode. In an evaluation record which mode was used for each run.

For the Illustrator timer, angles clockwise from twelve are `6s`, `6m + 0.1s` and `30(h mod 12) + 0.5m + s/120` degrees. Each tick recomputes wall time. A busy update skips the next tick. A correction, window change or stop cancels the timer. A newly created document can require selecting its window and issuing a fresh update.

QuickTime searches require **Run routine actions** and **Assisted editor commands**. QuickTime Automation can remain off. English and Chinese control names are recognized. Selecting a different movie, moving its window or losing access ends the grant. The adapter compares the observed timeline with the requested time before returning a receipt. Its display precision depends on movie length and timeline width. The final visual classification is separate from that receipt.

## Adding a capability

Define a bounded model action and declare which app and mode expose it. Bind the requested effect and any required approval to the concrete document, input and action. Read state again near dispatch. Record a bounded result and a way to independently verify success. Keep retries idempotent or require reconciliation. Test a moved window, wrong account, screen lock, revoked permission, model timeout, lost receipt and an unrelated user edit. A missing integration must produce a visible error.
