import AppKit
import XCTest

@testable import Doppio

final class InputRecoveryTests: XCTestCase {
  private let task = Surface(
    app: "fixture", pid: 21, id: 8, bounds: CGRect(x: 0, y: 0, width: 500, height: 400))
  private let other = Surface(
    app: "second", pid: 22, id: 9, bounds: CGRect(x: 250, y: 0, width: 500, height: 400))

  func testSharingAlertIsNeverASelectableWindow() {
    XCTAssertFalse(Surface.permitsApplication("com.apple.UserNotificationCenter"))
    XCTAssertFalse(Surface.permitsApplication("com.apple.usernotificationcenter"))
    XCTAssertTrue(Surface.permitsApplication("example.UserNotificationCenter"))
  }

  func testFirstCaptureWaitsForSystemAlertAndResumesOnlyTheOriginalWindow() {
    var launch = InitialCapture(target: task)
    XCTAssertEqual(launch.route(front: nil, alert: true, protected: false, now: 0.1), .wait)
    XCTAssertEqual(launch.route(front: nil, alert: true, protected: false, now: 21), .wait)
    XCTAssertEqual(launch.route(front: task, alert: false, protected: false, now: 22), .resume)
    XCTAssertFalse(launch.waiting)
    XCTAssertEqual(launch.route(front: task, alert: false, protected: false, now: 23), .normal)
  }

  func testFirstCaptureAlertCannotRenewItsDeadlineOrTransferAQueuedDraft() {
    let otherDocument = Surface(app: task.app, pid: task.pid, id: 9, bounds: task.bounds)
    let normal = InitialCapture(target: task)
    var initial = normal
    XCTAssertEqual(initial.route(front: task, alert: false, protected: false, now: 0), .normal)
    XCTAssertEqual(initial.route(front: nil, alert: true, protected: false, now: 1), .wait)
    for front in [other, otherDocument] {
      var launch = initial
      XCTAssertEqual(launch.route(front: front, alert: false, protected: false, now: 2), .pause)
    }
    var revoked = initial
    XCTAssertEqual(revoked.route(front: nil, alert: true, protected: true, now: 2), .pause)
    XCTAssertEqual(initial.route(front: nil, alert: true, protected: false, now: 45), .wait)
    XCTAssertEqual(initial.route(front: nil, alert: true, protected: false, now: 46), .pause)
    XCTAssertEqual(initial.route(front: task, alert: false, protected: false, now: 47), .pause)
  }

  func testSystemAlertClickOutsideTheShareableDirectoryDoesNotTakeOver() {
    let alert: pid_t = 55
    func matches(_ recipient: pid_t?, hit: pid_t? = nil) -> Bool {
      SystemAlert.receivedInput(target: task.pid, recipient: recipient, hit: hit) { $0 == alert }
    }
    XCTAssertTrue(matches(alert))
    XCTAssertTrue(matches(0, hit: alert))
    XCTAssertFalse(matches(task.pid, hit: alert))
    XCTAssertFalse(matches(other.pid, hit: alert))
    XCTAssertFalse(matches(nil))
    XCTAssertFalse(matches(nil, hit: task.pid))
    XCTAssertFalse(matches(0, hit: 999))
  }

  @MainActor func testSharingAlertPreservesOnlyTheInitialStreamAndItsTimeout() {
    let capture = Capture()
    var failures = 0
    capture.lost = { _ in failures += 1 }
    capture.armFirstFrameTimeout(initial: task, now: 0)
    XCTAssertFalse(capture.checkStartup(front: nil, alert: true, protected: false, now: 0.1))
    XCTAssertFalse(capture.expireWindowIfNeeded(now: 20))
    XCTAssertFalse(capture.ready)
    XCTAssertTrue(capture.checkStartup(front: task, alert: false, protected: false, now: 21))
    XCTAssertFalse(capture.expireWindowIfNeeded(now: 24.99))
    XCTAssertTrue(capture.expireWindowIfNeeded(now: 25))
    XCTAssertEqual(failures, 1)
    capture.armFirstFrameTimeout(initial: task, now: 30)
    XCTAssertFalse(capture.checkStartup(front: nil, alert: true, protected: false, now: 31))
    capture.stop()
    XCTAssertNil(capture.initialCapture)
    XCTAssertFalse(capture.expireWindowIfNeeded(now: 90))
    XCTAssertEqual(failures, 1)
  }

