# Build, installation and operations

## Development and release

The Mac app targets macOS 14 or newer. Use Xcode 16 or newer with a macOS SDK, uv and Python 3.13. JavaScript tests need Node 22 or newer. The Python service supports Python 3.11 to 3.14. Builds target the host architecture. Test each architecture before advertising support.

```sh
make setup
make test
make package
make run
```

`make mac` creates a lightweight app that uses the local checkout. It replaces the app at the same output path. `make package` creates the self-contained version, renders an original ICNS, freezes the service, runs an offline startup check, signs locally, verifies nested code and produces three files.

- `.build/Doppio.app` can be opened directly from this checkout.
- `.build/Doppio-mac.zip` contains the standalone application. A moved copy creates private configuration under Application Support. Set all four roles in [Settings → Models](models.md#settings--models) and use **Config…** to reveal the file. The bundled helper includes streaming speech clients. [Self-hosted model servers](sglang.md) run separately. No secrets are shipped.
- `.build/Doppio-mac.zip.sha256` contains the archive digest. The audit checks every archive entry against the release inventory, including the app identity, version and the exact public configuration template. The build strips local object paths before signing and checks both executables for Mac user paths. From the archive directory, run `shasum -a 256 -c Doppio-mac.zip.sha256` before unpacking.

For a local installation, quit the running version, copy the app into the user's Applications directory and open it. Set up the installed YAML and keys privately. The bundled controller and realtime services need no system Python or npm. The [Excalidraw workflow](adapters/README.md#excalidraw-in-chrome) uses the installed Chrome browser and an internet connection. The batch speech profile requires a separately provisioned [turn detector](turns.md). It uses a second isolated Python runtime. Run `make turns` and `make check-turns` on the target host. Set `asr.detector_root` to the absolute path of that checkout’s `turn/` directory. The ZIP excludes the worker runtime and the Silero and DoppioTurn weights. The app must still reach the configured API services. For a separate OSWorld host install the source and the external benchmark dependencies there.

The packaged app includes the [MIT license](../LICENSE), the [Freefall notice](../mac/Resources/Freefall-LICENSE.txt), a Python dependency inventory and available third-party notices. The archive audit compares both project license files with their sources. Check the launcher, code signatures, third-party licenses and the target OS before distribution. The ad-hoc signature is for a local evaluation build. For external release set `DOPPIO_SIGN_IDENTITY` to the team's Developer ID Application identity, rebuild, verify the signed archive, submit through the team's notarization process, staple the accepted ticket to the app, re-archive and recompute the digest. No identity, notarization submission, update service or external distribution is provisioned here.

## Operations

| Signal | Operator response |
|---|---|
| Config error or missing key | Check the effective file, dotenv variable name and provider URL. Relaunch after edits. |
| HTTP 400 | Check the indicated role and request format. For Responses JSON mode, include the word JSON in the actual input. A 400 alone does not identify a budget issue. Doppio can recognize specific quota codes and the JSON input requirement without displaying the response body. |
| No audio | First use `make probe`, then `make speech`. For batch services use `make listen` to isolate recognition. Check Local Network permission, speaker presets or reference audio, and the server dependencies. Confirm 16 kHz input, 24 kHz PCM output, microphone permission and the actual audio device. |
| Stale target or lost scope | Pause. Restore a permitted, unobscured window. Start again with a fresh instruction. Changing tabs can invalidate earlier evidence. |
| Excalidraw unavailable | Check that Chrome is installed and can load the public site in a disposable profile. Resume only after verifying the active tab and document. |
| Suspected duplicate action | Stop the session, inspect the external effect and preserve unresolved markers. See [recovery](safety.md). |

Optional `runtime.metrics_path` writes numeric JSONL only. A launch-scoped `DOPPIO_METRICS_PATH` ending in `.jsonl` takes precedence. Inspect a file with `.venv/bin/python -m benchmark.voice_monitor var/metrics.jsonl`. Use a private path such as `var/metrics.jsonl`. Logs rotate at approximately 5 MB with one previous file. Each record carries Unix time, a metric name and a value. Reasoning, decision, speech onset, first output and dispatch have separate clocks. Dispatch includes local review. First output means the first reply, overlay or proposal emitted by the service. It cannot establish a visible completed action. Missing telemetry never grants permission.

## Rollback and uninstall

Keep a verified previous ZIP, checksum and configuration backup before an upgrade. Stop and quit, replace the app atomically through the operator's normal deployment tooling, restore the compatible configuration and run the preflight. Do not replay unfinished work. Recheck privacy permissions if the signing identity changed. Retain unresolved side-effect markers across rollback. To uninstall, quit, revoke permissions and remove the app. Review the Application Support directory, user defaults, test results and local model credentials separately before removing retained data.

## Permission identity during development

With a development app installed by `make mac`, quit and reopen the same bundle to load Python-only changes from the checkout. A standalone ZIP embeds a separate service. For a single measured development launch run `make measure-next-start` immediately before relaunching. The marker expires after 15 minutes. The service writes allowlisted numeric events to `var/metrics/desktop.jsonl`. The marker changes only numeric logging. After setup the app independently starts one keyboard session and shares an eligible window. Microphone input is opt-in. A launch-scoped metrics environment setting takes precedence.

For an interactive test with an already authorized build, run `make pin-mac` once and verify with `make check-pin`. This pins the current signed app, ZIP and checksum (if present) under the ignored `.build/` for the current macOS boot. While pinned, `make mac` and `make package` stage their outputs in a unique assembly directory and leave the active files alone. `make candidate` builds an audited standalone ZIP without replacing the app even if there is no pin. The output prints its path. The staged bundle has no `.app` suffix so it cannot be confused with the granted app. `make run` still starts the granted build. A standalone app continues running its original bundled service.

After `make setup`, use `make test-interaction` as the edit and test loop. It checks an existing pin before and after the suite, runs Python controller and wire tests from the checkout and uses a separate SwiftPM test executable under `mac/.build/`. No packaging, launch, re-signing of the granted app, permission prompts, provider calls or live input are needed. Run `make test` and `make test-protocol` for broader coverage.

A pinned standalone app cannot load Python or Swift changes from the checkout. Group changes into one candidate before testing real Accessibility support, confirmation audio and end-to-end timing on disposable targets. The candidate can require its own grants.

The publisher checks the signature and release hashes under a lock. If verification or boot identification fails, publication stops. A reboot releases this guard on the next build. `make unpin-mac` releases it earlier without installing anything. The pin only guards this checkout's build commands. It cannot protect against deleting `.build/`, copying over the app manually or changes to macOS permissions.

Doppio checks both required desktop permissions at startup. macOS recognizes upgrades using the app’s [designated code requirement](https://developer.apple.com/documentation/technotes/tn3127-inside-code-signing-requirements). By default the build verifies `.build/Doppio.app` and reuses its exact signing certificate. Keep the matching key available in Keychain. A missing certificate or signing failure stops the build. Fresh checkouts and existing ad-hoc apps use ad-hoc signing. Set `DOPPIO_SIGN_IDENTITY` explicitly to select a certificate on a fresh checkout or rotate an identity. The value `-` explicitly selects ad-hoc signing. Switching from ad hoc signing to a certificate may prompt again.

If System Settings shows an obsolete entry, check the current build with `.venv/bin/python -m benchmark.hardware --status`. Check Accessibility and screen recording separately from microphone access. Add only the verified `.build/Doppio.app` in **Privacy & Security** for a missing grant. Use **⌘⇧G** to enter its absolute path. Quit and reopen if macOS requests it. Never grant access to staging directories or rollback copies.
