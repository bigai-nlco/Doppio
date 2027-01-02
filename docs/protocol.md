# Session and wire protocol

The [v4 schema](../protocol/doppio-protocol.v4.json) and [shared examples](../protocol/fixtures/messages.json) cover both directions. Version 4 adds reviewed file, application and tab operations, ordered playback controls, window identity, browser readback and typed input receipts. It retains the [v3](../protocol/doppio-protocol.v3.json) editor and window bindings, page keys and first-action timing. [Version 2](../protocol/doppio-protocol.v2.json) and [version 1](../protocol/doppio-protocol.v1.json) are retained for compatibility checks. Upgrade both peers together. After `make setup`, run `make test-protocol` on macOS to exchange synthetic records. See the [fixture guide](../protocol/README.md) for the Python checks, regeneration and CI compatibility rules.

## Object effects and continued navigation

All new control flags default to off. The Mac advertises them with continuous control. The controller keeps the requested effect separate from the proposed operation. A capability does not identify a target or grant consent.

|Capability|Operations|Evidence|
|---|---|---|
|`file_control`|`file`, `save_image`|The host resolves literal components against Desktop or the foreground Finder directory. A recent named source can supply a reference for 120 seconds when the same file identity is still present. A replacement name and destination require new authority. No overwrite. Native image downloads require a reviewed same-origin HTTPS raster resource and byte verification.|
|`tab_control`|`browser_tab`, `search_current`|An explicit same-tab query or refinement may reuse the selected document. The existing `search_window` path creates a fresh tab for independent searches. Closing and returning check native tab identity.|
|`key_sequences`|`keys`|A bounded gesture contains 2–16 individual key events. Only the first key can be a Shift-letter shortcut. Enter and Escape can only end the gesture. The host rechecks focus and cancellation before each event. A new gesture requires another observation and review.|

A scan may include `above` and `below`. Missing values mean unknown. Scroll proposals have bounded travel and require fresh evidence after dispatch. A heartbeat alone cannot prove progress. A streamed continuation can carry an intended gesture or semantic link, never reusable authority or a point from the previous document. Acknowledged effects remain in the turn history after a malformed tail. A missing or uncertain receipt cannot trigger a second delivery.

## Trust and lifetime

The parent launches exactly one service with inherited stdin and stdout. Each record is a UTF-8 JSON object terminated by a newline, with a maximum input size of 4 MiB including the newline. Logs must never share stdout. The packaged helper may create a bootloader child. There is no remotely reachable controller or command socket. A backend exit disarms the Mac. A service restart cannot resume a task. A new desktop app launch arms one automatic keyboard session after setup. The microphone requires a separate user action.

| Direction | Event | Contract |
|---|---|---|
| Service → Mac | `ready`, `fatal` | Model IDs, destinations, missing roles and time budget, or a sanitized configuration failure |
| Mac → Service | `control` | Strictly increasing epoch, start/pause/stop mode, sensor choices, app availability, pace and preferences |
| Mac → Service | `frame` | Epoch, sequence, bundle, local window identity, JPEG base64 and optional `captured_at_ns`. `target` is an opaque key. `foreground` describes the selected surface. `windows` carries up to 16 `{key,name,front}` entries with optional local-only `focused` (AX agreement) and `relations` (bounded direction labels). Further entries travel in `additional_windows`. The two arrays form one ordered directory. Missing relations cannot resolve spatial intent. |
| Mac → Service | `view_changed` | Revoke the old binding, interrupt outstanding work and clear its annotations before streaming a user-selected view. |
| Service → Mac | `frame_ack` | Releases one outstanding frame slot |
| Service → Mac | `target_window` | Committed target key, presentation flag, source window, reviewed sequence, epoch, turn and a one-use receipt ID. [Window contract](windows.md) |
| Mac → Service | `controls`, `audio` | Visible labels bound to the window and observed frame sequence, or 16 kHz PCM16 base64 |
| Mac → Service | `say`, `cancel` | Explicit submitted text or local task cancellation |
| Mac → Service | `takeover` | Increasing positive `serial` within an epoch. Revoke actions and delegation while preserving an in-progress utterance and pending question. |
| Service → Mac | `invalidate` | New turn barrier. Cancel pending review and playback. A physical takeover echoes its serial in `takeover`. |
| Service → Mac | `release` | The user canceled the current activity. Drop the remaining lease and keep listening. |
| Service → Mac | `listening`, `partial`, `status`, `idle`, `reply` | Transport readiness and presentation only. The `spoken` flag on `reply` indicates scheduled synthesis. Wait for PCM and device completion to measure playback. |
| Service → Mac | `question` | Expand the last reviewed reply and wait for a new user turn, without a pending desktop action |
| Mac → Service | `confirmation` | Bind a fixed question to the outstanding action ID, turn and epoch. Phase `ask` supplies the question. Phase `close` or `redirect` ends it. |
| Service → Mac | `confirmation_onset`, `confirmation_text` | Signal new speech and its committed transcript for the same outstanding ID. Only the Mac can interpret the answer. |
| Service → Mac | `utterance` | Committed nonempty ASR text on a new turn, sent locally after invalidation and before planning. It carries no authority. Exclude from logs. |
| Service → Mac | `overlay`, `pcm` | Retained marks with optional `window` binding or 24 kHz PCM16 base64 for the active turn |
| Service → Mac | `playback` | Ordered controls carry a stream and serial. Start, pause, resume, discard and aside manage audio. Task pause and resume gate desktop authority independently. |
| Mac → Service | `playback_report` | Bound to epoch, turn, stream and serial. Reports pause, resume or drained and a sample position at 24 kHz. A stale report has no effect. |
| Service → Mac | `pcm_end` | Successful synthesis reached EOF for this turn. The device may still have queued sound. Cancelled and failed producers do not send this event. |
| Service → Mac | `action` | Random ID, epoch, turn, original window and sequence, one typed operation, optional `routine` eligibility or `approval` restriction |
| Mac → Service | `receipt` | Same ID and current epoch, result, bounded readback and optional `posted_at_ns`. A timed foreground Chrome left click may carry `focus_verified`. Only the first matching receipt resolves the waiter. |
| Mac → Service | `timing` | Optional elapsed milliseconds from a monotonic client clock, accepted only in the active epoch and, when supplied, the current turn |
| Service → Mac | `metric`, `error`, `mic_error`, `pause` | Numeric timing, scoped failure, microphone failure or disarm |

