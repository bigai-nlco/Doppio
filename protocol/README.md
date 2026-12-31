# Swift and Python wire checks

Run `make setup` and then `make test-protocol` on macOS. For a Python-only check, run
`.venv/bin/python -m unittest tests.test_protocol -v`. Both use synthetic data and work
offline after setup. They need no credentials, desktop permissions or live model calls.

The shared examples include a successful field receipt with `next_input` and the following scoped `continue_from` proposal. Both peers must ship together. The Mac retains all AX ownership evidence locally.

The fixtures also cover plain `view_changed` and the optional `sheet_return` proof. The proof binds a receipt ID, opaque parent key and turn for read-only outcome review. It never authorizes a window switch or a new action.

The `controls.static_sheet` example covers a sequenced native modal result with no actionable controls. Python checks incompatible fields and Swift checks the emitted record against the shared fixture.

## What the checks cover

The [v3 schema](doppio-protocol.v3.json) describes one JSON record on either inherited
pipe. Its `$defs.client` and `$defs.service` entries select the direction. The
[generator](contract.py) uses the service's [inbound validator](../doppio/domain/events.py),
the [action types](../doppio/domain/actions.py) and the input size limit from the
[stdio adapter](../doppio/adapters/stdio.py). The outbound declarations describe
the service dictionaries, including the four operations delegated under a native lease.
A frame can append `additional_windows` to a full 16-entry `windows` list.
The service validates the combined directory before choosing any target.
The version identifies a checked-in contract. There is no version field on the pipe.
Version 3 extends `Key.key` with `pageup` and `pagedown` and `Timing.name` with
`first_audible_ms`, `first_applied_ms` and `link_arrived_ms`. The original
[v2](doppio-protocol.v2.json) and [v1](doppio-protocol.v1.json) schemas are retained.

* [Messages](fixtures/messages.json) cover every event and desktop operation. The
  [Python suite](../tests/test_protocol.py) checks JSON Schema and strict Pydantic
  validation, including missing required fields, extra fields and malformed payloads.
  It compares event routes and emitted keys to the service code and operation names
  to the native gate. JSON Schema cannot express every custom model validator.
* The [Swift suite](../mac/Tests/DoppioTests/ProtocolFixtureTests.swift) creates
  records with the app's encoders. A [test peer](exchange.py) reads those bytes with
  the real service validator and writes service records using the normal JSON-line
  writer. The [desktop adapter](../doppio/adapters/desktop.py) builds each action and
  window request. An isolated receiver checks the pending ID and declines every
  request before the peer substitutes a stable fixture ID for comparison.
  Swift decodes the records, checks the event set, and delivers representative
  records to the client with isolated capture, audio and activity monitoring.
  Swift checks window identity and process-specific keys before the peer normalizes
  them. Timestamp comparisons preserve integer nanoseconds above 2⁵³.
* [Scenarios](fixtures/scenarios.json) exercise delayed frames, receipt matching,
  cancellation, takeover, stale turns, routine eligibility and playback completion.
  The `approval` field can restrict a foreground action to a purchase or admin
  confirmation. It cannot accompany `routine=true` or grant authority. The host
  can independently require a stricter check on a verified target. A synthesis completion
  record says nothing about whether the device has drained its queue.
* Swift checks the service envelope before delivery, including the distinction
  between JSON booleans and numbers. The native gate remains responsible for
  checking the action, permission, target and current state at dispatch. Fixture
  validity alone never authorizes an action.

[Input recovery tests](../tests/test_input_recovery.py) also check paired frame-transition metadata, refusal reasons, delivery state, partial form counts and both arrival orders for an activation receipt and fresh pixels. The optional v2 fields are produced and consumed by the paired app and service.

## Changing the protocol

1. Update the producer and receiver together. Edit the production models for inbound
   messages or actions and [contract.py](contract.py) for service records.
2. Add valid examples and rejection cases. Keep the Swift encoder cases in the same
   order as the client examples. Include a scenario for a change in behavior.
3. Run `make protocol-schema`, review the diff, then run `make test-protocol`.
   Check in the generated file alongside the examples. CI never rewrites it.

The Linux [CI workflow](../.github/workflows/check.yml) runs the Python protocol tests,
compares the schema to its generator
and checks the [version rules](compatibility.py) against the pull request base or
previous push. To check locally, run
`.venv/bin/python -m protocol.compatibility "$(git rev-parse HEAD)"` against a
committed baseline. A first push with no previous revision or a base without a
schema starts the history.

Run `make test-protocol` locally on macOS to exercise the Swift exchange. The
[release checks](../docs/acceptance.md) also cover native tests and packaging.

An optional new property can stay in the current version. Removing or renaming a
field or event, changing required keys, field constraints, defaults, types or the
client record limit requires advancing `VERSION` by one and retaining the previous
schema. Review compatibility of older readers separately. A strict reader may reject
a newly transmitted optional field. The app ships its two peers together.

## Provenance

Adapted from Freefall's
[protocol tests](https://github.com/walidboulanouar/freefall/blob/818960335a6a40b18035f57f6173a510d3bdac7c/tests/test_protocol_spec.py),
[Swift example checks](https://github.com/walidboulanouar/freefall/blob/818960335a6a40b18035f57f6173a510d3bdac7c/app/Tests/FreefallCoreTests/ProtocolSpecTests.swift)
and [gate fixtures](https://github.com/walidboulanouar/freefall/blob/818960335a6a40b18035f57f6173a510d3bdac7c/tests/test_gate_parity_fixture.py).
See the [MIT notice](../mac/Resources/Freefall-LICENSE.txt). Doppio uses its own
session model, inherited pipes and separate native authority checks.
