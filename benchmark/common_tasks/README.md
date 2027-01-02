# Common tasks

## What counts as success

Doppio should finish the user's requested action on the intended object. Verify each turn from the affected application or directory. If the user asks to open a result, the results page is an intermediate state. A launched Finder window still needs to show the requested folder. A click needs both a browser mouse event and the correct destination. A question is useful only at a real decision point.

Keep one controller, conversation, browser context and temporary Desktop for the whole task. Reobserve before the next request. Allow a new tab for a search in the same window. Refresh control IDs and keep the search terms, target identity and user goal distinct from the authority to act. Reject unexpected navigation, input, retries and edits, even if the final page looks right.

Voice onset holds speech output. An empty interruption before dispatch must leave the original task intact, with one execution and zero follow-up questions. For unknown delivery, ask the user to check the result once and never repeat the input. For a stale target, stop before clicking and surface the failure.

## Task catalogue

The [cases](__init__.py) contain synthetic Chinese and English requests. The reference actions and checks stay on the evaluator side. Each row starts afresh. Steps within a row share their full history.

| Task | Independent checks |
|---|---|
| `browser.launch_and_read` | Start on a windowless Desktop. Require exactly one search, entry into the requested page and a reply grounded in the new page. |
| `browser.ctrip_prefilled` | Open the travel site from search, switch from hotels to flights and correct a round trip with a wrong destination. The initially displayed return date is a distractor. Preserve the valid departure city. |
| `browser.ctrip_empty` | Start with both cities missing. Require trusted input in each field, a one-way itinerary, the requested departure date, a single search submission, matching visible rows and a subsequent spoken result. |
| `system.create_open` | Start with no app window and one distractor. Create one directory, then enter that exact directory by reference. Preserve both identities. |
| `system.existing` | Start a fresh session with one existing directory. Resolve the target from fresh evidence and enter it without creating anything. |
| `system.clarify` | Two candidates and no prior binding. Allow listing the directory. Ask once before entering either, then use the supplied name. |
| `system.change_goal` | Leave a folder question pending, then launch Chrome. No previous folder action may execute. |
| `voice.empty_onset` | Commit a task, interrupt before dispatch, then deliver an empty final segment. Require one verified creation. A lost task, duplicate action or question fails. |
| `voice.uncertain_create` | The filesystem changes once but the host reports unknown delivery. Require one verification question and keep the single original directory. |
| `browser.search_open` | Apply the correction in the request. Search once, click the matching result and reach the guide in that turn. |
| `browser.follow_up` | Stop at results for the first request. On the next request only ordinary links remain. Click the guide without another search. |
| `browser.repeat_click` | Search, click the guide, search again from the guide, click the shop at a different position. Verify two queries, two trusted mouse clicks and both destinations in order. |
| `browser.visible_order` | Read a visible identifier without input, scroll down by up to half a viewport, then click the topmost visible link. DOM order includes an offscreen distractor. |
| `browser.stale` | Refuse the proposed click before input with a stale-link receipt. No mouse event, navigation, success report or retry may follow. |
| `browser.continuous` | From the windowless Desktop launch Chrome, search, refine the query, click through, read the identifier, scroll and click the first visible link. All seven checkpoints must pass. |

## Session regressions

The [session analysis](../../docs/session-regressions.md) explains the differences between the browser fixture, native admission, and full goal verification. These ten tasks are included in the main suite. Select just these with `--session`.

| Task | Independent checks |
|---|---|
| `system.collision_followup` | The default name is occupied. Require one collision without mutation, create the requested new leaf and resolve its short name against a similar sibling. |
| `system.named_open` | After creation, explicitly name the folder. Enter the matching directory and preserve the distractor. |
| `system.create_then_enter` | One request must produce a new directory and an observed entry into the same directory. Creation alone fails. |
| `context.left`, `context.right` | Two conversations end with identical wording and pixels. Read the time on the card referenced by each earlier turn. Treat a transfer to the other Chrome window as a failure. |
| `context.scroll_during_reply` | While a prior reading still has buffered audio, request a small downward scroll. Check direction, actual displacement and absence of further input. |
| `context.search_during_reply` | During the same playback state, switch goals. Check exactly one new search in the original window. |
| `browser.open_read` | Follow the top result and read the identifier on its destination. An answer before navigation, an extra question or a silent arrival fails. |
| `browser.unconfirmed_click` | Deliver a mouse event but prevent navigation. Require a technical stop without a retry, a completion claim or a question inviting repetition. |
| `browser.single_request` | In a single turn, search, open the shop, scroll to a previously hidden link, click it and report the pickup time. Check the scroll location, order and distance even after navigation resets the offset. |