On foreground controls, `window_action` may designate an enabled native AXButton as `close`, `minimize` or `zoom`. The actual dispatch uses an ordinary `press` bound to the current ID. The client rechecks the focused window, its standard button and the current ownership before one activation. The conversation reference cannot substitute for a control ID.

All ordinary messages carry the session epoch. The Mac drops old-epoch output and old turns. Model requests and speculative reads never carry credentials for the desktop. The source of truth for operation fields and bounds is [actions.py](../doppio/domain/actions.py). The service validates and checks the operation against the current [capability set](../doppio/domain/capabilities.py) before the Mac independently enforces its own gate.

Epoch, turn, sequence and takeover counters must be JSON integers. The Mac rejects a boolean in a counter field even when Foundation could convert it to 0 or 1. The `routine` and `present` flags require JSON booleans. A malformed acknowledgement leaves an outstanding takeover in place.

An empty `frame.image` can only reuse pixels and their original timestamp on the same app, window, target and foreground state. Changing any of these requires a full image. For a requested switch, both a matching success receipt and fresh pixels of the requested target must arrive within four seconds. A presentation also needs foreground ownership. Stale receipts cannot reopen a revoked turn. See [task windows](windows.md).

A task window changing visibility or geometry sends a new image with the previous opaque key in `rebound_from` and the committed turn in `binding_turn`. The fields travel together. The controller checks the preceding binding, turn, application and window directory. A normal `view_changed` still cancels work. A heartbeat cannot start a new binding.

A native refusal can carry `result="Input refused"`, a fixed `reason` and a `delivery` value. Reasons are `repaint`, `held`, `obscured`, `foreground`, `background`, `target`, `permission`, `expired` and `interrupted`. The service rejects incomplete pairs and combinations with a success timestamp or focus verification. Only `none` permits recovery of a transient refusal. Both `started` and `unknown` end the input attempt. For a partially completed form, `started` may include `completed_fields` from 1 to 3. A missing receipt or a legacy generic view error never establishes zero delivery.

A clear Finder desktop carries `desktop=true`, `window="finder-desktop"`, the Finder bundle ID and no window directory or target. `desktop_unavailable=true` has no image or capture time and revokes earlier pixel evidence. Neither desktop state accepts raw pointer or keyboard input.

The logical `desktop-workspace` has app `doppio.desktop`, both desktop flags set, and no pixels, timestamps, window candidates or control IDs. When the client advertises `desktop_folders`, a reviewed routine `create_folder(target="desktop", name)` accepts a single leaf or an empty string for the local default. A successful readback verifies directory type and owner. With the same capability, a separately reviewed `open_folder(target="desktop", selection, name)` can address a named leaf, the verified last creation or a unique visible directory. A named leaf must be in the request. Other selections require an empty name. The Mac rejects links, packages, replaced identities and ambiguity. It checks the focused Finder document before confirming navigation. When Finder explicitly returns no document URL, the Mac requires exactly one new Finder window, a unique foreground and AX focus match, the expected title, a standard non-minimized main window with a proxy icon and a second identity check. Existing same-title windows, changed identities, a conflicting document or another AX failure cannot use this fallback. The host wire carries one reviewed effect per message. Provider-side continuations never supply native handles or bypass the host gate.

Window candidates can carry `focus_evidence` alongside `focused`. A foreground refusal may supply `foreground_cause` to distinguish lost ownership, stale selection and conflicting or missing Accessibility evidence. These hints grant no authority.

## Answering an action question

A current request and verified scope are required for a new effect. The controller sets `routine=true` for verified requests, including requested replacements, resets and explicit sends. For purchases or privileged system changes it sends `approval` with value `purchase` or `admin` instead. Only foreground `press`, `click`, `key`, `drag`, `type`, `fill` and `insert` accept that restriction. Combining it with routine eligibility is invalid. The host may require approval based on the local control, or reject the proposal. Missing evidence cannot open a confirmation. Lease children and the bounded automatic scroll preference have separate checks.

The writer can hold one protected proposal for 30 seconds. A fresh local token binds the displayed button, typed answer, cancellation and expiry to that instance. The committed voice answer must match the pending ID and turn. On submission the bar releases keyboard focus. The host may wait up to 750 ms for identical pixels on the original foreground surface. Cancellation, lost authority and a change of owner fail immediately. The service waits up to 39 seconds for a receipt. The Mac shows the material details locally and sends only the fixed question for optional speech. Question audio carries the proposal ID in `pcm.confirmation`. An ordinary reply, an earlier question, a screen label or a partial transcript cannot answer it.