  @MainActor func testPermissionLossDuringAlertClearsQueuedInputAndLateCallbacks() {
    let capture = IsolatedCapture()
    capture.hasFrame = false
    let model = Companion(
      defaults: UserDefaults(suiteName: UUID().uuidString)!,
      readDesktopAccess: { DesktopAccess(accessibility: true, screenRecording: true) },
      capture: capture, activity: IsolatedActivity(), audio: IsolatedAudio())
    model.bindSession()
    model.ready = true
    model.start()
    defer { model.stop() }
    capture.armFirstFrameTimeout(initial: task, now: 1)
    model.draft = "pending"
    model.submit()
    XCTAssertFalse(capture.checkStartup(front: nil, alert: true, protected: false, now: 2))
    XCTAssertTrue(model.active)
    XCTAssertFalse(capture.checkStartup(front: nil, alert: true, protected: true, now: 3))
    capture.publish(Snapshot(surface: task, digest: Data(), time: 4, seq: 1), Data())
    XCTAssertTrue(model.paused)
    XCTAssertFalse(model.active || model.busy || capture.started)
    XCTAssertEqual(model.draft, "pending")
    XCTAssertNil(capture.initialCapture)
  }

  @MainActor func testCompanionRetainsOnlyTheCommittedTaskUntilIdleOrTakeover() throws {
    for speech in [false, true] {
      let suite = UUID().uuidString
      let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
      defer { defaults.removePersistentDomain(forName: suite) }
      let capture = IsolatedCapture()
      let model = Companion(
        defaults: defaults,
        readDesktopAccess: { DesktopAccess(accessibility: true, screenRecording: true) },
        capture: capture, activity: IsolatedActivity(), audio: IsolatedAudio())
      model.bindSession()
      model.ready = true
      model.voice = false
      model.start()
      defer { model.stop() }
      let snap = Snapshot(surface: task, digest: Data([1]), time: 0, seq: 17)
      XCTAssertNil(capture.preserveTask(snap))
      if !speech {
        model.draft = "Next"
        model.submit()
      }
      var commit: Message = ["event": "invalidate", "epoch": 1, "turn": 1]
      if !speech { commit["submission"] = 1 }
      model.receive(commit)
      if speech {
        model.receive(["event": "utterance", "epoch": 1, "turn": 1, "text": "Next"])
      }
      XCTAssertEqual(capture.preserveTask(snap), 1)
      if speech {
        model.takeControl()
      } else {
        model.receive(["event": "idle", "epoch": 1, "turn": 1])
      }
      XCTAssertNil(capture.preserveTask(snap))
    }
  }

  func testRepaintingScansExposeOnlyControlsWithIndependentNativeChecks() throws {
    let items: [Message] = [
      ["id": "a", "role": "AXButton", "label": "Next"],
      ["id": "b", "role": "AXInsertField", "label": "Body"],
      ["id": "c", "role": "AXEmptyField", "label": "Name"],
      ["id": "d", "role": "AXButton", "label": "Pause", "enabled": false],
    ]
    for front in [true, false] {
      let start = Snapshot(surface: task, digest: Data([1]), time: 1, seq: 2, foreground: front)
      let end = Snapshot(surface: task, digest: Data([2]), time: 1.2, seq: 3, foreground: front)
      let scan = ControlScan(items: items, page: nil, drawing: true)
      let body = try XCTUnwrap(scan.message(epoch: 1, from: start, through: end))
      let controls = try XCTUnwrap(body["items"] as? [Message])
      XCTAssertEqual(controls.compactMap { $0["id"] as? String }, front ? ["a", "c"] : ["a"])
      XCTAssertNil(body["shortcut_scope"])
    }
  }

