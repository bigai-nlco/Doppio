.PHONY: setup mac run test test-core test-mac live live-mac doctor probe speech osworld-check

PY = .venv/bin/python
setup:
	uv sync --frozen --python 3.13
	@test -e config/credentials.yaml || (umask 077 && cp -n config/credentials.example.yaml config/credentials.yaml)
	@test -e .env || (umask 077 && cp -n .env.example .env)

mac: setup
	./scripts/build-mac.sh

run:
	@test -x .build/Doppio.app/Contents/MacOS/Doppio || $(MAKE) mac
	open .build/Doppio.app

.PHONY: protocol-schema test-protocol

protocol-schema:
	$(PY) -m protocol.contract --write

test-protocol:
	$(PY) -m protocol.contract
	$(PY) -m unittest tests.test_protocol -v
	swift test --package-path mac --filter ProtocolFixtureTests

test-core:
	.venv/bin/ruff check browser doppio benchmark tests turn/*.py scripts protocol
	.venv/bin/ruff format --check browser doppio benchmark tests turn/*.py scripts protocol
	$(PY) -m unittest discover -s tests -v
	node --test tests/*.test.mjs
	node --check browser/extension/worker.js
	node --check browser/extension/page.js
	node --check benchmark/browser_use/check.cjs
	node --check benchmark/browser_use/chrome.cjs
	node --check benchmark/browser_use/native.cjs
	node --check mac/Resources/editor.js
	node --check < mac/Resources/clock.jsx

test-mac:
	swift test --package-path mac

test: test-core test-mac

.PHONY: test-local
test-local:
	node --check benchmark/replay_host.cjs
	@if [ "$$(uname -s)" = Darwin ]; then swift test --package-path mac --filter 'DesktopFolderTests|FinderDesktopTests|WindowSearchTests'; fi
	$(PY) -m benchmark.local_replay --selfcheck --runs 2

# Opt-in only. The test browser owns a disposable Native Messaging registration.
.PHONY: test-browser-extension test-browser-controller
test-browser-extension:
	node benchmark/browser_use/check.cjs "$$(command -v playwright)" 1
	$(PY) -m benchmark.browser_use --selfcheck

test-browser-controller:
	$(PY) -m benchmark.browser_use --live

# Keep the reference score separate from the controller's pass rate.
.PHONY: test-common test-common-controller
test-common:
	node --check benchmark/replay_host.cjs
	node --check benchmark/common_tasks/host.cjs
	node --check benchmark/common_tasks/board.cjs
	node --check benchmark/common_tasks/travel.cjs
	$(PY) -m unittest tests.test_common_tasks -v
	$(PY) -m benchmark.common_tasks --selfcheck --runs 2

test-common-controller:
	$(PY) -m unittest tests.common_tasks_browser -v

# Opt-in acceptance. Report both the controller and the real Mac admission filter.
.PHONY: test-common-session test-common-session-controller test-common-session-mac
test-common-session:
	$(MAKE) -k test-common-session-controller test-common-session-mac

test-common-session-controller:
	$(PY) -m unittest tests.common_tasks_session -v

test-common-session-mac:
	@if [ "$$(uname -s)" = Darwin ]; then swift test --package-path mac --filter DesktopAdmissionTests; else echo "Skipping Mac desktop admission (requires macOS)"; fi

# Source-only regressions. SwiftPM compiles a test binary under mac/.build.
# A pin is optional on a clean checkout, and verified on both sides when present.
.PHONY: test-interaction
test-interaction:
	@if test -f .build/mac-session.json; then $(MAKE) check-pin; fi
	$(PY) -m unittest tests.test_input_recovery
	swift test --package-path mac --filter InputRecoveryTests
	$(PY) -m protocol.contract
	$(PY) -m unittest tests.test_verified_actions tests.test_direct_edits tests.test_continuous tests.test_action_table tests.test_settling tests.test_confirmation tests.test_navigation_steps tests.test_parallel_intent tests.test_window_routing tests.test_reasoning_escalation tests.test_speech_quality tests.test_protocol
	swift test --package-path mac --filter 'SettingsTests|StatusMenuTests|FieldRevisionTests|ExactTextTests|ConfirmationTests|CommandFieldTests|BrowserFieldsTests|BrowserButtonTests|AXScanTests|BackgroundControlsTests|ControlScanTests|EditorShortcutTests|ProtocolFixtureTests'
	@if test -f .build/mac-session.json; then $(MAKE) check-pin; fi

doctor:
	$(PY) -m doppio doctor

probe:
	$(PY) -m doppio doctor --live

live:
	$(PY) -m benchmark.live

speech:
	$(PY) -m benchmark.speech

live-mac:
	DOPPIO_ROOT="$(CURDIR)" DOPPIO_LIVE_TEST=1 swift test --package-path mac --filter LiveTests

.PHONY: app-interaction live-app-interaction
app-interaction:
	node --check benchmark/app_interaction/reference.cjs
	$(PY) -m benchmark.app_interaction --selfcheck

live-app-interaction:
	$(PY) -m benchmark.app_interaction --live

.PHONY: test-voice live-voice-tasks
.build/voice-files: mac/Sources/Doppio/FileWorkspace.swift benchmark/voice_tasks/main.swift
	mkdir -p .build
	xcrun swiftc -swift-version 5 $^ -o "$@"

test-voice: .build/voice-files
	node --check benchmark/voice_tasks/pages.cjs
	$(PY) -m unittest tests.test_voice_tasks -v

live-voice-tasks: .build/voice-files
	$(PY) -m benchmark.voice_tasks --live

.PHONY: live-edit
live-edit:
	DOPPIO_ROOT="$(CURDIR)" DOPPIO_EDIT_TEST=1 swift test --package-path mac --filter EditingLiveTests

.PHONY: live-ax live-ax-host ax-fixture
AX_FIXTURE = $(CURDIR)/var/ax-test/Doppio AX Fixture.app
ax-fixture:
	@mkdir -p "$(AX_FIXTURE)/Contents/MacOS"
	@if [ ! -x "$(AX_FIXTURE)/Contents/MacOS/AXFixture" ] || \
	    [ mac/Fixtures/AX/main.swift -nt "$(AX_FIXTURE)/Contents/MacOS/AXFixture" ] || \
	    [ mac/Fixtures/AX/Info.plist -nt "$(AX_FIXTURE)/Contents/Info.plist" ]; then \
		cp mac/Fixtures/AX/Info.plist "$(AX_FIXTURE)/Contents/Info.plist" && \
		xcrun swiftc mac/Fixtures/AX/main.swift -o "$(AX_FIXTURE)/Contents/MacOS/AXFixture" && \
		codesign --force --sign - "$(AX_FIXTURE)"; \
	fi

live-ax-host: ax-fixture
	bash scripts/live-ax-host.sh

live-ax: ax-fixture
	DOPPIO_AX_FIXTURE="$(AX_FIXTURE)" DOPPIO_AX_PROMPT="$${DOPPIO_AX_PROMPT:-0}" swift test --package-path mac --filter 'AXScanLiveTests.test(AppKit|Disposable)'

osworld-check:
	$(PY) benchmark/run.py --check

.PHONY: package candidate pin-mac check-pin unpin-mac
package:
	./scripts/build-mac.sh --standalone

candidate:
	./scripts/build-mac.sh --candidate

pin-mac:
	python3 scripts/mac_session.py pin

check-pin:
	python3 scripts/mac_session.py check

unpin-mac:
	python3 scripts/mac_session.py unpin

.PHONY: measure-next-start
measure-next-start:
	@mkdir -p .build
	@touch .build/measure-next-start
	@echo "The next checkout app launch within 15 minutes will write numeric timings to var/metrics/desktop.jsonl."

.PHONY: turns check-turns listen speech-fixture
turns:
	uv sync --frozen --project turn --python 3.13
	turn/.venv/bin/python -I -B turn/install.py

speech-fixture:
	$(PY) -m benchmark.prepare_voice

check-turns:
	turn/.venv/bin/python -I -B turn/worker.py check

listen:
	$(PY) -m benchmark.speech --asr-only

.PHONY: hardware mic-meter osworld-setup osworld-visual osworld-run reaction
TASK ?= 054
RUNS ?= 5
STAMP := $(shell date +%Y%m%d-%H%M%S)

hardware:
	$(PY) -m benchmark.hardware

mic-meter:
	$(PY) -m benchmark.hardware --meter

reaction:
	$(PY) -m benchmark.reaction --runs "$(RUNS)" --out results/reaction-$(STAMP).jsonl
	$(PY) -m benchmark.latency results/reaction-$(STAMP).jsonl

osworld-setup:
	./scripts/osworld-setup.sh

osworld-visual:
	$(PY) -m benchmark.osworld_visual --profile balanced --out results/vision-$(STAMP).json

osworld-run:
	var/osworld/OSWorld-V2/.venv/bin/python benchmark/run.py --task "$(TASK)" --out results/osworld-$(STAMP)