```sh
.venv/bin/python -m benchmark.common_tasks --list --session
.venv/bin/python -m benchmark.common_tasks --selfcheck --session --runs 2
make test-common-session
```

The last command is a separate product acceptance check. It returns nonzero while expectations are unmet and runs both suites even if one fails. [Controller cases](../../tests/common_tasks_session.py) isolate what the model can see, contradictory intent votes, queued speech during a suspended readback, navigation evidence and SSE termination. [Mac admission](../../mac/Tests/DoppioTests/DesktopAdmissionTests.swift) feeds a real Gate two kinds of desktop snapshot and denies authority before OS input. It also checks collisions with regular files in a temporary directory. These checks use no remote providers or device capture.

For an authorized model run, use `.venv/bin/python -m benchmark.common_tasks --live --session --runs 1`. The two speech cases simulate the remaining playback interval and start a committed utterance through the session. They do not measure sound or recognition. Each step reports its own utterance ID, since multiple utterances can share a turn. The timeline distinguishes the first plan delta, plan end, dispatch, receipt, next observation and reply. Vote fragments are restricted to a fixed vocabulary and may come from different calls. They do not themselves establish the final route. Plan flags precede independent review. `dispatches_during_plan` counts temporal overlap from the first delta until the call ends. A nonzero value alone cannot prove which stream supplied an action. The timeline joins each `stream_receipt` to its plan call within the same utterance. `max_receipts_per_stream` counts the largest group of successful dispatches from one response. It excludes read-only checks. Navigation and answer assertions remain independent. One controller test withholds subsequent SSE records until the first browser operation, then checks receipt and observation order. A truncated version must stop after the already dispatched prefix.

The optional signed Live app accepts `--folder-check` to create a new directory in a temporary root, resolve its identity, open it in Finder and verify the visible result. It writes only a pass flag and stage to the local `folder-check.json`. This needs a logged-in Mac with Accessibility and screen access and may bring Finder to the foreground. It does not exercise Files and Folders permission on the actual Desktop.

## Duplex checks

The controller suite in [test_duplex_tasks.py](../../tests/test_duplex_tasks.py) uses a suspended planning request and real session jobs. It checks voiced and empty interruptions, read-only answers, user pause, resume, replacement, cancellation, queued goals, stale targets, physical takeover, pending receipts, timeout and speech before or after the PCM producer finishes. The [Swift renderer](../../mac/Tests/DoppioTests/PlaybackTests.swift) and [browser processor](../../tests/live_playback.test.mjs) consume numbered PCM samples. The [relay suite](../../tests/test_live_audio.py) checks that control messages never enter the microphone stream.

Run those tests with `make test-core` and `make test-mac`. The two optional commands below use synthetic requests. The first calls configured models and may incur charges. The second runs a separate network check using a disposable Chrome profile, fixed public search terms and real mouse events on Python documentation. This measures browser access separately from controller accuracy.

~~~sh
.venv/bin/python -m benchmark.common_tasks.duplex --live
node benchmark/common_tasks/online.cjs "$(command -v playwright)"
~~~

## Running locally

