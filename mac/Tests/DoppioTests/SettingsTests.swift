import AppKit
import SwiftUI
import XCTest

@testable import Doppio

/// Offscreen views and local state only. No prompts, capture, System Settings or live services.
final class SettingsTests: XCTestCase {
  private func preferences() throws -> UserDefaults {
    let suite = UUID().uuidString
    let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
    addTeardownBlock { defaults.removePersistentDomain(forName: suite) }
    return defaults
  }

  @MainActor func testLaunchChecksBothPermissionsWithoutStarting() throws {
    for ax in [false, true] {
      for screen in [false, true] {
        let access = DesktopAccess(accessibility: ax, screenRecording: screen)
        let model = Companion(defaults: try preferences(), readDesktopAccess: { access })
        var presented = false
        model.openPermissions = { presented = true }
        XCTAssertEqual(model.checkDesktopAccess(), ax && screen)
        XCTAssertEqual(model.desktopAccess, access)
        XCTAssertEqual(presented, !ax || !screen)
        XCTAssertFalse(model.mic || model.active || model.share || model.control)
      }
    }
  }

  @MainActor func testNoSessionOrSubmissionWithEitherPermissionMissing() throws {
    for access in [
      DesktopAccess(accessibility: false, screenRecording: false),
      DesktopAccess(accessibility: false, screenRecording: true),
      DesktopAccess(accessibility: true, screenRecording: false),
    ] {
      let model = Companion(defaults: try preferences(), readDesktopAccess: { access })
      var presented = false
      model.openPermissions = { presented = true }
      model.ready = true
      model.voice = false
      model.draft = "pending"
      model.submit()
      XCTAssertTrue(presented)
      XCTAssertEqual(model.draft, "pending")
      XCTAssertFalse(model.active)
      presented = false
      model.toggleMic()
      XCTAssertFalse(presented)
      model.prepareDesktopLaunch()
      model.startIfReady()
      model.start()
      XCTAssertFalse(model.active || model.mic || model.share || model.control)
    }
  }

  @MainActor func testRevocationPausesLocallyAndRestoringAccessDoesNotResume() throws {
    var access = DesktopAccess(accessibility: true, screenRecording: true)
    let model = Companion(defaults: try preferences(), readDesktopAccess: { access })
    XCTAssertTrue(model.checkDesktopAccess())
    model.active = true
    model.listening = true
    model.draft = "pending"
    var presented = false
    model.openPermissions = { presented = true }
    access = DesktopAccess(accessibility: false, screenRecording: true)
    model.submit()
    XCTAssertTrue(presented && model.paused)
    XCTAssertFalse(model.active || model.listening)
    XCTAssertEqual(model.draft, "pending")
    access = DesktopAccess(accessibility: true, screenRecording: true)
    XCTAssertTrue(model.checkDesktopAccess())
    XCTAssertFalse(model.active || model.listening)
  }

  @MainActor func testSpeakPersistsIndependentlyOfMicrophone() throws {
    let defaults = try preferences()
    let first = Companion(defaults: defaults)
    XCTAssertTrue(first.voice)
    XCTAssertFalse(first.mic)
    first.voice = false
    first.mic = true
    first.changeMode()
    XCTAssertFalse(first.voice)
    let audio = IsolatedAudio()
    let second = Companion(
      defaults: defaults,
      readDesktopAccess: {
        DesktopAccess(accessibility: true, screenRecording: true)
      }, capture: IsolatedCapture(), activity: IsolatedActivity(), audio: audio)
    defer { second.stop() }
    XCTAssertFalse(second.voice || second.mic)
    second.ready = true
    second.toggleMic()
    XCTAssertTrue(second.active && second.mic && audio.recording)
    XCTAssertFalse(second.voice || second.automaticStartPending)
    XCTAssertFalse(Companion(defaults: defaults).voice)
    second.voice = true
    XCTAssertTrue(Companion(defaults: defaults).voice)
  }