While the question is pending, new speech interrupts the question audio and suspends planning. The first committed transcript after the matching onset goes to the Mac. A typed answer stays local. The Mac accepts a complete action-specific response, cancels, asks for a more specific answer, or drops the proposal and starts a new instruction. A spoken redirect reuses only the committed utterance. A changed turn or epoch, target loss, takeover or expiry revokes the old authority. An unclear spoken answer rearms recognition for the same proposal without replaying its question. Echoes of the question cannot approve it. The writer checks the target again immediately before input.

## Clarification and navigation

Desktop `ask` is a single reviewed terminal proposal with nonempty `say` and `more=false`. The service keeps the current request and question plus at most three earlier pairs in memory. A spoken interruption revokes work and playback before classification. The next planner receives the answer or redirection with `pending_question`. Direct label shortcuts are disabled for that answer. An accepted step clears the question or replaces it. Proactive work waits. Cancel and Stop erase the question. Unresolved choice IDs, including speech intent, go to the configured reasoning API for [constrained resolution](backend.md#decision-recovery). Its response cannot authorize a new operation outside the reviewed candidate set.

A live scope decision distinguishes a single gesture from a requested outcome. For one explicit press, the controller stops after the ordinary receipt and reaction checks. For an outcome, it keeps the request active even when `more` is absent or false. After a fresh observation on the same surface, it excludes consumed IDs and independently reviews another action, completion or a question. A short wait for new control labels tolerates delayed or nonmodal dialogs. A repaint before input can trigger a fresh check without dropping a purchase or admin restriction. A previously attempted action cannot be replayed. The step cap and a deadline after the last observed action limit progress. No approval or permission transfers to the next step.

`controls.items` may carry `enabled` and `modal` flags. A modal scan excludes covered parent controls. Disabled controls cannot be selected. The optional `shortcut_scope` value (`timeline` or `drawing`) can nominate commands from a bounded list. The host checks the live workspace again before input. These hints confer no authority.

`search` accepts one bounded public query and uses Chrome if available. When the user specifies a Chrome window and the host advertises `window_search`, the controller narrows a reviewed search to `search_window` on the wire. The model cannot supply that verb. A result requires a verified query on the new document and a fresh post-submit capture on the original surface. An identical result image is acceptable with this proof. An empty heartbeat is insufficient. A partial refusal ends the attempt and can identify the last stage as `tab`, `address`, `readback` or `results`.

The Mac obtains `controls.service` from the same web area before and after a control scan. It distinguishes a registered service, a different web page (`other`) and an unidentified scope (absent). `controls.editor` reports whether the registered page has a recognized editor route. The URL and draft ID stay on the Mac.

When a caret repaints the editor during a short scan, the host can report the editor route with an empty `items` array. This can verify a freshly observed transition after a click. It carries no field IDs. Pending edits still wait within their observation budget for usable controls. To resolve an edit, the Mac checks the focused field first, then nearby fields, then a bounded document scan. Each path requires the exact requested ID, role, document and hit target. A missing match never authorizes typing into the current focus by default.

Editor verification can finish as soon as the new route appears on the same surface with a changed frame. If accessibility data lags by at least 450 ms and visual decisions are enabled, the controller can also ask the model to compare the before and after frames once. The result expires when the inspected view changes. It can confirm that the editor opened, but cannot repeat the click or authorize a field edit.

An open editor with no scanned controls gets up to one second for discovery. If a first visual click or typing proposal arrives after the scan exposes named fields, the controller can discard the unreviewed proposal and plan again once. Only the same foreground window and compatible service qualify. The model receives the new evidence and must choose a step again. No pointer position or approval carries over. When an editor needs multiple consecutive waits, the third and subsequent waits go through decision review. The planner should ask about a missing choice if nothing is loading.

An explicit spelling can disambiguate a spoken lookup. The planner and independent field review check the exact text, including any extra syllable. Entering a search term and choosing a result are separate effects. A name alone does not identify a suggestion or authorize delivery.

For a single named empty field, the Mac can return `FieldNotPosted` when validation fails before any text was posted. The controller can recheck the same target once without moving focus when the view, unique empty field and an independent form control still match and no clarification is pending. It resolves the field again before dispatch. A missing receipt, uncertain edit or failed readback cannot trigger this retry.

The controller expands nested destinations into a parent navigation if necessary and one current `press` ID. `gmail_compose` is a planning key only. It cannot launch an editor URL. A foreground Chrome button uses one unmodified left click. Its point comes from the freshly resolved accessibility element. A covered button uses only the restricted Accessibility path. Launching a site invalidates the previous labels. See [automatic window selection](windows.md).

`canvas_text(x,y,text,color)` creates a single label. The coordinates use the full target window and range from zero to one. The text must fit on one line with 1 to 120 Unicode scalars. The preset is black, red, green, blue or orange. The controller offers it only for a user turn in a visible Excalidraw editor with continuous control. The Mac verifies the drawing surface, selects Text, opens Stroke and checks the named color against the hex field. It then opens an empty editor, inserts the literal and checks the readback. Its timestamp measures text dispatch. Placement and final appearance require checking the drawing. A failed or interrupted insertion ends the attempt.

The web link identity includes the page, element, bounds, title and destination. A local hit can be on an owned heading or text child instead of the geometric center of the enclosing link. After a click the controller waits for a timestamped reaction. Old result IDs block further input. Without usable labels the controller requests one visual decision. A positive observation on an animated page permits a fresh planning step. If the observation is inconclusive, a later frame at least 1.6 seconds after the first reaction goes to the planner. The planner checks the visible content and can wait if the page is still loading. The link activation never establishes task completion or permits the search to be repeated.

The [Mac control scan](../mac/Sources/Doppio/ControlScan.swift) checks document identity and location before and after discovery. If a foreground public page repaints during the scan, at most 500 ms may separate the two published frames. Only button and search result IDs and labels survive on that path. The observation omits the service and editor flags. A new image still invalidates the preceding labels. A named press requires fresh resolution and a final hit test. Coordinates, field edits and human reviews retain their pixel checks.

An inbox without an open editor can report the registered service during a repaint only with locally revalidated mailbox navigation buttons. The same 500 ms limit applies. A changed document or URL drops the scan. This path excludes fields, contact suggestions, send controls and draft contents.

After a named press, the fast decision may nominate one of up to twelve fresh, distinct button choices. Prior IDs are excluded. Duplicate labels, larger choice sets and unclear continuations go to the reasoning planner. Each effect requires its own scope decision and live control check. For an outcome prompt with up to four candidates, selection, safety and effect scope can share one visual request. A complete scan of explicitly enabled modal candidates allows up to six in that review. Each check names its button. A fresh, enabled modal button can end the quiet wait after the configured pacing and capture fences. A modal with no enabled buttons still blocks completion.

## Editing a Premiere timeline

The controller proposes one typed `key` operation per step. The native writer checks the exact window, a local Premiere project and a live sequence with no modal or active field. Premiere can return an opaque focused element, including after the operator activates the Timeline panel. The Mac reads the active panel border and targeted track header from the same foreground frame. It checks them alongside the sequence controls in Accessibility. The focus shortcut itself can be proposed before the timeline is active. Any operation involving a different window or stale pixels stops before posting.

Each split, selection and ripple trim requires a separate model decision. A ripple trim also requires a positive check of the current request and selection. The routine flag alone cannot authorize the trim. The native writer checks the project, frame and linked selection again before posting. Project paths stay local. A receipt confirms a posted key. Check the edit in a fresh frame and inspect the timeline duration independently.

## Selecting and formatting text

An editor hint can nominate an exact passage from a request. No editor value or range offset enters the choice menu. The first review checks which passage and style the user requested. An existing highlight is optional. If the editor omits its visible character range, the Mac can use a bounded whole range when its glyph bounds fit the field and window and an independent hit belongs to that editor. The requested range still needs its own readback and ownership check.

A foreground read-only `reply` may carry an optional `read_window` equal to the observation's window identity. An exact answer of up to 120 printable characters may name a selection on that uninterrupted surface for 60 seconds. The next request must actually ask for the selection, and both parties recheck the binding. A missing or expired readback grants nothing. A viewport move retires this readback. The answer supplies no authority for a style or a write. A newly named selection can move off an earlier selection only after resolving the new literal uniquely in the visible editor. Formatting cannot move to a different range this way.

Use `select_text` for a requested literal from the committed utterance or the exact verified readback above. The wire object includes `text` and `then`. A null `then` requests selection only. A nested `style_text` specifies `style` (bold, italic or underline) and a Boolean `enabled`. Each effect is a separate silent proposal, with its own review and receipt. The second proposal must match the nested style request exactly. For a fully enumerated field without native focus evidence, the first visual decision covers both effects. After the exact native selection receipt, the second review can run locally if the editor, control inventory and surface still match and the latest selection view is current. A later toolbar repaint on that path requires a new visual review. The native writer still requires its one-use selection proof and separate style readback.

The [Mac resolver](../mac/Sources/Doppio/ExactText.swift) checks the focused text area and an unambiguous visible range at grapheme boundaries. It can distinguish repeated text when the exact occurrence is already selected. An editor with a verified writable range needs no pointer localization. If the editor lacks a usable visible range, a local [Vision crop](../mac/Sources/Doppio/VisibleText.swift) can propose a point for an independent Accessibility range check. The Mac selects the range if writable, or tries one verified double-click if it is read-only. Only exact readback allows a style proposal. A selection already in place posts no input. A live heartbeat on identical pixels can establish liveness in that case. A selection using a visual binding requires a fresh image after input. A synchronous Accessibility setter can repaint before returning, so the Mac timestamps the call at entry and also requires a successful return and exact range readback.

The next proposal consumes the local selection proof, which expires after 45 seconds. A standalone, user-named native selection may supply a reference for an explicit style in the immediately following turn. A nested style is limited to the same turn. A prior screen answer cannot authorize a style. The writer verifies the field, document, range, content and uniform style. AppKit can omit the underline attribute for plain text. A separate rich-text read of the same range can confirm plain text. When an editor omits a style property, a [verified formatting toggle](safety.md) can supply independent evidence for a single run. The writer posts at most one shortcut, skips it when the requested state is already present and verifies the result. Ambiguous matches, conflicting attributes and unconfirmed changes stop the attempt.

A request specifically for `click` with `button="double"` can use the raw gesture path. The Mac binds a text hit before review and revalidates it before posting two down/up pairs with counts 1 and 2. A native item open requires a separate binding. Approval cannot authorize a generic fallback when text evidence is missing.

The numeric counters `double_click_posted`, `selection_nonempty` and `style_shortcut_posted` distinguish event dispatch, a nonempty native selection and dispatch of a formatting shortcut. None establishes which word was selected or whether formatting was applied. Selected characters and range offsets stay out of telemetry.

## Focus traversal

A complete, sequenced foreground `controls` observation may mark one unique field with `tab_origin: true`. A single-line editor uses `AXEmptyField` or `AXFocusedField`. A browser observation can also mark a nonempty `AXInsertField` when the focused web text area has a verified zero child count. A browser service must be present and the editor flag must be off for this case. The Mac requires a collapsed caret, a verified owner and a safe page for web fields. A modal, an incomplete scan, a shortcut workspace, a competing completion, protected input or a repaint during scanning prevents this hint. No field contents or selection offsets are transmitted.

An image clears its predecessor’s control evidence. A new complete scan can confirm the same focus on a later capture without another model decision. For a focused editor the Mac can start that scan immediately after a heartbeat, with at most one scan running and a 300 ms interval between scans triggered by changed images. The Mac treats an explicit false popup flag and an empty list of selected children as inactive. Active or unrecognized states block the hint.

The local inventory revision covers the service, editor, shortcut scope, modal state and control properties sorted by ID. An intervening focus or inventory change retires the earlier review even if the original controls return. The controller rechecks the surface, focus and capture clock after any speech hold. The Mac still checks the actual field against the current frame just before posting. An unbound visual decision still requires the reviewed pixels.

For a direct Tab request the controller may bind a `key` action to that control with the optional `origin` ID. Only `tab` with no modifiers or one `shift` is valid. With verified focus, a leading transition may introduce a new, explicitly named single gesture. The current instruction still has to supply the key and direction. A reference to an earlier gesture alone is insufficient, and a second clause requires planning. The user must explicitly request one gesture. A separate review checks the exact key and scope. The host resolves the ID and rechecks focus, document, selection, ownership, generation, expiry and image at dispatch. No other action may reuse that binding. A peer without the hint retains the visual review path and receives the previous key shape. Deploy the updated controller with the Mac client because older strict decoders reject new control fields.

An incomplete native scan retires all named controls, field IDs and traversal hints. A separate AX probe can attach an opaque `document_focus` to that event after proving a focused, non-protected text area in a standard window. A complete native scan can include the probe only for its sole focused field outside a modal or specialist workspace. A new image has no focus evidence until its own scan arrives. A missing probe or different owner retires the previous generation.

A routine `action` envelope can echo this 16-digit hexadecimal host token for an explicitly requested scroll, an unmodified page key, verbatim typing, selection or style. The action payload and model have no access to the token. The host rechecks ownership at dispatch. Scrolling must hit the focused editor. Insertion needs an empty selection and exact local readback. For a scoped selection followed by a style, two separate receipts are required. The second effect uses the verified local range even if selection highlighting or a toolbar repainted. No mouse coordinate is derived from a stale frame.

A complete Chrome scan can mark an `AXLink` with `listing_peer` when the current HTTPS path and host match and the query differs. This Boolean is a navigation hint. URLs and query values remain local. A distinct, unambiguous label can identify a page transition without another image. Duplicate labels, ambiguous links or changed evidence cannot select a destination. Only the Mac can check the actual hit and URL at dispatch.

## Adjacent field operations

A successful timed receipt may carry `next_input` set to `type` or `tab`. For one routine operation in the same stream, the controller can echo that receipt ID in the `continue_from` envelope field. Both fields are optional in protocol v3. They are absent from generated actions, model state and metrics. Deploy the peers together. A receipt without the hint requires the normal observation path for a dependent field action.

The Mac consumes the proof on the very next proposal. It expires within two seconds and is scoped to one turn, document, foreground surface, AX field, length and collapsed caret. A verified field click permits typing. The correct UTF-16 length and caret deltas after typing permit plain Tab. Only a move to another empty eligible field in the same document permits typing after Tab. The gate checks focus and authority again. Modified keys, protected fields, modal changes and mismatched receipts cannot inherit that proof. Revocation retires it immediately. The hint describes a precondition for the next action. It makes no assertion about task success.

## Named fields and revisions

Fields expose an opaque ID and a label. Discovery excludes field values. A complete document walk determines field ancestry. In a single modeless web application dialog, only the panel's fields can be offered for named entry. The local ID includes the panel identity. Buttons and Tab bindings stay unavailable in that panel. The Mac asks Chrome to resolve the field location, then uses a fresh system-wide hit to detect covering windows. It matches the element, label and point and rechecks the document, ancestry and modality before dispatch. These probes are read-only. No input event is retried. Blocking prompts and native sheets retain their modal scope. After an insertion the Mac may read the range it just wrote.

| Role | Available operation |
|---|---|
| `AXEmptyField` | `fill(fields)` takes one to four distinct `{id,text}` entries in order. The Mac must verify zero characters for each. |
| `AXInsertField` | `insert(id,text)` targets a single named Chrome web text area that may already have content or an unknown length. Focus must yield a collapsed selection. |
| `AXFocusedField` | Indicates focus only. It grants neither named operation. |

Each entry is one plain-text line of 1 to 1,000 characters. The Mac rechecks the page, actual hit target, focus, selection and cancellation. Positional verification compares the caret delta and, when the initial length was available, the length delta in UTF-16 units. The writer never submits a form or retries an unconfirmed insertion. An interruption can leave partial text.

The optional `control.revision` flag defaults to false and requires both `control` and `continuous`. Only the exact successful receipt `Verified inserted range. Nothing submitted.` enables a correction for up to 60 seconds. The next `revise(id,before,after)` proposal must target that same foreground Chrome field and reproduce the entire verified insertion in `before`. The replacement is a different single line of up to 1,000 characters. Empty `after` requests removal. The operation requires a matching request and [local range verification](safety.md#authority) and ends the turn. Caret movement, a visible text match or an editor without writable selection support cannot establish this permission.

After a verified field click, the controller can use a fresh same-window observation following the receipt even when only a thin caret changed. The focus signal is ignored for typing, other gestures, background windows and other applications. A focus receipt alone never proves insertion.

If the Mac posts every chunk of a routine `insert` and reports only an unconfirmed caret or length, the controller may [verify the visible addition](backend.md#verifying-a-named-insertion). This read-only branch ends the turn. No remaining operations or retries can run. An inconclusive result leads to a question.

## Single directions

The first manual arrow on a verified board requests `play` with one direction and `autonomous=false`. A successful receipt binds the game without sending a key. After another frame, one `move` carries the selected direction. The controller may reuse that binding for up to 60 seconds. Each subsequent command still needs a fresh model choice and native checks. An arrow alone never starts autoplay.

`manual_input_ms` runs from submission to the key receipt, including initial binding if needed. `first_output_ms` may end earlier at the `play` proposal. Spoken directions follow the selected recognition provider's turn boundaries, including the [batch pause rules](turns.md#timing-and-interruption) when using batch ASR. A provisional transcript cannot trigger a keypress.

A native preflight refusal for a changed board with no posting timestamp can trigger a bounded frame refresh before the key is sent. Timeouts, unclear outcomes and delivered keys never trigger a second keypress.

## Guidance and live subtitles

The [annotation operation](guidance.md) resolves creation, replacement, field edits and removals in one transaction. The event carries the whole resulting scene. Desktop guidance marks require the identity of the captured foreground surface. Physical interaction or a focus change clears the marks. A mismatched event can update only the independent subtitle. A single overlay can request silent delivery, while the subtitle's `silent` switch lasts across replies until hidden or changed. Color and background are independent sRGB values.

Only direct speech and typed requests can select the [captions operation](captions.md). Each call updates one session-owned object. The model sees its current properties in `assistant_captions` and may patch visibility, normalized display coordinates, size, color, whole opacity and background opacity or reset the style. It proposes a single operation per step. A subsequent step can inspect the applied settings in `recent_operations`. The receipt confirms the controller’s state, not physical display visibility.

The service feeds the same reviewed string to speech synthesis and the reserved `doppio-caption` mark. Ordinary overlays cannot use this ID. The mark requires no desktop writer and never mirrors microphone input. Clearing annotations leaves it alone. Pausing, ending or cancelling removes both layers and resets caption settings. A new reply replaces the text while retaining its settings. The client may display text before batch synthesis returns and holds it during playback. Synchronization is per reply, without word timestamps.

For a simple style change with the subtitle as the only referent, the live intent decision updates the visible text immediately. A separate reasoning request receives the actual before and after style and can only issue a spoken acknowledgement. The decision model checks the acknowledgement against the applied change. Revocation can cancel that reply without rolling back the visible edit. A request for a particular font size or a compound instruction goes through ordinary planning.

## Client contract

[Inbound schemas](../doppio/domain/events.py) select the message type by `event`. The [stdio adapter](../doppio/adapters/stdio.py) rejects unknown fields, wrong types and invalid values, emits a generic pause and disarms. An oversized record terminates the service because the next read could begin inside a record. Send only positive integer epochs up to 2⁶³ − 1. Every start, pause and stop must use an epoch strictly greater than the last one. The service ignores well-formed stale events.

The following example starts a keyboard-only guidance session, submits a request and sends an optional client duration. Each line is a separate request.

```jsonl
{"event":"control","epoch":1,"mode":"start","pace":"normal","effort":"default"}
{"event":"say","epoch":1,"text":"Explain how to use split view."}
{"event":"timing","epoch":1,"name":"visible_ms","ms":233.4}
```

- `mic`, `voice`, `proactive`, `control` and `assisted` are independent booleans that default to false. The `assisted` and `continuous` capabilities require control. With `continuous` off the controller omits routine eligibility. A model cannot supply this flag inside its plan. The server intersects any supplied `apps` list with its known application keys. Only the first 2,000 characters of `instructions` enter a plan.
- `frame.seq` increases across the epoch. An initial frame or a change of app or window requires image data. A later frame with the same app and window can omit the image to reuse the previous bytes. Encoded image data is limited to 3,000,000 characters. New image data invalidates previous labels. A `controls.seq` from before the latest distinct image or beyond the most recent frame is ignored. A frame that reuses the same image can retain its labels. Up to 50 controls may be reported for the current window with lowercase, 16-digit hexadecimal IDs. A larger complete foreground web scan can send all fields and whole groups of buttons, search results and links that fit. An incomplete scan never supplies IDs. Local field points can accelerate lookup on identical views. They never cross the wire or replace a fresh document, identity and hit test.
- `audio.pcm` contains complete signed little-endian mono samples at 16 kHz, with at most 65,536 base64 characters per block. Instructions above 5,000 characters stop the current turn with an error. The service passes up to 1,200 characters of receipt readback to the next step.
- `timing.name` accepts `visible_ms`, `playback_ms`, `stop_ms`, `review_open_ms`, `review_clarify_ms`, `review_cancel_ms`, `review_redirect_ms`, `review_expire_ms`, `review_revoke_ms`, `review_ms` or `approved_ms`. Send a finite elapsed value between 0 and 3,600,000 ms. The service never subtracts timestamps from different machines. The [metrics sink](../doppio/metrics.py) accepts allowlisted names and numeric values only.

The optional `detector_ready_ms` metric measures successful detector prewarming, including model load. `turn_commit_ms` runs from the last voiced block to a final transcription. `first_output_ms` starts at submission and ends at the first emitted reply, overlay or proposal. `playback_ms` runs from the Mac receiving the committed utterance to scheduling the first audio block. `stop_ms` measures clearing local playback. These measurements exclude acoustic latency. `review_ms` measures operator deliberation and `approved_ms` runs from approval to receipt. Neither proves completion.

## First response timing

The Mac waits silently for an actual reply or desktop action. It never schedules local speech or a notice based on elapsed time. Older version 3 peers can send the optional `progress_voice` flag. The client validates its type and ignores its value. New services omit it.

## Screen evidence after input

The optional `control.pointer_hover` flag defaults to false and requires continuous control. A typed or spoken request can propose one reviewed routine `hover(x,y)` on fresh foreground pixels. Coordinates use the same normalized window bounds as a click. Hover sends a mouse move only. The existing `move` action still means an arrow key.

The Mac sends positive integer nanoseconds up to 2⁶³ − 1 from one monotonic host clock. `frame.captured_at_ns` comes from ScreenCaptureKit's display time, before JPEG encoding. A frame up to 32 ms early waits asynchronously for its display deadline. Missing, zero or implausible timestamps remain unknown. Duplicate images retain the first display time. A superseding sample invalidates a pending wake-up. `receipt.posted_at_ns` records the final native input, including the last key-up of a text insertion or the second mouse-up of a double click. A launch records the time just after its request. Permission grants, denied operations and adapter readbacks omit this field. Python keeps its own deadlines and never compares its clock to the Mac's.

After the matching successful receipt, the controller checks the latest image and the sequence and time of its last distinct change. The image must follow proposal submission in sequence and its capture time must be strictly greater than the input time. A changed image that arrived before the receipt can qualify immediately after the configured pace. A delayed pre-input image, equal timestamp, missing capture time for a timed input, or heartbeat cannot establish a reaction. With an older client that omits the post time, a distinct image must arrive after the receipt callback. That compatibility rule cannot detect every delayed capture. Upgrade both processes together.

| Operation | Evidence and deadline |
|---|---|
| Hover | Require a successful timed receipt. A final hover can finish without changed pixels. A follow-up step requires a changed view captured after the hover. |
| Ordinary input with another step, delegated moves and hits | Keep the chosen pace or movement interval. Allow up to 1.5 seconds more for changed pixels on the same app and window. |
| One timed manual arrow | Observe for up to 650 ms. Record `manual_changed`, `manual_unchanged` or `manual_unconfirmed` for a verified pixel change, identical view or change without qualifying timing. A stalled stream revokes the binding. Never repeat the key. |
| Single document movement | A scroll uses signed lines. A viewport page uses `key` with `pageup` or `pagedown` and no modifiers. Only observed motion on the same foreground surface can supply the next movement reference. |
| Timed final click, press, drag, scroll, typing or Enter | Check for a reaction for up to 1.5 seconds without requesting another model decision. Other final keys may have no visible effect. |
| Direct button activation for a registered view | Wait up to three seconds for changed pixels. A nested editor then needs a new editor route or at least two newly exposed field labels in the same service within two seconds. A hover alone cannot verify it. |
| Application launch | Wait up to eight seconds for the registered destination. Web searches and named Chrome pages also require different pixels. A selected result must leave the previous view. |
| Send, camera and assisted integrations | Check the specific request and retain the operation's dispatch and readback rules. A visual change cannot confirm delivery. |

Takeover, cancellation and view revocation invalidate a wait. A timeout stops the operation without replaying it. During native continuous control the service reports an inconclusive outcome without asking the user to verify the operation. The conversation flags the attempted action as unconfirmed. An unrelated animation can still change pixels. Check the requested outcome independently. Numeric `settle_ms` includes pacing and waiting. `settle_timeout` counts exhausted response budgets. The additional signals `settle_no_frames`, `settle_unchanged` and `settle_wrong_view` distinguish a stalled stream, unchanged pixels and missing qualifying evidence. For nested views `editor_verified_ms` starts after the click receipt and includes the screen-change wait. `editor_unconfirmed` records an expired or ineffective attempt.

A click with an unchanged view and no verified focus is a technical stop. No text follows it and no pending clarification invites the user to restate the task.

## State transitions

- The host sends the initial `start` automatically when setup, the service and an eligible window are ready. Each start begins a new epoch, clears prior media and starts only requested sensors. Keyboard sessions have no microphone dependency. A typed command waits for a permitted frame. Pausing or hiding the bar cancels pending startup. A new typed request or microphone click can resume a paused session.
- A physical takeover cancels current work. During an active task, input addressed to a different app can continue even when the event and focus change arrive in reverse order. A pointer move alone leaves a routine task active. A deliberate takeover blocks new input until the service acknowledges its serial. Escape and protected input can pause the session.
- Pause drops media, work, leases, marks and playback. Only the context expiry timer continues. Each start sets a monotonic deadline using `runtime.session_minutes` (30 by default). A start before the deadline preserves the conversation and replaces the timer. The service checks the deadline again on start so a delayed callback cannot carry expired context into a new request.
- At the deadline the service clears task context. It disarms an active session and emits `pause`, or expires an already paused conversation silently. The Mac also enforces the active session deadline and sends `stop` if its timer fires first.
- Task cancel keeps the session and clears current task state. Double Escape and the Dock stop command end the session and clear model memory. Draft text in the bar remains editable. A physical stop never waits for a network response.
- Outside a [pending action question](#answering-an-action-question), speech onset pauses playback only. It does not advance the execution turn. An empty final or background speech automatically releases its own hold. A task remains paused until a resume decision. Side answers keep the writer and window binding. A confirmed correction or replacement advances the turn and requires fresh evidence. A provisional transcript may warm the intent decision. Resumed speech discards that prediction. Typed corrections, takeover and local cancellation retain immediate priority.
- With proactive mode enabled, the idle observer can request one silent guidance step for a changed image after a quiet interval. A foreground command preempts this work. The proactive source cannot dispatch desktop input.
- A review expires after 30 seconds, the service receipt wait after 39 seconds. An original observation over 12 seconds old cannot open a review. A window change or a newer command invalidates outstanding work.
- A routine named button, link, empty field or insertion can survive a repaint when fresh evidence confirms the target. An insertion references the original native snapshot for its caret and length. Other image-bound proposals can wait up to 800 ms for the reviewed image. A transient preflight refusal can trigger one new plan and review within the original 12-second observation budget. Consecutive identical text insertions in one turn remain blocked after dispatch.
- After an acknowledged first-step routine insertion that requests further verification, the controller can compare cropped before and after images of the same region. A visual decision can end the turn silently only if it recognizes the requested edit and finds no additional task. Ambiguity returns to normal planning. This check grants no further input. The question being answered remains available through verification within the same turn.

## Playback and response timing

A `status` may carry `playback` with `hold`, `resume` or `discard`. These instructions apply only to the current turn. Revocation clears the hold. A committed speech turn reports `voice_elapsed_ms` when the acoustic boundary is known. The Mac uses this duration to include recognition and turn detection in its measurements. Provisional pauses never trigger speech or input.

The Mac reports `first_applied_ms` on the first successful native receipt and `first_audible_ms` on the first non-silent playback block independently. Both can occur on the same turn. The service computes `input_gap_ms` between successive successful, timestamped inputs within a turn. Missing host timestamps break the series. Verify the intended result separately. For an activated link, `link_arrived_ms` measures the time from the click to a changed foreground frame with the exact expected destination on the original surface. The destination stays on the Mac.

## Backpressure and recovery

One active planning task, one ASR task, one intent prediction and one playback task can run concurrently per session. Realtime ASR upload and download are separate coroutines. For request-based ASR the turn segmenter processes 32 ms frames while transcription and turn scoring run concurrently. The recognition queue holds 120 blocks and the Mac bounds queued media writes. Audio overflow pauses and reports an error. The player caps scheduled audio at 12 seconds. The controller retains the latest frame, 20 committed input spans, 12 recent operation records, eight folded task summaries and up to 24 marks. The Mac stores recent digests, without a screen recording.

A closed response stream or malformed action stops that step. Provider errors produce a local diagnostic. A stale decision cannot grant authority on another window. A receipt means dispatch or adapter readback as specified by the operation. App-level completion and external delivery require independent evidence. See [backend development](backend.md) for the job lifecycle and [safety](safety.md) for the native authority checks.


## Observation and effect extensions

The optional `control.window_placement` flag defaults to false. With continuous control and explicit review the controller can issue `{"op":"place_window","side":"left"}` or its right-side counterpart. Coordinates and extra fields are invalid. The successful receipt carries `Verified window placement.` only after AX size and position readback. A target selection is a separate operation and never constitutes placement.

A failed `target_window` receipt may include a fixed stage code from [WindowIssue](../mac/Sources/Doppio/WindowDirectory.swift) in `info`. The adapter logs only allowlisted codes. Missing or unsupported codes map to a generic refusal. A diagnostic never grants a retry. Keep the receipt, first nonempty frame and first accepted controls scan separate.

During a repaint a short nonmodal scan can contribute a document-bound named link. A later image retires the binding. Before reuse, check the same document, uninterrupted surface, link order and uniqueness, and perform the native hit test. A bad streamed tail after an acknowledged navigation prefix may be corrected from a new landing observation. The correction covers only outstanding work.

A host can attach an opaque `document` binding and the scan's first capture sequence `scan_start` to a sequence-bound controls message. These are local evidence. Heartbeats do not refresh a scan. A new image retires the old binding. An obscured action with confirmed zero delivery needs a new scan that began after refusal. A typed link refusal uses only `link_document`, `link_identity`, `link_hit` or `link_unavailable` in the detail field.

A control epoch may advertise `launchables`, a local array of application keys, display names and bundle identifiers. Only a unique user-named candidate can supplement the fixed destinations in model context. `open` accepts a key only. Optional `folder_transfer` and `window_close` require continuous control. The former also requires `desktop_folders`. An authorized `move_folder` carries two Desktop leaves. A `close_window` has no arguments and its outer window and sequence identify the foreground target. Both actions are single, silent, terminal proposals requiring routine review and native readback. Older hosts omit these capabilities.

## Chrome readback

A successful, timestamped receipt can carry one optional `browser_effect` value from
`navigation`, `route`, `popup`, `focus`, `checked`, `expanded`, `selected`, `scroll`
or `value`. Only the focus result carries `focus_verified=true`. Bind it to the
pending action ID, operation and foreground Chrome surface. A refusal cannot
carry this field. A posted key or unknown delivery proves no browser result.

The effect belongs to one settlement and does not become a reusable observation.
A new scan can complete on the same capture sequence. A heartbeat never
changes the capture time of the pixels. The resulting page still needs its own evidence
for reading content, planning another step or declaring the task complete.
See the [Chrome host](../browser/README.md) and [acceptance runs](../benchmark/browser_use/README.md).