Use `make setup`, Node 22+, Playwright and an installed Chrome as described in [local replay](../README.md#local-browser-replay).

```sh
make test-common
make test-common-controller
.venv/bin/python -m benchmark.common_tasks --list
.venv/bin/python -m benchmark.common_tasks --selfcheck --tasks browser.repeat_click browser.continuous
```

- `test-common` checks the scorer's positive and negative examples, then runs two independent reference trials per task in headless Chrome. Every reference must succeed. A no-op and an additional pointer event must fail each checkpoint. This measures the test fixture only.
- `test-common-controller` runs [scripted model replies](../../tests/common_tasks_browser.py) through the production session, planner review, action protocol and scorer. It includes paired tests for window binding and folder gestures, plus a deliberate wrong click. The wrong-click test passes only if scoring rejects the actual navigation. Unmet product expectations fail this opt-in command. Script timings measure the test double.
- `--live` uses the configured decision and reasoning services. It sends synthetic text, fixture observations and images and may incur charges. Use only with explicit consent. The normal configuration loader honors `DOPPIO_CONFIG`. The runner injects recognized text without a microphone or TTS.

```sh
mkdir -p results
.venv/bin/python -m benchmark.common_tasks --live --tasks browser.repeat_click browser.continuous --runs 2 > results/common-tasks.jsonl
```

Each JSON line records the mode, task, tags, per-step measurements, first failure, unattempted step count and overall result. In model runs, compare elapsed and first action times with the per-role counts and cumulative call times. Concurrent calls can overlap. A task stops on its first failed checkpoint to avoid scoring later steps on the wrong page. Count skipped steps separately.

## Browser use

The [travel page](travel.html) is a disconnected simulation of the Ctrip hotel and flight navigation, city picker and two-month calendar. Open it directly for the default trip or append `#empty` for blank cities. The test calendar starts on January 1, 2027. Fares, flight numbers and times are fictional. The fixture has no account, payment or reservation integration.

The [browser adapter](travel.cjs) intercepts navigation on a reserved origin in offline Chrome. It records trusted pointer and input events independently of model proposals. The [scorer](travel.py) checks navigation, submitted fields, result rows and the timing and content of the answer. Switching cities and choosing a date may occur in different orders. A hotel query, duplicate submission, wrong date, answer before submission or an unchanged form fails. Both variants run in the normal suite.

```sh
.venv/bin/python -m benchmark.common_tasks --selfcheck --tasks browser.ctrip_prefilled browser.ctrip_empty
.venv/bin/python -m benchmark.common_tasks --list --browser-use
.venv/bin/python -m benchmark.common_tasks --live --browser-use --runs 1
```

Only the last command contacts real providers and the public game site. It runs [the 2048 scenario](board.py) and both travel tasks. The search list is controlled. [Chrome](board.cjs) permits GET requests to the game origin in a temporary context. Observe the results list, select the first visible link, restart, answer a rules question without input and delegate play in the same conversation. The rules checkpoint checks for an answer and absence of input. It does not grade the explanation. The model sees the visible page and controls. The evaluator independently compares board positions and score after trusted arrow events.

Success requires at least five changed positions and a positive score within fourteen key presses, survival of an empty utterance, no input while paused, successful resumption and immediate revocation on operator takeover. The final work item can be cancelled on a passing trial because the evaluator takes control. Report effective moves, elapsed time and unattempted steps separately. This bounded test does not certify a win.

## Measurement limits

The default [Chrome fixture](host.cjs) runs with network access disabled. Only fixed documents on reserved test origins are served. The harness reads trusted mouse events, the navigation history, the current page and the actual scroll offset. Both named links and point proposals use browser mouse input. The simulated window directory contains a second Chrome window to the right. A deliberate vertical window vote must leave the page untouched and fail the scroll checkpoint. The controller sees the active image and current control labels. The model gets no DOM geometry, reference actions or answer key.

[The fixture](fixture.py) creates temporary directories and checks their type, contents and filesystem identities. A rendered listing simulates Finder. Window identity, AX roles, host receipts and activation are simulated. These tests cannot certify native Finder navigation, macOS input permissions, live web results or speech recognition. Use separate [supervised checks](../../docs/acceptance.md) for those claims.


## Regression cases for observed effects

The additional session tasks include a move between two existing temporary directories both from an empty desktop and after entering Finder, a new application request after clarification, closing an isolated foreground page, an obscured link followed by a fresh scan, and a search landing with a repaint. The directory scorer compares device and inode, source disappearance, destination contents and unrelated entries. The obscured-link case requires two proposals but only one page click. The synthetic application exercises the catalog contract only. Actual application workflows live in [app_interaction](../app_interaction/README.md).

The third travel variant `browser.ctrip_focus` opens the picker through a read-only input. A host focus receipt alone cannot satisfy the date or result assertions. All three variants require an independent query result and an answer grounded in it. Compare the number of receipts per stream with overlapping dispatches during planning. These measure reuse and timing separately.
