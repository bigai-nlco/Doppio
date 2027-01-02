# Chrome interaction acceptance

These opt-in checks run on a Mac with Google Chrome, Node 22 or newer and Playwright. They create temporary Chrome profiles, load the [shipping extension](../../browser/README.md) over an automation pipe and register a private Native Messaging host. Only those profiles use Chrome's extension debugging test switch. No personal tabs are attached. Separate each task's process, routes, metrics and user data. Use a private directory for the results.

## Runs

- `make test-browser-extension` runs the independent delivery matrix and the offline reference flows. No models are called.
- `make test-browser-controller` uses the configured Live APIs and a disposable online board. It can incur charges. Requests enter at the completed utterance boundary. No microphone or audio services are used.
- For a visible delivery test run `DOPPIO_TEST_HEADFUL=1 node benchmark/browser_use/check.cjs "$(command -v playwright)" 1`.
- For the signed client test, build the separate diagnostic program via `bash benchmark/live_audio/build.sh --candidate --browser-check`, then run `node benchmark/browser_use/native.cjs "$(command -v playwright)"`. The test requires existing accessibility and screen recording access. It checks the new Chrome process ID, a synthetic document, the web-area mapping, the native client exchange, the trusted DOM hit and the expanded control. It does not authorize input on a personal page.

A complete run with machine-readable measurements can be reproduced with the following commands. Use a new directory for each run. A nonzero exit reports failed cases, which remain part of the data.

```sh
umask 077
d="$(mktemp -d results/browser-use.XXXXXX)"
node benchmark/browser_use/check.cjs "$(command -v playwright)" 5 > "$d/controls.jsonl"
DOPPIO_BROWSER_METRICS="$d/inputs.jsonl" .venv/bin/python -m benchmark.browser_use --live > "$d/tasks.jsonl"
.venv/bin/python -m benchmark.browser_use.report --checks "$d/controls.jsonl" --tasks "$d/tasks.jsonl" --inputs "$d/inputs.jsonl" > "$d/summary.json"
```

Use `--groups web context interaction` to select suites or `--tasks` to repeat individual scenarios. Keep reruns separate. The web group includes the public board and three isolated travel forms. The context group covers search, repeated navigation, window references, refusal and stale evidence. The interaction group includes page and nested scrolling, tab lifecycle, download, drag, outcome review, visual tasks and continuous play. Some composite scenarios repeat the same underlying tasks.

## Evidence

| Measurement | Definition |
|---|---|
| Independent delivery | A trusted pointer hits the requested element, with no extra input, followed by independent page readback. Disabled input, overlays, wrong window, reload, expired ticket and abort must receive no click. A blocked link and an unrelated animation must remain unconfirmed. |
| Controller score | The evaluator checks all required intermediate events and final state. An absent expected click, incorrect order, wrong readback, skipped work or timeout fails the scenario. |
| Unexpected clicks | In labeled common scenarios, count trusted destinations in excess of the expected multiset. Travel uses permitted control identities with at most one activation each. Page and nested navigation use independently observed link clicks. Other gestures, setup, board acquisition and downloads have their own checks and are excluded from this denominator. |
| Latency | Nearest-rank percentiles. First action starts at the committed utterance and ends at the controller proposal. Transport starts before prepare and ends at the returned evidence. Board gaps use successive effective moves and include model and observation time. |
| Calls | Count every recorded attempt including abstentions and rejections. Separate roles, stream records and receipts. A multi-receipt stream can finish generating before the first action. |
| Streaming | `eligible_prefixes` counts first records available for early review. `review_overlap` counts reviews started while their producer was running. `dispatch_overlap` records entry to dispatch with a live producer. `dispatches_during_plan` independently checks the controller timeline. `max_receipts_per_stream` counts reuse even if generation finished first. |
| Motion | Compare the effective gaps with `input_samples` for host work and observation delivery, and with per-step decision IDs and model spans. Report stops, ineffective inputs and missing samples. The final independent readback can precede takeover before the controller processes that frame. |
| Coverage | Use `instrumented_turns`, `omitted_calls` and `omitted_events` to distinguish unmeasured activity from zero. The trace keeps aggregate counters plus the first 32 and last 96 calls, first 64 and last 128 events and latest 64 operations. Timings can overlap. |
| Scope | Playwright supplies fixture setup, screenshots and independent assertions. Browser actions use the same extension bridge. Setup searches, tab management, downloads, drags and host-only effects have separate fixture adapters. The controller harness does not exercise the entire Mac gate. |

Input metrics contain operation, fixed result categories and elapsed time. Do not store screenshots, model text, user input, page URLs or field values in the report.