  @MainActor func testCaretEvidenceIsLocalAndExpiresOnTheNextImage() {
    let capture = Capture()
    let original = Snapshot(surface: task, digest: Data([1]), time: 1, seq: 1)
    capture.emit(original, image: original.digest)
    let caret = FieldWriter.Caret(id: "a", offset: 3, length: 5)
    let hints = ["a": CGPoint(x: 15, y: 4)]
    capture.recordCaret(caret, points: hints, for: original)
    capture.ack(1)
    let heartbeat = Snapshot(surface: task, digest: original.digest, time: 1.2, seq: 2)
    capture.emit(heartbeat, image: original.digest)
    XCTAssertEqual(capture.published?.caret, caret)
    XCTAssertEqual(capture.published?.fieldPoints, hints)
    XCTAssertNil(capture.published?.message(epoch: 1, image: Data())["fieldPoints"])
    XCTAssertNil(capture.published?.message(epoch: 1, image: Data())["caret"])
    capture.ack(2)
    let changed = Snapshot(surface: task, digest: Data([2]), time: 1.4, seq: 3)
    capture.emit(changed, image: changed.digest)
    capture.recordCaret(caret, for: original)
    XCTAssertNil(capture.published?.caret)
    XCTAssertEqual(capture.published?.fieldPoints, [:])
    XCTAssertEqual(capture.snapshots[1]?.caret, caret)
    capture.stop()
  }

  @MainActor func testPublishedFrameCanLagTheLocalFrameDuringAcknowledgement() throws {
    let a = Snapshot(surface: task, digest: Data([1]), time: 1, seq: 1)
    let b = Snapshot(surface: task, digest: Data([2]), time: 2, seq: 2)
    for pending in [true, false] {
      let capture = Capture()
      capture.emit(a, image: a.digest)
      if !pending { capture.ack(a.seq) }
      capture.emit(b, image: b.digest)
      XCTAssertEqual(capture.published?.seq, pending ? 1 : 2)
      XCTAssertEqual(capture.current?.digest, b.digest)
      XCTAssertFalse(InputEvidence.accepts(a, current: capture.current, resolved: false))
      XCTAssertTrue(InputEvidence.accepts(a, current: capture.current, resolved: true))
      if pending {
        capture.ack(a.seq)
        capture.emit(b, image: b.digest)
        XCTAssertEqual(capture.published?.seq, 2)
      }
      capture.stop()
    }
  }

  func testNamedTargetCannotTransferBetweenDocumentsOrVisibilityBindings() {
    let a = Snapshot(surface: task, digest: Data([1]), time: 1, seq: 1)
    for view in [
      Snapshot(surface: other, digest: a.digest, time: 2, seq: 2),
      Snapshot(surface: task, digest: a.digest, time: 2, seq: 2, foreground: false),
      Snapshot(surface: task, digest: a.digest, time: 0, seq: 0),
    ] {
      XCTAssertFalse(InputEvidence.accepts(a, current: view, resolved: true))
    }
  }

  func testActiveTaskStaysOnTheOriginalWindowAcrossCoverAndHandoff() {
    let windows = [other, task]
    XCTAssertEqual(
      WindowFollow.taskWindow(current: task, front: other, directory: windows, background: false),
      task)
    XCTAssertNil(
      WindowFollow.taskWindow(current: task, front: other, directory: windows, background: true))
    XCTAssertEqual(
      WindowFollow.taskWindow(current: task, front: task, directory: windows, background: true),
      task)
    XCTAssertNil(
      WindowFollow.taskWindow(current: task, front: other, directory: [other], background: false))
    let modal = Surface(app: task.app, pid: task.pid, id: 13, bounds: task.bounds)
    XCTAssertNil(
      WindowFollow.taskWindow(
        current: task, front: modal, directory: [task, modal], background: false))
    let moved = Surface(
      app: task.app, pid: task.pid, id: task.id, bounds: task.bounds.offsetBy(dx: 20, dy: 40))
    XCTAssertEqual(
      WindowFollow.taskWindow(
        current: task, front: moved, directory: [moved, other], background: false), moved)
    XCTAssertNotEqual(WindowDirectory.key(task), WindowDirectory.key(moved))
    XCTAssertNil(
      WindowFollow.taskWindow(
        current: task, front: moved, directory: [moved, task], background: false))
  }

  func testSharedActivityHandlesEitherOrderAndYieldsToAmbiguousInput() {
    func elsewhere(_ front: Surface, _ pid: pid_t?, _ point: CGPoint? = nil) -> Bool {
      SharedActivity.elsewhere(
        target: task, front: front, recipient: pid, point: point, windows: [task, other])
    }
    for front in [task, other] {
      XCTAssertTrue(elsewhere(front, other.pid, CGPoint(x: 320, y: 60)))
      XCTAssertTrue(elsewhere(front, other.pid))
      XCTAssertFalse(elsewhere(front, task.pid))
      XCTAssertFalse(elsewhere(front, task.pid, CGPoint(x: 320, y: 60)))
      XCTAssertFalse(elsewhere(front, nil, CGPoint(x: 320, y: 60)))
      XCTAssertFalse(elsewhere(front, 12345))
    }
    XCTAssertTrue(elsewhere(other, nil, CGPoint(x: 570, y: 60)))
    XCTAssertFalse(elsewhere(task, nil))
  }

