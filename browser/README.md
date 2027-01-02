# Chrome input for Doppio Live

The unpacked Manifest V3 extension uses Chrome's debugger input domain to operate a visible web page in the user's running Chrome. It has all-site access, tab and navigation events, script injection and Native Messaging. It needs no network listener, browser debugging port, provider credentials or page-level authorization list. A tab change retires a prepared input. An idle debugger detaches after 12 seconds.

## Install on the Mac that runs Live

Build the signed Live program with the existing development identity. Run `.venv/bin/python browser/install.py` once for the current macOS account. Open `chrome://extensions` in Chrome, enable developer mode and load the [extension](extension) directory. Check that Doppio Browser is enabled and has site access on all sites. The source directory must stay in place. Use Chrome's reload button for extension changes. Re-register if the Python installation, checkout or application path changes.

The registration accepts one extension origin derived from the manifest key. The helper uses a private Unix socket at `~/Library/Application Support/Doppio/browser/commands.sock`. It checks the connecting process's executable path. This assumes a trusted local account and checkout. It is not a code-signature verification service. Do not expose the socket over TCP. The Chrome extension must be running in the profile used for a test. One local relay owns this socket at a time.

Chrome controls access to internal pages and other protected contexts. This implementation handles top-level HTTP(S) documents. File URLs, cross-origin frame input and private browsing have no dedicated support. Keep protected inputs and operations that need consent on the existing Mac authorization path.

## Dispatch

1. The Mac reviews the proposed operation. It resolves the foreground window, current AX document and relevant controls. The client maps the point from the web area into normalized viewport coordinates.
2. The extension checks the active tab and window, exact URL, frame, visible target and current state in an isolated world. For an identified link the Mac also provides its destination and bounds. A prepared ticket expires in 1.5 seconds.
3. The Mac rechecks generation, ownership, permissions, evidence and the current lease immediately before commit. Chrome repeats hit testing and document validation. The worker uses fixed input operations. Model output cannot provide debugger commands, JavaScript or CSS selectors.
4. Typed receipts describe observed navigation, focus, selection, expansion, checked state, scroll or value. A key can be posted without proving a state change. An accepted operation can still fail the task. An interrupted commit is never repeated with another writer.

The bridge covers identified links, reviewed choices, field focus, scrolling, eligible arrow and Tab input, including delegated moves. Native window and tab operations, the general field writer, review-sensitive edits and drag gestures retain their existing paths. When the extension is absent, the native path retains its own hit and authority checks.

## Removal

Remove Doppio Browser in `chrome://extensions`. The registration is `~/Library/Application Support/Google/Chrome/NativeMessagingHosts/dev.doppio.browser.json`. The launcher and socket are under `~/Library/Application Support/Doppio/browser`. Remove only this host's files when retiring the integration. No shared Chrome preferences are edited by the installer.

See [acceptance tests](../benchmark/browser_use/README.md).
