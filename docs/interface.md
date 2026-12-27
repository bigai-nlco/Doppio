# Mac companion

The floating AppKit panel hosts SwiftUI controls, a task window badge and an animated companion. The same silhouette appears in the menu bar and app icon.

| State | Native render | Interaction |
|---|---|---|
| Idle | ![Control computer](assets/idle.png) | Type and press Return, or click the microphone |
| Paused | ![Paused with a microphone button](assets/paused.png) | Submit a task or choose **Resume Doppio** in the menu bar to share again. Click the microphone to share and speak. |
| Expanded voice | ![Talk or type with a shared window indicator](assets/voice.png) | Click the waveform to turn off the microphone. The square cancels the current task and leaves sharing active. |
| Compact | ![Listening with a shared window indicator](assets/compact.png) | Click the avatar or label to expand. The black badge shows which window Doppio is sharing. |

The bar adapts to light and dark appearance. Permission requests, errors and confirmation questions remain visible when needed. The examples show the native views with an illustrative microphone level.

## Setup and settings

Use a test account and a non-sensitive window for onboarding. Do not use Doppio to enter a password or grant elevated system access.

On launch, Doppio checks **Accessibility** and **Screen & System Audio Recording**. If either is missing, the setup window shows both. Each switch opens the corresponding macOS permission flow. In **System Settings → Privacy & Security**, turn on Doppio and authenticate with macOS if prompted. The switches reflect the system’s decision. If a change does not appear, quit and reopen the [current build](deployment.md#permission-identity-during-development).

Setup closes automatically once macOS reports both grants. While either is missing, the bar, dashboard and service stay unavailable during initial setup. Doppio shows the setup window once per loss of access. It checks grant status without repeatedly opening System Settings. On initial launch, Doppio starts a desktop session once the service and an eligible window are ready. It waits while System Settings is in front. Losing a grant later pauses control and hides the bar. Restoring access leaves the session paused.

Click the Doppio icon in the macOS menu bar and choose **Settings…**. You can also use the Dock menu or press Command + Comma while Doppio has focus. The window follows macOS light and dark appearance and opens on **General**. During setup, **Settings…** is disabled and **Show Doppio** brings the permissions window forward.

| Sidebar tab | Controls |
|---|---|
| General | **Speak** starts on and remembers your choice. Click the microphone in the bar to start listening. The **Microphone** row shows the current connection. Submitting text from an idle or paused bar leaves the microphone off. This tab also shows sound devices, keyboard shortcuts, focus preference and, while listening, recognized speech. |
| Desktop | See the automatic task window. Choose routine control, assisted commands, proactive hints and action speed. Inspect active on-screen marks. |
| Avatar | Preview expressions, choose a character or import a design. |
| Models | Edit instructions and model speed, inspect service destinations and reveal the configuration file. |
| Permissions | Review the two required grants and the optional microphone permission. |

## Keyboard input

Click the field to give the floating panel keyboard focus while the task app stays in front. Return submits the command once composition is complete. Double-click inside a word to select it. Double-click the surrounding glass to fold the active bar.

To test a physical keyboard separately, run `DOPPIO_KEYBOARD_TEST=1 swift test --package-path mac --filter CommandFieldTests.testPhysicalKeyboard`. Click the centered test field, type a few letters and press Return within two minutes. This opens the production bar with isolated capture, activity and audio objects. No controller receives the text. App-targeted automated keystrokes alone cannot verify physical focus.

## Pausing a task and returning to it

Click the checklist in the expanded bar to inspect tasks without interrupting work. **Recent steps** shows up to 12 proposals. An acknowledgement records a receipt. An observed change means Doppio saw the window change after input. Neither proves the requested result. Check the result before giving a fresh instruction for a task marked **Review**.

Choose **Add note** and write up to 240 characters. Optionally add constraints and remaining work of up to 160 characters each and choose a priority. **Save** stores those entries and two progress counts in local preferences. **Saved on this Mac** holds up to 16 notes. Keep secrets out of notes. **Delete** removes the saved copy.

To carry work across sessions, enable **Restore on next start** on a note. Doppio loads it into the task list as a paused task when space is available. Open the relevant window and choose **Resume** to share the note with the configured model for guidance. A restored task cannot operate the desktop. For actual input give a fresh instruction with `/new`. Finishing or cancelling the restored task switches off its restoration setting and keeps the note.

Immediate chat and questions about the shared view can be answered without a task entry. If you ask a side question while Doppio waits for a detail, you can still answer the original question afterwards. An unrelated new goal can leave the earlier task paused. When several unfinished tasks could match, use the task number to resume the right one.

Ask “How far have you got?” to check progress. Voice requests use [selective interruption](turns.md#selective-interruption) by default. During ordinary foreground work Doppio holds the next input while it checks whether you only want an update. A progress question can leave the original task running. For a local lookup use `/tasks` or `/tasks 1`. Pending approvals, active speech and uncertain effects can still require a stop and recheck. Other management commands replace the running turn.

You can give related instructions together. For example, “Pause the report, then resume the invoices without deleting originals.” If several tasks match, choose one of the displayed numbers by typing `#3` with the actual number. Doppio checks the group first. A failed step stops later work. Completed actions may remain. An unrelated goal while a question is open can be queued for later or inserted first.

Ask for an explanation, a pointer, or both for guidance. Pointing uses the overlay. For whole-document reading Doppio can scroll when control is allowed. Ask about only the visible screen to keep the view fixed. Explicit dictation mode collects text in the bar, including slash commands. End dictation to see the collected text, up to 5,000 characters. Cancel clears it. This mode does not type into another app.

Use the square Stop button to immediately cancel work and clear the session's task history and reminders.

| Type | Result |
|---|---|
| `/tasks` | Show the newest tasks first, with local numbers, status and any last checked outcome counts. |
| `/tasks 1` | Inspect task 1, including its revisions, details and each tracked outcome at its last visual check. Finished tasks can also be inspected. |
| `/pause` | Set aside the foreground task or pending clarification. The microphone and window sharing keep their existing settings. |
| `/queue Check totals` | Save a paused task for the current foreground window. |
| `/priority 2 high` | Choose high, normal or low priority. Normal is the default. |
| `/after 2 1 3` | Make queued task 2 wait for tasks 1 and 3 to finish. Use `/after 2 none` to clear. |
| `/next` | Start one eligible queued task in this window, highest priority first and oldest first within each priority unless you asked to move a task to the front or back. |
| `/new Explain this chart` | Set aside the previous goal and start a separate request with a fresh task context. |
| `/resume 1` | Recheck task 1 in its last verified foreground window. Omit the number to accept the offered return or choose the only unfinished non-watch task. |
| `/detail Figures are in euros` | Supply an additional fact for the interrupted task. |
| `/revise Only check the totals` | Change the scope of the interrupted task. |
| `/auto on` or `/auto off` | Enable or disable automatic return for this session. Pausing the session turns it off. |
| `/cancel 1` | Retire one unfinished task or reminder. Other reminders remain available. |
| `/accept` | Save the latest offered proactive hint as paused guidance within 30 seconds on the unchanged view. Use `/resume` with its number to ask for guidance. |
| `/watch The download shows Complete` | Request one silent visual alert for this window. Enable **Settings → Desktop → Proactive hints** first. |

If the timing of a new task is unclear, Doppio asks which step to start or queue. Choose `#1` to do that step first or `#2` to queue it. For several questions, review each step before answering. The group waits until all choices are bound. When revising several requirements together, explicitly ask to resume after the changes if you want work to continue.

The queue never starts itself. For “When the download finishes, install it”, a successful reminder can unblock a queued follow-up. Use `/next` for a fresh review. The reminder grants no permission to install anything. A failed or cancelled prerequisite continues to block both `/next` and direct resume until you change the dependency. Use `/tasks ID` to inspect blockers, requirement versions, stage order, proposal numbers and recent evidence. At 16 records, Doppio can replace an unreferenced terminal record. Otherwise cancel an unfinished task or clear a dependency before adding another.

For a request such as “Show totals and hide notes”, Doppio can track both results when they can be checked together in the same window. Use `/tasks 1` to see which results were visible, retained, remaining, unknown or unchecked. A retained result was visible earlier in this turn and a fresh comparison found it unaffected after changing panels. These labels describe the last check. Opening the list does not refresh them. A revision discards the previous checklist. The Mac panel still shows recent operations. Checklist details are available through the command field and stay in the current session.

With the microphone enabled, you can say “Resume task two” even when Doppio has offered to return to task one. An unclear or unavailable number prompts you to check `/tasks`. Type `/resume 2` to choose the task directly. When the task opens an app or runs a search, use the verified destination window for later resumes.

If Doppio asks which sheet to review, type `/new Explain this chart`. When ready, return to the workbook and use `/tasks` followed by `/resume 1` with the actual number. Doppio repeats the pending question. If planning was interrupted before input, it can plan again on the current view. A task marked **review** may have unfinished outcomes or uncertain input. Inspect the result. When resume is available, Doppio checks the current view before planning remaining work. If an operation is unconfirmed, inspect the result and use `/new TEXT` for a fresh instruction. Answering a question cannot authorize a retry.

If you interrupt a task with another request, use `/new` or explicitly ask Doppio to do that request first. When the child finishes, Doppio offers to return to its parent. Nested requests unwind one level at a time. A failed or cancelled child does not start another task.

By default, Doppio also offers to return after recognizing unrelated speech that interrupted work. **Return automatically after interruptions** allows it to recheck and replan on your behalf. Silence alone never starts a task. A changed window, uncertain outcome or unresolved visual check stops the return. A pending clarification can be repeated without dispatching input.

After you take control with the mouse or keyboard, Doppio waits for an explicit handback. Use **Hand back**, `/resume 1` or a spoken handback. A correction or extra detail alone leaves you in control. If you were answering a question, Doppio keeps your latest answer for handback. Use `/new TEXT` for an independent task. Doppio checks a fresh view for changes you made and can finish a visibly complete task without repeating it. Task titles and alerts can reveal request text to people looking at the screen.

With **Proactive hints** enabled, Doppio can also recheck visible results of unfinished tasks on a changed shared view. Verified goals can finish silently. If a goal appears obsolete, check the task and revise or cancel it. These checks cannot restart actions. An offered hint creates no task until you accept it.

At most four reminders can be active. Doppio checks visible conditions on the shared foreground window while idle, using the configured visual model. A reminder can miss a brief change or a change in a hidden window. It cannot click, switch windows or confirm an operation. Pausing the session retires reminders. Ending the session, expiration and service restart discard task records.

## Action questions

Verified requests can change content or send a message directly. For a purchase, payment or administrator-level system change, the bar shows an action button, **Cancel** and the details. Click the button, click the command field and type the displayed phrase, or speak it with the microphone connected. Check that the field shows focus before typing. Return and the submit arrow return focus to the task before the target is rechecked. A question expires in 30 seconds. With **Speak** enabled Doppio reads the question aloud and leaves the details on screen.

## Animated avatar

![Doppio icon](assets/icon.png)

Open **Settings → Avatar** to select Doppio or Night Roast. The selection persists after relaunch. The compact badge displays the current state. The expanded bar also shows the avatar during work, speech and an approval request.

![Doppio in the seven states listed below](assets/expressions.png)

| State | Visual cue and signal |
|---|---|
| Ready | Subtle hover, gaze and occasional blink |
| Listening | Raised ears and a curious tilt respond to microphone level |
| Thinking | Raised gaze and a sideways tilt while the controller considers the next step |
| Working | A downward glance and alternating ear movement during desktop actions |
| Speaking | Mouth opening follows the current playback level. An interruption or the last completed audio buffer ends this state. |
| Waiting for confirmation | One ear raised and head tilted while an action question is pending. This pose takes visual precedence over speech. |
| Paused | Still pose with closed eyes |

These poses report state. They grant no permission and cannot issue an action. Animation runs only inside the view. System **Reduce Motion** switches to a distinct still pose for each state. Playback takes priority over a concurrent listening indicator on the mascot. The microphone remains connected in a duplex session until disconnected or paused.

### Custom designs

[Compare Doppio, Night Roast and the user-importable Basil across all seven states](assets/avatars.png).

Select **Settings → Avatar → Import…** and choose [Basil](../skills/create-avatar/assets/basil.json) or another local Doppio JSON design. Import pauses active work. Up to eight custom designs can be stored. The app copies validated drawing data into user preferences, so the source file can move. A confirmed removal deletes this local copy and restores the built-in Doppio. The source file stays intact.

The [create-avatar skill](../skills/create-avatar/SKILL.md) documents the vector schema, movement bindings and SwiftUI preview command. In Codex or Claude Code, point the agent at that file and describe a character. For example, ask it to use `skills/create-avatar/SKILL.md` to create a copper owl with illuminated wing tips and show all seven poses. Import uses only shapes and colors. Unknown fields, external references, invalid geometry, duplicate names and files above 32 KiB are rejected.

## Operator controls

- The bar opens at the top center. Drag and release near an upper corner to snap. The panel floats above ordinary windows and joins Spaces. The independent annotation window ignores mouse events.
- Submit an instruction with **Return** or **Send**, or click the microphone. Either action resumes a paused session with the current **Desktop** settings. If Doppio is still loading, the bar shows a progress indicator. Click the square to cancel the pending start. Editing the draft or hiding the bar also cancels it.
- Click the Doppio icon in the macOS menu bar and choose **Pause Doppio** to stop work, sharing and microphone input. The command changes to **Resume Doppio**, which restores window sharing with the microphone off. Doppio leaves any unsent draft in the bar.
- The menu also offers **Settings…**, **Hide Doppio** or **Show Doppio**, and **Quit Doppio**. Hiding pauses work. Showing the bar leaves it paused. Control + Space toggles visibility. The Dock menu still offers Settings and Stop. A system input-source shortcut or missing event-monitor permission can intercept global keys.
- Command + D toggles the microphone in the panel. With listening connected, the avatar opens the expanded field. Double-click the expanded control during a session to fold it. Stop cancels work. Double Escape within one second ends the session. Use the visible controls when keyboard monitoring is unavailable.
- In both bar layouts, the black [task window](windows.md) badge identifies the shared app and indicates whether Doppio can control it. System audio capture stays off. **Run routine actions** starts on and allows foreground presentation and bounded input. Turning it off selects view-only guidance until you enable it again. **Allow scrolling in other apps** extends routine web scrolling to other apps, up to 12 lines at a time. The extra permission starts off.
- **Assisted editor commands** allows the restricted app bridges. **Proactive hints** enables occasional guidance on changed scenes. **Speak** enables Qwen output. None of these settings enables the microphone implicitly.
- Model speed controls reasoning effort. Action speed changes the delay before observing the next ordinary step. Keep focus controls the instruction field after submission.

## Conversation memory

Doppio keeps a short summary, recent requests and actions, and any question awaiting an answer. In a text-only question, quote a distinctive phrase to help Doppio find an earlier request in the same conversation or task. You can also ask about a recent reply or a change in the shared foreground window. [Session memory](backend.md#session-memory) is limited. Ask about a visual change straight away. Earlier views are available for selection for two seconds. A comparison started in time can finish later if the view stays unchanged. Switching windows or pausing clears the buffer. When you pause, it stops sharing and listening immediately. Before the session deadline, choose **Resume Doppio**, submit a new instruction or click the microphone to pick up the conversation.

For a short answer, Doppio may check locally whether the label in your question and the proposed value appeared together in an earlier message. The reviewer can see the matching phrase from your question and the proposed value. If several messages match equally well, quote a distinctive phrase to identify the one you mean.

The timer keeps running during a pause. If the session ends or reaches its time limit (30 minutes by default), Doppio clears that context automatically. Your saved preferences and custom instructions stay in place.

## Saved memory

To keep a preference or a workflow tip across sessions, type `/memory help` in the bar. Finish the current task first. A management command can interrupt running work. Speech and dictation cannot create saved entries. Doppio does not automatically save conversations, pictures or task results as tips.

| Typed command | Result |
|---|---|
| `/memory save preference global TEXT` | Save a preference for any application. |
| `/memory save preference app TEXT` | Limit it to the shared foreground application. |
| `/memory save experience app TEXT` | Save a workflow tip for that application. |
| `/memory learn on` and `/memory learn off` | Start or stop suggestions for this session. Learning starts off. |
| `/memory pending` | Preview the latest suggestion, scope, topic, possible replacement and confirmation code. |
| `/memory accept CODE` and `/memory reject CODE` | Save the preview locally with sharing off, or discard it. |
| `/memory topic ID WORDS` | Restrict an entry to a searchable topic. This clears sharing and workflow reuse. |
| `/memory expire ID DAYS` or `/memory expire ID never` | Set a new lifetime of 1 to 3,650 days from now, or cancel expiry before it happens. |
| `/memory audit` | Check capacity, conflicts for the current services and entries due within seven days. Dates use UTC. |
| `/memory find WORDS` | Search text and topics locally across global entries and the current app, including disabled entries. Results show metadata only. |
| `/memory resolve ID` | Keep this enabled entry and disable the others in its conflict group. |
| `/memory correct ID TEXT` | Preview a correction alongside the original. Use `accept` or `reject` with the displayed code. |
| `/memory feedback` | Show this session’s verified workflow comparisons for the current application. |
| `/memory reset ID` | Clear comparisons and remove pauses for this method. Sharing permissions stay the same. |
| `/memory reuse ID` | Allow an enabled, verified app experience to inform the first planning step. |
| `/memory route ID` | Let intent routing see a match for an enabled note. |
| `/memory consult ID` | After `reuse`, allow one optional lookup of the verified method in the same app. |
| `/memory list` and `/memory show ID` | List IDs, scopes and sharing status, or display one entry locally. |
| `/memory enable ID` and `/memory disable ID` | Allow or stop sharing a matching entry for questions. Enable an app entry while sharing that application. |
| `/memory edit ID TEXT` and `/memory delete ID` | Replace the text and turn sharing off, or remove the entry. |

Replace `ID` with the number alone and `TEXT` with one line of up to 240 characters. You can keep 24 entries and enable four. Entries and sharing choices survive Stop. Storage is local plaintext. Keep secrets out.

### Reviewing saved notes

Run `/memory audit`, then use `/memory show ID` to compare the flagged entries. Enabled notes of the same kind, scope and service configuration with identical topic terms are withheld together, even when the words are reordered. This check can miss paraphrases. Use `/memory resolve ID` in the relevant app to choose one. The other entries stay on disk with sharing off.

Use `/memory correct ID TEXT` even with learning off. The local preview uses the same five-minute confirmation window as a suggestion. Acceptance keeps the ID, scope, topic and expiry, clears verified phases and turns off all sharing. Use `/memory enable ID` to share the new text. The immediate `edit` command skips the preview. Expired entries are removed on the next storage access.

### Learning and review

With learning on, Doppio can send a short typed message to the reasoning service after a successful conversational answer, or a typed goal and broad workflow phases after a verified task. This extra call can incur charges. For example, describe a lasting preference for chart colors, then type `/memory pending`. If extraction is still running, check again shortly. Review the suggestion before typing `/memory accept CODE` with the displayed code. Only the latest suggestion is held for up to five minutes. A new suggestion or a change to storage invalidates the old code. A confirmed change to the same topic replaces the earlier note. Choosing `/memory learn off`, pausing or stopping clears the suggestion and turns learning off.

### Sharing and reuse

Saving leaves sharing off. Use `/memory enable ID` to let the configured reasoning and decision services receive the note for questions. An application scope covers multiple documents and windows. Changing either model name or endpoint requires enabling again for that combination. Answers supplied with notes appear as text only and stay out of conversation history, so you may need to repeat the context of a follow-up. Disabling or deleting cannot recall data already sent.

You can ask what a saved preference or method says. Doppio can report a relevant non-sensitive detail from an enabled note. A note cannot prove that an action took place or authorize another one.

Up to two notes are selected for a question. A preference without a topic is a general default for its scope. Add a topic to narrow it. The question takes priority over the current task. A shared fragment alone may be too ambiguous to select a note. Include numbers and single-letter labels from your topic. An app preference takes precedence over a global preference on the same topic. Matching can miss paraphrases.

A verified experience can additionally be enabled for planning with `/memory reuse ID` in the original application. Only broad phases such as inspection and selection can reach the planner. Manually written or edited tips cannot be used this way. Automatic reuse requires a match for the complete topic.

Two additional choices start off, including for previously enabled notes.

- After `/memory enable ID`, use `/memory route ID` to help distinguish a question about a familiar topic from a new task. The intent service can see the kind and scope of a match and terms from your current request. For a verified method with reuse enabled, a complete topic match can also include broad phases. The note text stays out of this routing request.
- After `/memory reuse ID`, use `/memory consult ID` to allow a new task to look up a method when its full topic is missing. For example, you can refer to the previous method when only one is approved for lookup in this app. A lookup adds one planning call and may incur a charge. When the result is a written explanation, the independent answer reviewer can receive the same phase names. The agent must still check the current view and permissions.

Use `/memory list` to see the active choices. Repeat `/memory enable ID` to return to question-only sharing or use `/memory disable ID` to stop all sharing. Editing the note or changing its topic clears all sharing and removes any recorded phases.

### Workflow feedback

Use `/memory feedback` to see how often a supplied method matched the phases of a verified task. The report separates automatic topic matches (`exact`) from requested methods (`lookup`). An identical sequence counts as aligned. Any other sequence with a shared phase counts as partial. Disjoint means the two sequences have no phase in common. These counts cannot tell whether the method caused the task to succeed.

Two consecutive disjoint comparisons pause that method on the affected path. If the method previously shared a phase with a verified task on that path, it takes three. The same rule applies separately to repeated goals on similar forms when complete control information is available. An unrelated success on another form cannot clear that local pause. Check `/memory audit` for pauses and `/memory feedback` for the number of paused contexts. When a later eligible task independently uses a shared phase, Doppio can offer the method again on the next task. To restore it sooner, type `/memory reset ID` in the app. Pausing or stopping the session clears these counters. Saved notes and permissions stay in place.