  func testNoForegroundRaiseDuringActiveTypingOrDragAndNoDelayForIdleHandoff() {
    var activity = SharedActivity()
    XCTAssertTrue(activity.quiet(at: 1, held: false))
    for tick in 0...30 {
      let now = Double(tick) / 10 + 2
      activity.note(at: now)
      XCTAssertFalse(activity.quiet(at: now + 0.49, held: false))
    }
    XCTAssertFalse(activity.quiet(at: 5.5, held: true))
    XCTAssertTrue(activity.quiet(at: 5.5, held: false))
  }

  @MainActor func testRetiredForegroundProposalReturnsOneNoEffectReceipt() {
    let gate = Gate(Capture())
    var receipts = [Message]()
    gate.onReceipt = { receipts.append($0.message(epoch: 1)) }
    gate.rebind(from: Snapshot(surface: task, digest: Data([1]), time: 0, seq: 3))
    gate.propose([
      "id": "late", "seq": 3, "window": task.identity, "action": ["op": "key", "key": "tab"],
    ])
    XCTAssertEqual(receipts.count, 1)
    XCTAssertEqual(receipts.first?["reason"] as? String, "foreground")
    XCTAssertEqual(receipts.first?["delivery"] as? String, "none")
    XCTAssertNil(receipts.first?["posted_at_ns"])
    XCTAssertFalse(gate.takeover)
  }

  func testMissingBrowserFieldProbeIsBoundedAndStopsOnConflictOrRevocation() {
    var reads = 0
    let otherField = Control(
      id: "", role: "AXFocusTarget", title: "Other", point: .zero,
      element: AXUIElementCreateApplication(task.pid))
    let hit = BrowserFields.readCandidate(now: { 1 }, whileValid: { true }) {
      reads += 1
      return reads == 2 ? otherField : nil
    }
    XCTAssertEqual(hit?.title, "Other")
    XCTAssertEqual(reads, 2)
    reads = 0
    XCTAssertNil(
      BrowserFields.readCandidate(now: { 1 }, whileValid: { reads == 0 }) {
        reads += 1
        return nil
      })
    XCTAssertEqual(reads, 1)
    reads = 0
    XCTAssertNil(
      BrowserFields.readCandidate(now: { Double(reads) }, whileValid: { true }) {
        reads += 1
        return nil
      })
    XCTAssertEqual(reads, 1)
    reads = 0
    XCTAssertNil(
      BrowserFields.readCandidate(now: { 1 }, whileValid: { true }) {
        reads += 1
        return nil
      })
    XCTAssertEqual(reads, 4)
  }

  func testNamedFieldRequiresTheSameElementLabelAndHitLocation() {
    let point = CGPoint(x: 100, y: 50)
    let node = AXUIElementCreateApplication(task.pid)
    let expected = Control(
      id: "field", role: "AXEmptyField", title: "Field", point: point, element: node)
    func candidate(
      _ element: AXUIElement, title: String = "Field", at location: CGPoint? = nil,
      role: String = "AXFocusTarget"
    ) -> Control {
      Control(id: "", role: role, title: title, point: location ?? point, element: element)
    }
    XCTAssertTrue(BrowserFields.matches(expected, hit: candidate(node)))
    XCTAssertFalse(BrowserFields.matches(expected, hit: nil))
    XCTAssertFalse(
      BrowserFields.matches(expected, hit: candidate(AXUIElementCreateApplication(other.pid))))
    XCTAssertFalse(BrowserFields.matches(expected, hit: candidate(node, title: "Other")))
    XCTAssertFalse(BrowserFields.matches(expected, hit: candidate(node, at: .zero)))
    XCTAssertFalse(BrowserFields.matches(expected, hit: candidate(node, role: "AXButton")))
  }