  @MainActor func testIdleTypingStartsWindowSharingWithoutReconnectingMic() throws {
    let model = Companion(
      defaults: try preferences(),
      readDesktopAccess: {
        DesktopAccess(accessibility: true, screenRecording: true)
      }, capture: IsolatedCapture(), activity: IsolatedActivity())
    model.ready = true
    model.voice = false
    model.draft = "  \n"
    model.submit()
    XCTAssertFalse(model.active || model.waitingForStart)
    model.mic = true
    model.draft = "pending"
    model.submit()
    defer { model.stop() }
    XCTAssertTrue(model.active)
    XCTAssertTrue(model.share)
    XCTAssertFalse(model.mic || model.listening)
    XCTAssertTrue(model.control)
    XCTAssertTrue(model.draft.isEmpty)
    model.pause()
    model.mic = true
    model.draft = "pending"
    model.submit()
    XCTAssertTrue(model.active && model.busy && model.draft.isEmpty)
    XCTAssertFalse(model.paused || model.mic || model.automaticStartPending)
  }

  @MainActor func testFirstInputDuringLaunchStartsOnceWhenServiceIsReady() throws {
    for microphone in [false, true] {
      let audio = IsolatedAudio()
      let model = Companion(
        defaults: try preferences(),
        readDesktopAccess: {
          DesktopAccess(accessibility: true, screenRecording: true)
        }, capture: IsolatedCapture(), activity: IsolatedActivity(), audio: audio)
      defer { model.stop() }
      model.voice = false
      var starts = 0
      model.closeSettings = { starts += 1 }
      if microphone {
        model.toggleMic()
      } else {
        model.draft = "pending"
        model.submit()
      }
      XCTAssertTrue(model.waitingForStart)
      XCTAssertFalse(model.mic || model.active || model.automaticStartPending)
      let ready: Message = ["event": "ready"]
      model.receive(ready)
      XCTAssertTrue(model.active && model.share && model.control)
      XCTAssertFalse(model.waitingForStart || model.automaticStartPending)
      XCTAssertEqual(model.mic, microphone)
      XCTAssertEqual(audio.recording, microphone)
      XCTAssertEqual(model.busy, !microphone)
      XCTAssertTrue(model.draft.isEmpty)
      model.receive(ready)
      XCTAssertEqual(starts, 1)
      XCTAssertEqual(audio.starts, microphone ? 1 : 0)
    }
  }

  @MainActor func testCancelledLaunchInputIsNeverReplayed() throws {
    for action in ["edit", "hide", "stop", "cancel", "settings", "revoke", "failed"] {
      var granted = true
      let model = Companion(
        defaults: try preferences(),
        readDesktopAccess: {
          DesktopAccess(accessibility: granted, screenRecording: true)
        })
      model.voice = false
      model.openSettings = { _ in XCTFail("Unexpected start after \(action)") }
      if action == "edit" {
        model.draft = "pending"
        model.submit()
      } else {
        model.toggleMic()
      }
      XCTAssertTrue(model.waitingForStart, action)
      switch action {
      case "edit": model.draft = "updated"
      case "hide": model.suspend()
      case "stop": model.stop()
      case "cancel": model.cancelTask()
      case "settings": model.changeMode()
      case "revoke":
        granted = false
        XCTAssertFalse(model.checkDesktopAccess())
        granted = true
      default:
        model.receive(["event": "fatal"])
        model.toggleMic()
      }
      XCTAssertFalse(model.waitingForStart, action)
      model.receive(["event": "ready", "missing": ["decision"]])
      XCTAssertFalse(model.active || model.mic || model.automaticStartPending, action)
      if action == "edit" { XCTAssertEqual(model.draft, "updated") }
    }
  }

  @MainActor func testMissingKeysOpenModelsAndKeepDraft() throws {
    let model = Companion(
      defaults: try preferences(),
      readDesktopAccess: {
        DesktopAccess(accessibility: true, screenRecording: true)
      }, capture: IsolatedCapture(), activity: IsolatedActivity())
    model.ready = true
    model.missing = ["reasoning"]
    var opened: SettingsTab?
    model.openSettings = { opened = $0 }
    model.draft = "pending"
    model.submit()
    XCTAssertFalse(model.mic || model.active)
    XCTAssertEqual(opened, .models)
    XCTAssertEqual(model.draft, "pending")
  }

