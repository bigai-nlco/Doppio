import AppKit
import XCTest

@testable import Doppio

/// Exercise the AppKit commands without installing a status item or starting the service.
final class StatusMenuTests: XCTestCase {
  @MainActor private func makeApp(
    capture: IsolatedCapture = IsolatedCapture(), audio: IsolatedAudio = IsolatedAudio(),
    access: @escaping () -> DesktopAccess = {
      DesktopAccess(accessibility: true, screenRecording: true)
    }
  ) throws -> App {
    _ = NSApplication.shared
    let suite = UUID().uuidString
    let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
    addTeardownBlock { defaults.removePersistentDomain(forName: suite) }
    let model = Companion(
      defaults: defaults, readDesktopAccess: access, capture: capture,
      activity: IsolatedActivity(), audio: audio)
    model.voice = false
    model.checkDesktopAccess()
    let app = App(model: model)
    // Exercise real window ordering with a transparent, nonactivating panel.
    app.panel.alphaValue = 0
    app.panel.ignoresMouseEvents = true
    return app
  }

  @MainActor private func select(_ title: String, in menu: NSMenu) throws {
    let item = try XCTUnwrap(menu.item(withTitle: title))
    XCTAssertTrue(item.isEnabled)
    menu.performActionForItem(at: menu.index(of: item))
  }