  func testFieldWithCoveredCenterChecksOnlyVerifiedPointsOnTheSameField() {
    let rect = CGRect(x: 20, y: 40, width: 200, height: 30)
    let center = CGPoint(x: 120, y: 55)
    var probes = [CGPoint]()
    let point = FieldWriter.verifiedPoint(center, bounds: rect) { point in
      probes.append(point)
      return point.x == 180
    }
    XCTAssertEqual(point, CGPoint(x: 180, y: 55))
    XCTAssertEqual(probes.map(\.x), [120, 60, 180])
    XCTAssertNil(FieldWriter.verifiedPoint(center, bounds: rect) { _ in false })
    XCTAssertNil(
      FieldWriter.verifiedPoint(center, bounds: rect.offsetBy(dx: 220, dy: 0)) {
        $0 != center
      })
    XCTAssertEqual(FieldWriter.verifiedPoint(center, bounds: nil) { _ in true }, center)
  }

  @MainActor func testCoveredPressCanWaitForAppKitAnimationWithoutRetry() throws {
    var calls = 0
    let posted = try BackgroundControls.pressOnce(
      checkedAt: ProcessInfo.processInfo.systemUptime, valid: { true },
      prepare: { timeout in timeout > 0.107 && timeout <= 0.3 }
    ) {
      calls += 1
      return true
    }
    XCTAssertGreaterThan(posted, 0)
    XCTAssertThrowsError(
      try BackgroundControls.pressOnce(
        checkedAt: ProcessInfo.processInfo.systemUptime, valid: { true },
        prepare: { _ in false }
      ) {
        calls += 1
        return true
      })
    XCTAssertEqual(calls, 1)
  }

  @MainActor func testCoveredPressChangesOnlyTheDisposableTargetEvenIfAckFails() {
    let foreground = NSMutableString(string: "other document")
    let covered = NSMutableString(string: "task")
    var count = 0
    XCTAssertThrowsError(
      try BackgroundControls.pressOnce(
        checkedAt: ProcessInfo.processInfo.systemUptime, valid: { true },
        perform: {
          count += 1
          covered.append(" advanced")
          return false
        }
      )
    ) { error in
      XCTAssertEqual((error as? Failure)?.message, "Control activation unconfirmed")
    }
    XCTAssertEqual(count, 1)
    XCTAssertEqual(covered, "task advanced")
    XCTAssertEqual(foreground, "other document")
  }

  func testBarMovesOnlyWhenItCoversTheRequestedPointAndAvoidsBothDragEnds() {
    let bar = CGRect(x: 350, y: 0, width: 300, height: 70)
    let screen = CGRect(x: 0, y: 0, width: 1000, height: 700)
    XCTAssertNil(BarAnchor.avoiding([CGPoint(x: 10, y: 10)], bar: bar, in: screen))
    XCTAssertEqual(
      BarAnchor.avoiding([CGPoint(x: 400, y: 40), CGPoint(x: 12, y: 12)], bar: bar, in: screen),
      .right)
  }

  func testTransitionMetadataOnlyRidesOnFreshPixels() {
    let snap = Snapshot(
      surface: task, digest: Data([2]), time: 2, seq: 3, foreground: false,
      transition: (WindowDirectory.key(task), 17))
    let payload = snap.message(epoch: 1, image: Data([2]))
    XCTAssertEqual(payload["binding_turn"] as? Int, 17)
    XCTAssertEqual(payload["rebound_from"] as? String, WindowDirectory.key(task))
    XCTAssertNil(snap.message(epoch: 1, image: Data())["binding_turn"])
  }

  @MainActor func testCoveredEditorIsDifferentFromAnOrdinaryRepaint() async throws {
    let window = Surface(app: "fixture", pid: 2, id: 8, bounds: .zero)
    let original = Snapshot(surface: window, digest: Data([1]), time: 0, seq: 1)
    let covered = Snapshot(surface: window, digest: Data([1]), time: 1, seq: 2, foreground: false)
    do {
      try await FieldWriter.awaitReview(
        original, current: { covered }, valid: { true }, timeout: .zero)
      XCTFail("Unexpected permission to write")
    } catch let error as Failure {
      XCTAssertEqual(error.message, "Foreground required")
    }
  }

  @MainActor func testSharedMacStaleBackgroundLookupIsDefinitelyBeforePress() {
    var posts = 0
    XCTAssertThrowsError(
      try BackgroundControls.pressOnce(
        checkedAt: ProcessInfo.processInfo.systemUptime - 1, valid: { true },
        perform: {
          posts += 1
          return true
        }
      )
    ) { error in
      XCTAssertEqual((error as? Failure)?.message, "Background control unavailable")
    }
    XCTAssertEqual(posts, 0)
  }
}