  func testSystemSettingsLinks() {
    let settings = "x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?"
    XCTAssertEqual(PrivacyPane.accessibility.url.absoluteString, settings + "Privacy_Accessibility")
    XCTAssertEqual(
      PrivacyPane.screenRecording.url.absoluteString, settings + "Privacy_ScreenCapture")
    XCTAssertEqual(PrivacyPane.microphone.url.absoluteString, settings + "Privacy_Microphone")
  }

  @MainActor func testOpeningSettingsDoesNotStartAndStoppingPreservesPreferences() throws {
    let defaults = try preferences()
    let capture = IsolatedCapture()
    let model = Companion(
      defaults: defaults,
      readDesktopAccess: { DesktopAccess(accessibility: true, screenRecording: true) },
      capture: capture, activity: IsolatedActivity())
    model.ready = true
    model.voice = false
    model.instructions = "brief"
    model.keepFocus = true
    let dashboard = SettingsWindows.dashboard(model: model)
    dashboard.contentView?.layoutSubtreeIfNeeded()
    dashboard.close()
    XCTAssertFalse(model.active || capture.started || model.mic)
    model.draft = "pending"
    model.submit()
    XCTAssertTrue(model.active && capture.started)
    model.pause()
    model.startIfReady()
    XCTAssertTrue(model.paused)
    XCTAssertFalse(capture.started || model.active || model.listening)
    model.draft = "follow-up"
    model.submit()
    XCTAssertTrue(model.active && capture.started)
    model.stop()
    let next = Companion(defaults: defaults)
    XCTAssertEqual(next.instructions, "brief")
    XCTAssertTrue(next.keepFocus)
    XCTAssertFalse(next.voice || next.active || capture.started)
  }

  @MainActor func testSettingsWindowsInBothAppearances() throws {
    var access = DesktopAccess(accessibility: true, screenRecording: false)
    let model = Companion(defaults: try preferences(), readDesktopAccess: { access })
    model.receive([
      "event": "ready", "missing": ["tts"],
      "endpoints": [
        "reasoning": "gpt-6.1-terra · https://api.openai.com/v1",
        "decision": "jev-1.14.0 · https://api.typesafe.ai/v1",
        "asr": "Qwen/Qwen3-ASR-1.7B · ws://127.0.0.1:8001/v1",
        "tts": "eleven_multilingual_v2 · https://api.elevenlabs.io/v1",
      ],
    ])
    XCTAssertEqual(SettingsDashboard(model: model).selected, .general)
    for appearance in [NSAppearance.Name.aqua, .darkAqua] {
      let style = try XCTUnwrap(NSAppearance(named: appearance))
      let theme = appearance == .aqua ? "light" : "dark"
      func inspect(_ window: NSWindow, _ name: String) throws {
        window.appearance = style
        let host = try XCTUnwrap(window.contentView)
        host.layoutSubtreeIfNeeded()
        XCTAssertGreaterThan(host.bounds.height, 320)
        XCTAssertLessThan(host.bounds.height, 720)
        XCTAssertLessThanOrEqual(host.fittingSize.width, host.bounds.width)
        if let path = ProcessInfo.processInfo.environment["DOPPIO_SETTINGS_PREVIEW"] {
          let bitmap = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
          host.cacheDisplay(in: host.bounds, to: bitmap)
          let data = try XCTUnwrap(bitmap.representation(using: .png, properties: [:]))
          try data.write(to: URL(fileURLWithPath: "\(path)-\(name)-\(theme).png"))
        }
        window.close()
      }
      access = DesktopAccess(accessibility: true, screenRecording: false)
      XCTAssertFalse(model.checkDesktopAccess())
      let setup = SettingsWindows.permissions(model: model)
      XCTAssertFalse(setup.styleMask.contains(.closable))
      try inspect(setup, "Setup")
      access = DesktopAccess(accessibility: true, screenRecording: true)
      XCTAssertTrue(model.checkDesktopAccess())
      for tab in SettingsTab.allCases {
        let dashboard = SettingsWindows.dashboard(model: model, tab: tab)
        XCTAssertTrue(dashboard.styleMask.contains(.nonactivatingPanel))
        XCTAssertTrue(dashboard.canBecomeKey)
        try inspect(dashboard, tab.rawValue)
      }
    }
  }
}