  @MainActor func testSetupKeepsSettingsDisabledAndShowReturnsToPermissions() throws {
    var access = DesktopAccess(accessibility: true, screenRecording: false)
    let app = try makeApp { access }
    let menu = app.makeStatusMenu()
    XCTAssertTrue(menu.delegate === app)
    XCTAssertEqual(menu.items.map(\.title), ["Settings…", "Show Doppio", "", "Quit Doppio"])
    XCTAssertEqual(menu.item(withTitle: "Settings…")?.isEnabled, false)
    var requestedSetup = false
    app.model.openPermissions = { requestedSetup = true }
    try select("Show Doppio", in: menu)
    XCTAssertTrue(requestedSetup)
    XCTAssertFalse(app.panel.isVisible)
    let quit = try XCTUnwrap(menu.item(withTitle: "Quit Doppio"))
    XCTAssertEqual(quit.keyEquivalent, "q")
    XCTAssertEqual(quit.action, #selector(NSApplication.terminate(_:)))
    XCTAssertTrue(quit.target === NSApp)

    access = DesktopAccess(accessibility: true, screenRecording: true)
    XCTAssertTrue(app.model.checkDesktopAccess())
    menu.delegate?.menuNeedsUpdate?(menu)
    XCTAssertEqual(menu.items.map(\.title), ["Settings…", "Show Doppio", "", "Quit Doppio"])
    let settings = try XCTUnwrap(menu.item(withTitle: "Settings…"))
    XCTAssertTrue(settings.isEnabled)
    XCTAssertEqual(settings.keyEquivalent, ",")
    XCTAssertTrue(settings.target === app)
    XCTAssertEqual(settings.action, #selector(App.showSettings))
    XCTAssertFalse(
      app.model.active || app.model.automaticStartPending || app.model.mic || app.model.share)
  }

  @MainActor func testHidePausesAndShowDoesNotImplicitlyResume() throws {
    let app = try makeApp()
    let model = app.model
    defer {
      model.stop()
      app.panel.orderOut(nil)
    }
    model.ready = true
    model.draft = "pending"
    let menu = app.makeStatusMenu()
    try select("Show Doppio", in: menu)
    XCTAssertTrue(app.panel.isVisible)
    model.start()
    XCTAssertTrue(model.active)
    app.menuNeedsUpdate(menu)
    XCTAssertEqual(
      menu.items.map(\.title), ["Settings…", "Pause Doppio", "Hide Doppio", "", "Quit Doppio"])
    try select("Hide Doppio", in: menu)
    XCTAssertFalse(app.panel.isVisible)
    XCTAssertTrue(model.paused)
    XCTAssertFalse(model.active)
    XCTAssertEqual(model.draft, "pending")
    app.menuNeedsUpdate(menu)
    XCTAssertEqual(
      menu.items.map(\.title), ["Settings…", "Resume Doppio", "Show Doppio", "", "Quit Doppio"])
    try select("Show Doppio", in: menu)
    XCTAssertTrue(app.panel.isVisible && model.paused)
    XCTAssertFalse(model.active)
    model.submit()
    XCTAssertTrue(model.active)
    XCTAssertTrue(model.share)
    XCTAssertFalse(model.mic)
    model.stop()
    XCTAssertFalse(model.active || model.paused)
    model.mic = true
    app.menuNeedsUpdate(menu)
    try select("Hide Doppio", in: menu)
    XCTAssertFalse(model.active || model.paused)
  }

  @MainActor func testMenuPauseStopsBothDevicesAndResumeOnlyShares() throws {
    let capture = IsolatedCapture()
    let audio = IsolatedAudio()
    let app = try makeApp(capture: capture, audio: audio)
    let model = app.model
    model.ready = true
    defer {
      model.stop()
      app.panel.orderOut(nil)
    }
    let menu = app.makeStatusMenu()
    let commands = ["Settings…", "Show Doppio", "", "Quit Doppio"]
    XCTAssertEqual(menu.items.map(\.title), commands)
    try select("Show Doppio", in: menu)
    model.toggleMic()
    model.receive(["event": "listening", "epoch": 1, "turn": 0])
    XCTAssertTrue(capture.started && audio.recording && model.listening && model.compact)
    model.draft = "unsent"
    app.menuNeedsUpdate(menu)
    try select("Pause Doppio", in: menu)
    XCTAssertTrue(model.paused && app.panel.isVisible)
    XCTAssertFalse(model.active || model.mic || model.listening || model.compact)
    XCTAssertFalse(capture.started || audio.recording)
    model.startIfReady()
    XCTAssertFalse(model.active)
    app.menuNeedsUpdate(menu)
    XCTAssertEqual(
      menu.items.map(\.title), ["Settings…", "Resume Doppio", "Hide Doppio", "", "Quit Doppio"])
    try select("Resume Doppio", in: menu)
    XCTAssertTrue(capture.started && model.share)
    XCTAssertFalse(model.mic || audio.recording || model.paused || model.busy)
    XCTAssertEqual(model.draft, "unsent")
    XCTAssertEqual(audio.starts, 1)
    XCTAssertEqual(capture.starts, 2)
    app.menuNeedsUpdate(menu)
    XCTAssertNotNil(menu.item(withTitle: "Pause Doppio"))
    XCTAssertNil(menu.item(withTitle: "Resume Doppio"))
    model.stop()
    app.menuNeedsUpdate(menu)
    XCTAssertNil(menu.item(withTitle: "Resume Doppio"))
    XCTAssertNil(menu.item(withTitle: "Pause Doppio"))
  }

  @MainActor func testTaskBarResumesSharingAndOnlyMicClickReopensMicrophone() throws {
    let capture = IsolatedCapture()
    let audio = IsolatedAudio()
    let app = try makeApp(capture: capture, audio: audio)
    let model = app.model
    defer { model.stop() }
    model.ready = true
    model.toggleMic()
    let menu = app.makeStatusMenu()
    try select("Pause Doppio", in: menu)
    model.draft = "  "
    model.submit()
    XCTAssertTrue(model.paused)
    model.draft = "new task"
    XCTAssertFalse(capture.started || audio.recording)
    model.submit()
    XCTAssertTrue(model.busy && model.active && capture.started)
    XCTAssertFalse(model.paused || model.mic || audio.recording)
    XCTAssertEqual(audio.starts, 1)
    app.menuNeedsUpdate(menu)
    try select("Pause Doppio", in: menu)
    XCTAssertFalse(model.busy || capture.started || audio.recording)
    model.toggleMic()
    XCTAssertTrue(capture.started && model.mic && audio.recording)
    XCTAssertFalse(model.paused || model.busy)
    XCTAssertEqual(audio.starts, 2)
    app.menuNeedsUpdate(menu)
    XCTAssertNotNil(menu.item(withTitle: "Pause Doppio"))
    model.cancelTask()
    XCTAssertTrue(capture.started && audio.recording)
  }

  @MainActor func testResumeRevealsHiddenBarAndRequiresAnEligibleWindow() throws {
    let capture = IsolatedCapture()
    let app = try makeApp(capture: capture)
    defer {
      app.model.stop()
      app.panel.orderOut(nil)
    }
    app.model.ready = true
    let menu = app.makeStatusMenu()
    try select("Show Doppio", in: menu)
    app.model.start()
    app.menuNeedsUpdate(menu)
    try select("Hide Doppio", in: menu)
    XCTAssertFalse(app.panel.isVisible || capture.started)
    capture.hasWindow = false
    app.menuNeedsUpdate(menu)
    try select("Resume Doppio", in: menu)
    XCTAssertTrue(app.panel.isVisible && app.model.paused)
    XCTAssertFalse(capture.started || app.model.mic)
    capture.hasWindow = true
    app.model.startIfReady()
    XCTAssertFalse(capture.started)
    app.menuNeedsUpdate(menu)
    try select("Resume Doppio", in: menu)
    XCTAssertTrue(capture.started && app.panel.isVisible)
    XCTAssertFalse(app.model.mic || app.model.paused)
  }

  @MainActor func testLateMenuActionsCannotRestartAStoppedOrSuspendedSession() throws {
    let capture = IsolatedCapture()
    let app = try makeApp(capture: capture)
    defer {
      app.model.stop()
      app.panel.orderOut(nil)
    }
    app.model.ready = true
    app.model.start()
    let menu = app.makeStatusMenu()
    app.model.suspend()
    try select("Pause Doppio", in: menu)
    XCTAssertFalse(capture.started)
    app.menuNeedsUpdate(menu)
    app.model.stop()
    try select("Resume Doppio", in: menu)
    XCTAssertFalse(capture.started || app.panel.isVisible)
    XCTAssertEqual(capture.starts, 1)
  }

  @MainActor func testPauseCancelsPendingLaunchAndMicrophonePermission() async throws {
    let capture = IsolatedCapture()
    let audio = IsolatedAudio()
    audio.authorized = false
    let app = try makeApp(capture: capture, audio: audio)
    let model = app.model
    defer { model.stop() }
    model.prepareDesktopLaunch()
    let menu = app.makeStatusMenu()
    try select("Pause Doppio", in: menu)
    model.receive(["event": "ready"])
    model.startIfReady()
    XCTAssertTrue(model.paused)
    XCTAssertFalse(model.automaticStartPending || capture.started)
    model.toggleMic()
    let authorize = try XCTUnwrap(audio.permissionReply)
    app.menuNeedsUpdate(menu)
    try select("Pause Doppio", in: menu)
    audio.authorized = true
    authorize(true)
    // Drain the main queue after the authorization reply.
    await withCheckedContinuation { done in DispatchQueue.main.async { done.resume() } }
    XCTAssertTrue(model.paused)
    XCTAssertFalse(model.mic || model.active || audio.recording)
    XCTAssertEqual(capture.starts, 0)
    XCTAssertEqual(audio.starts, 0)
  }

  @MainActor func testCommandsRecheckPermissionsAfterMenuOpens() throws {
    var access = DesktopAccess(accessibility: true, screenRecording: true)
    let app = try makeApp { access }
    var requests = 0
    app.model.openPermissions = { requests += 1 }
    app.model.ready = true
    app.model.pause()
    let menu = app.makeStatusMenu()
    access = DesktopAccess(accessibility: false, screenRecording: true)
    for title in ["Resume Doppio", "Show Doppio", "Settings…"] {
      try select(title, in: menu)
    }
    XCTAssertEqual(requests, 1)
    XCTAssertFalse(app.panel.isVisible || app.model.active || app.model.automaticStartPending)
    app.menuNeedsUpdate(menu)
    XCTAssertEqual(menu.items.map(\.title), ["Settings…", "Show Doppio", "", "Quit Doppio"])
    XCTAssertEqual(menu.item(withTitle: "Settings…")?.isEnabled, false)
  }
}
