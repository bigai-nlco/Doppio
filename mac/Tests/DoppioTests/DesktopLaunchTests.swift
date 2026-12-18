import XCTest

@testable import Doppio

/// The launch path must never open a real window, input monitor or microphone here.
@MainActor final class DesktopLaunchTests: XCTestCase {
  private func companion(
    _ capture: IsolatedCapture, activity: IsolatedActivity? = nil,
    access: @escaping () -> Bool = { true }, defaults: UserDefaults? = nil
  ) -> Companion {
    let model = Companion(
      defaults: defaults ?? UserDefaults(suiteName: UUID().uuidString)!,
      readDesktopAccess: { DesktopAccess(accessibility: access(), screenRecording: true) },
      capture: capture, activity: activity ?? IsolatedActivity())
    if model.checkDesktopAccess() { model.prepareDesktopLaunch() }
    return model
  }

  func testServiceReadinessStartsOneDesktopSessionWithoutAudioOrInstruction() async {
    let capture = IsolatedCapture()
    let model = companion(capture)
    defer { model.quit() }
    XCTAssertTrue(model.automaticStartPending)
    XCTAssertFalse(model.active || model.mic || model.control)
    model.receive(["event": "ready"])
    XCTAssertTrue(model.active && model.share && model.control && capture.started)
    XCTAssertFalse(model.mic || model.busy || model.listening || model.automaticStartPending)
    XCTAssertTrue(model.draft.isEmpty && model.voice)
    model.receive(["event": "ready"])
    model.startIfReady()
    XCTAssertEqual(capture.starts, 1)
    model.pause()
    model.startIfReady()
    model.receive(["event": "ready"])
    XCTAssertTrue(model.paused)
    XCTAssertFalse(model.active || model.control || capture.started)
  }

  func testFirstFrameTimeoutPausesAndNeverReleasesQueuedInput() async throws {
    let capture = IsolatedCapture()
    capture.hasFrame = false
    let model = companion(capture)
    defer { model.quit() }
    model.bindSession()
    model.receive(["event": "ready"])
    let surface = try XCTUnwrap(capture.initialSurface())
    capture.armFirstFrameTimeout(now: 20)
    model.draft = "pending"
    model.submit()
    XCTAssertTrue(model.status.contains("first frame"))
    XCTAssertFalse(capture.expireWindowIfNeeded(now: 23.99))
    XCTAssertTrue(capture.expireWindowIfNeeded(now: 24))
    XCTAssertFalse(capture.expireWindowIfNeeded(now: 25))
    XCTAssertTrue(model.status.contains("timed out"))
    XCTAssertTrue(model.paused)
    XCTAssertFalse(model.active || model.busy || model.mic || capture.started)
    capture.hasFrame = true
    capture.publish(Snapshot(surface: surface, digest: Data(), time: 25, seq: 1), Data())
    model.startIfReady()
    await Task.yield()
    XCTAssertEqual(model.draft, "pending")
    XCTAssertFalse(model.active || model.busy)
    XCTAssertEqual(capture.starts, 1)
  }

  func testFirstFrameWaitCannotOutliveItsStream() {
    let capture = Capture()
    var failures = 0
    capture.lost = { _ in failures += 1 }
    capture.armFirstFrameTimeout(now: 10)
    capture.stop()
    XCTAssertFalse(capture.expireWindowIfNeeded(now: 20))
    capture.armFirstFrameTimeout(now: 21)
    XCTAssertFalse(capture.expireWindowIfNeeded(now: 24))
    XCTAssertTrue(capture.expireWindowIfNeeded(now: 25))
    XCTAssertEqual(failures, 1)
  }

  func testBeforeReadyAnExplicitDraftSupersedesAutomaticStart() async {
    let capture = IsolatedCapture()
    let model = companion(capture)
    defer { model.quit() }
    model.draft = "pending"
    model.submit()
    XCTAssertTrue(model.waitingForStart)
    XCTAssertFalse(model.automaticStartPending)
    model.receive(["event": "ready"])
    XCTAssertTrue(model.control && model.busy && model.draft.isEmpty)
    XCTAssertEqual(capture.starts, 1)
    XCTAssertFalse(model.mic)
  }

  func testInitialSetupCanWaitForAnEligibleWindowWithoutReplayingWork() async {
    let capture = IsolatedCapture()
    capture.hasWindow = false
    let model = companion(capture)
    defer { model.quit() }
    model.receive(["event": "ready"])
    XCTAssertFalse(model.active || model.mic || capture.started)
    XCTAssertTrue(model.automaticStartPending)
    capture.hasWindow = true
    model.startIfReady()
    XCTAssertTrue(model.control && model.share && capture.started)
    XCTAssertFalse(model.busy || model.mic)
  }

  func testSuspensionPermissionLossAndMissingProvidersCancelLaunch() async {
    for event in ["hide", "stop", "cancel", "revoke", "missing", "fatal", "monitor"] {
      var granted = true
      let capture = IsolatedCapture()
      let activity = IsolatedActivity()
      let model = companion(capture, activity: activity, access: { granted })
      defer { model.quit() }
      switch event {
      case "hide": model.suspend()
      case "stop": model.stop()
      case "cancel": model.cancelTask()
      case "revoke":
        granted = false
        XCTAssertFalse(model.checkDesktopAccess())
        granted = true
      case "fatal": model.receive(["event": "fatal"])
      case "monitor": activity.allow = false
      default: break
      }
      model.receive(["event": "ready", "missing": event == "missing" ? ["reasoning"] : []])
      XCTAssertTrue(model.checkDesktopAccess())
      model.startIfReady()
      XCTAssertFalse(
        model.active || model.automaticStartPending || model.control || model.mic, event)
      XCTAssertEqual(capture.starts, 0, event)
    }
  }

  func testKeyboardAudioLossPreservesSessionAndViewOnlyPreferenceSurvivesRelaunch() async {
    let capture = IsolatedCapture()
    let suite = UUID().uuidString
    let defaults = UserDefaults(suiteName: suite)!
    defer { defaults.removePersistentDomain(forName: suite) }
    let model = companion(capture, defaults: defaults)
    model.receive(["event": "ready"])
    model.audioInterrupted()
    XCTAssertTrue(model.active && model.share && model.control)
    model.routineActions = false
    model.changeMode()
    XCTAssertTrue(model.active && model.share)
    XCTAssertFalse(model.control || model.mic)
    model.quit()
    let next = companion(capture, defaults: defaults)
    defer { next.quit() }
    next.receive(["event": "ready"])
    XCTAssertTrue(next.active && next.share)
    XCTAssertFalse(next.mic || next.control)
  }
}
