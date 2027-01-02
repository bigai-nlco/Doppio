# Release checks

Test each release from a clean checkout using the locked dependencies. Use a disposable Mac account or non-sensitive documents for interactive checks. Keep the current build, endpoint roles, language, input and output routes and operating system fixed when comparing results.

## Offline checks

- [ ] `make setup` creates only missing private configuration files. A subsequent setup preserves existing values.
- [ ] `make test` passes on macOS. Run `make test-core` independently on Linux.
- [ ] `make test-protocol` validates the checked-in schema and both implementations against the same fixtures.
- [ ] `make candidate` builds the Swift executable and Python helper, starts the service with the public template, verifies signatures and audits the archive. Verify the SHA-256 file beside the ZIP.
- [ ] Extract the ZIP into an empty directory. Verify the bundle with `codesign --verify --deep --strict Doppio.app`. Confirm the installed app can find its private configuration without a checkout.
- [ ] Review the [distribution requirements](deployment.md), dependency notices and rollback copy before publishing anything externally.

## Supervised checks

Obtain consent before connecting providers or enabling audio. These checks may incur charges. Never use a real recipient or shared project to verify a reversible operation.

| Area | What to verify |
|---|---|
| Startup | Withhold one required grant. The permission window must prevent capture and input. After granting both, open a safe window and verify the badge. The microphone stays off. |
| Text | Type a request with a physical keyboard and an input method. Press Return. Check one committed turn, then interrupt a second turn with a correction. |
| Voice | With both system routes available, verify capture during playback. Interrupt with a replacement instruction. Check that playback stops, the new command is recognized and the obsolete action never resumes. |
| Windows | Try two similarly named documents. An ambiguous choice must leave both windows untouched, give status and avoid operational questions. Verify a volunteered ordinal can resolve an earlier read. A foreground change must cancel stale input and clear window-specific guidance. |
| Desktop input | Validate the visible result in the target app after every step. A routine action may proceed silently. An uncertain outcome must never cause automatic repetition. |
| Confirmations | Use simulated purchase and admin controls. Verify cancellation, focus, stale answers, changed targets and expiry. A generic acknowledgement cannot authorize either action. Verify an explicitly requested replacement, draft edit and reset without a second question. |
| Editors | Verify the actual document, selection and panel. Keep a second document open and change focus before dispatch. Check that it remains untouched. |
| Session end | Verify pause, sleep, permission loss and double Escape revoke input, silence queued audio and release the corresponding sensors. |

## Reporting

Record successful, failed, skipped and unverified checks separately. Preserve denominators and the timing definitions in [performance](performance.md). A provider response, synthetic frame or key receipt does not prove the requested effect. Verify edits with the application’s own readback or saved state. Run [OSWorld](osworld.md) only against the prepared guest. Never combine its scores with desktop diagnostics.
