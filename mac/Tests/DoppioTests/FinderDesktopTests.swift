import AppKit
import XCTest

@testable import Doppio

/// Exercises the real launch and no-image state machine without ever querying
/// a display, a window list, a capture stream, Accessibility or an audio device.
private final class NoDisplayCapture: Capture {
  var front: Surface?
  override var desktopDisplay: CGDirectDisplayID? { nil }
  override func initialSurface() -> Surface? { front }
}

final class FinderDesktopTests: XCTestCase {
  private let finder = "com.apple.finder"
  private let display = CGRect(x: 0, y: 0, width: 1200, height: 800)
  private var desktop: Surface {
    Surface.clearDesktop(app: finder, pid: 21, rows: [], companion: 31)!
  }

  private func row(_ pid: pid_t, layer: Int = 0) -> Message {
    [kCGWindowLayer as String: layer, kCGWindowOwnerPID as String: pid]
  }

  func testOnlyACompletelyClearForegroundFinderIsEligible() {
    let ownAndMenu = [row(31), row(42, layer: 25)]
    XCTAssertEqual(
      Surface.clearDesktop(app: finder, pid: 21, rows: ownAndMenu, companion: 31), desktop)
    for blocked in [row(21), row(22), [:], [kCGWindowLayer as String: 0]] {
      XCTAssertNil(
        Surface.clearDesktop(
          app: finder, pid: 21, rows: ownAndMenu + [blocked], companion: 31))
    }
    XCTAssertNil(Surface.clearDesktop(app: Chrome.bundle, pid: 21, rows: [], companion: 31))
    XCTAssertNil(Surface.clearDesktop(app: nil, pid: 21, rows: [], companion: 31))
    XCTAssertNil(Surface.clearDesktop(app: finder, pid: 0, rows: [], companion: 31))
    XCTAssertNil(Surface.clearDesktop(app: finder, pid: 31, rows: [], companion: 31))
  }

  func testWindowlessScopesKeepOtherWindowsAndDesktopPixelsPrivate() throws {
    for (app, pid, rows) in [
      (nil, nil, []), (finder, 21, [row(42)]), ("example.app", 32, []),
      ("dev.doppio.companion", 31, [row(31)]),
    ] as [(String?, pid_t?, [Message])] {
      let scope = try XCTUnwrap(Surface.desktopScope(app: app, pid: pid, rows: rows, companion: 31))
      XCTAssertTrue(scope.windowless && scope.isDesktop)
      XCTAssertNil(scope.cocoa)
      XCTAssertNil(scope.point(["x": 0.1, "y": 0.5]))
      XCTAssertFalse(
        DesktopShare.includes(
          scope, bundle: finder, pid: 21, layer: DesktopShare.icons, frame: display,
          display: display))
      let frame = Snapshot(surface: scope, digest: Data(), time: 1, seq: 1, capturedAtNS: 60)
        .message(epoch: 1, image: Data([42]))
      XCTAssertEqual(frame["window"] as? String, "desktop-workspace")
      XCTAssertEqual(frame["desktop_unavailable"] as? Bool, true)
      XCTAssertEqual(frame["image"] as? String, "")
      XCTAssertNil(frame["captured_at_ns"])
      XCTAssertNil(frame["windows"])
    }
    for restricted in [
      "com.apple.Passwords", "com.apple.systempreferences", "com.apple.SecurityAgent",
    ] {
      XCTAssertNil(Surface.desktopScope(app: restricted, pid: 42, rows: [], companion: 31))
    }
    XCTAssertNil(Surface.desktopScope(app: nil, pid: nil, rows: [row(24)], companion: 31))
    XCTAssertNil(Surface.desktopScope(app: nil, pid: 42, rows: [], companion: 31))
  }

  @MainActor func testNoAppWindowSupportsExplicitMicrophoneAndRevokesOnChange() throws {
    let scope = try XCTUnwrap(Surface.desktopScope(app: nil, pid: nil, rows: [], companion: 31))
    let capture = NoDisplayCapture()
    capture.front = scope
    let audio = IsolatedAudio()
    let model = Companion(
      defaults: UserDefaults(suiteName: UUID().uuidString)!,
      readDesktopAccess: { DesktopAccess(accessibility: true, screenRecording: true) },
      capture: capture, activity: IsolatedActivity(), audio: audio)
    defer { model.quit() }
    model.receive(["event": "ready"])
    XCTAssertFalse(model.mic || audio.recording)
    model.toggleMic()
    XCTAssertTrue(model.active && model.mic && audio.recording && capture.canSubmit())
    XCTAssertTrue(try XCTUnwrap(capture.current).desktopUnavailable)
    XCTAssertFalse(capture.acceptsAnnotation(window: scope.identity))
    XCTAssertTrue(WindowDirectory.ownsLaunchSource(scope, pid: nil, app: nil, windows: [scope]))
    XCTAssertFalse(WindowDirectory.ownsLaunchSource(scope, pid: 23, app: finder, windows: [scope]))
    capture.front = desktop
    XCTAssertFalse(capture.canSubmit())
    XCTAssertThrowsError(try capture.expect(Chrome.bundle))
    model.stop()
    XCTAssertFalse(capture.ready || model.active || model.mic || audio.recording)
  }

  func testOnlyDesktopLayerWindowsFromExpectedOwnersOnMainDisplayAreIncluded() {
    func includes(_ app: String, pid: pid_t = 21, layer: Int, frame: CGRect? = nil) -> Bool {
      DesktopShare.includes(
        desktop, bundle: app, pid: pid, layer: layer, frame: frame ?? display, display: display)
    }
    XCTAssertTrue(includes(finder, layer: DesktopShare.icons))
    XCTAssertTrue(includes("com.apple.wallpaper.agent", pid: 51, layer: DesktopShare.wallpaper))
    XCTAssertFalse(includes(finder, pid: 22, layer: DesktopShare.icons))
    XCTAssertFalse(includes(finder, layer: 0))
    XCTAssertFalse(includes("dev.doppio.companion", layer: DesktopShare.icons))
    XCTAssertFalse(includes("com.apple.notificationcenterui", layer: DesktopShare.wallpaper))
    XCTAssertFalse(includes("com.apple.dock", layer: 20))
    XCTAssertFalse(includes("com.apple.WindowManager", layer: 24))
    XCTAssertFalse(includes(finder, layer: DesktopShare.icons, frame: .zero))
    XCTAssertFalse(
      includes(finder, layer: DesktopShare.icons, frame: display.offsetBy(dx: 1200, dy: 0)))
  }

  func testRealImageAndHeartbeatAreDistinctFromExplicitUnavailability() {
    var snapshot = Snapshot(
      surface: desktop, digest: Data([3]), time: 4, seq: 12, capturedAtNS: 600,
      windows: [WindowCandidate(key: "excluded", name: "Hidden", front: false)])
    let bytes = Data([12, 34])
    let frame = snapshot.message(epoch: 3, image: bytes)
    XCTAssertEqual(
      Set(frame.keys),
      [
        "event", "epoch", "seq", "window", "app", "image", "foreground", "desktop",
        "captured_at_ns",
      ])
    XCTAssertEqual(frame["app"] as? String, finder)
    XCTAssertEqual(frame["window"] as? String, "finder-desktop")
    XCTAssertEqual(frame["desktop"] as? Bool, true)
    XCTAssertEqual(frame["foreground"] as? Bool, true)
    XCTAssertEqual(frame["captured_at_ns"] as? UInt64, 600)
    XCTAssertEqual(frame["image"] as? String, bytes.base64EncodedString())
    XCTAssertEqual(snapshot.badge, "Desktop")
    let heartbeat = snapshot.message(epoch: 3, image: Data())
    XCTAssertEqual(heartbeat["image"] as? String, "")
    XCTAssertNil(heartbeat["captured_at_ns"])
    XCTAssertNil(heartbeat["desktop_unavailable"])
    snapshot.desktopUnavailable = true
    let unavailable = snapshot.message(epoch: 3, image: bytes)
    XCTAssertEqual(unavailable["image"] as? String, "")
    XCTAssertEqual(unavailable["desktop_unavailable"] as? Bool, true)
    XCTAssertNil(unavailable["captured_at_ns"])
    XCTAssertNil(unavailable["target"])
    XCTAssertNil(unavailable["windows"])
    XCTAssertEqual(snapshot.badge, "Desktop · No image")
  }

  @MainActor func testOnlyRegisteredOpenAndValidatedSearchPassDesktopAuthority() {
    XCTAssertTrue(Adapters.allowsDesktopLaunch(["op": "open", "target": "chrome"]))
    XCTAssertTrue(Adapters.allowsDesktopLaunch(["op": "open", "target": "textedit"]))
    XCTAssertTrue(Adapters.allowsDesktopLaunch(["op": "search", "query": "local plants"]))
    let blocked: [Message] = [
      ["op": "open", "target": "terminal"], ["op": "open", "target": "https://example.org"],
      ["op": "open", "target": "chrome", "url": "https://example.org"],
      ["op": "search", "query": "x\ny"], ["op": "search", "query": " "],
      ["op": "search", "query": "x", "target": "remote"], ["op": "click", "x": 0.2, "y": 0.3],
      ["op": "send"], ["op": "clock"], ["op": "launch"], [:],
    ]
    for item in blocked { XCTAssertFalse(Adapters.allowsDesktopLaunch(item)) }
  }

  @MainActor func testNoImageStillSupportsLaunchAndRevokesOnForegroundChange() throws {
    let capture = NoDisplayCapture()
    capture.front = desktop
    var published: [Snapshot] = []
    capture.publish = { snapshot, bytes in
      XCTAssertTrue(bytes.isEmpty)
      published.append(snapshot)
    }
    capture.start(desktop)
    defer { capture.stop() }
    let first = try XCTUnwrap(published.first)
    XCTAssertTrue(first.desktopUnavailable && capture.ready && capture.canSubmit())
    XCTAssertFalse(capture.acceptsAnnotation(window: desktop.identity))
    XCTAssertNil(desktop.point(["x": 0.2, "y": 0.8]))
    XCTAssertNil(desktop.cocoa)
    XCTAssertEqual(
      CaptionDisplay.frame(for: desktop.cocoa, displays: [], fallback: display), display)
    capture.front = nil
    XCTAssertFalse(capture.canSubmit())
    XCTAssertThrowsError(try capture.expect(Chrome.bundle))
    capture.front = desktop
    try capture.expect(Chrome.bundle, page: Chrome.home)
    XCTAssertFalse(capture.ready || capture.canSubmit())
    XCTAssertNil(capture.snapshots[first.seq])
    capture.start(desktop)
    XCTAssertGreaterThan(try XCTUnwrap(capture.current?.seq), first.seq)
    capture.stop()
    XCTAssertTrue(capture.snapshots.isEmpty)
    XCTAssertFalse(capture.ready || capture.canSubmit())
  }

  @MainActor func testDesktopBlocksEveryInputBeforeInspectionOrReview() throws {
    let capture = NoDisplayCapture()
    capture.front = desktop
    capture.start(desktop)
    defer { capture.stop() }
    let frame = try XCTUnwrap(capture.current)
    let gate = Gate(capture)
    gate.permitted = {
      XCTFail("Must reject before reaching the writer")
      return false
    }
    gate.onReview = { _ in XCTFail("Desktop input cannot be reviewed") }
    var receipts: [InputReceipt] = []
    gate.onReceipt = { receipts.append($0) }
    for op in [
      "key", "click", "drag", "press", "type", "insert", "fill", "revise", "scroll", "send",
      "move", "hit", "play", "sample", "clock", "photo", "round", "video", "scan", "unknown",
    ] {
      gate.propose([
        "id": op, "seq": frame.seq, "window": desktop.identity, "routine": true,
        "action": ["op": op],
      ])
      XCTAssertEqual(receipts.last?.id, op)
      XCTAssertEqual(receipts.last?.result, "Open an application first")
      XCTAssertNil(receipts.last?.postedAtNS)
      XCTAssertFalse(gate.takeover)
    }
  }

  @MainActor func testAutomaticStartSupportsOnlyCaptionsAndStopsWithoutAudio() {
    let capture = NoDisplayCapture()
    capture.front = desktop
    let audio = IsolatedAudio()
    let model = Companion(
      defaults: UserDefaults(suiteName: UUID().uuidString)!,
      readDesktopAccess: { DesktopAccess(accessibility: true, screenRecording: true) },
      capture: capture, activity: IsolatedActivity(), audio: audio)
    defer { model.quit() }
    XCTAssertTrue(model.checkDesktopAccess())
    model.prepareDesktopLaunch()
    model.receive(["event": "ready"])
    XCTAssertTrue(model.active && capture.ready && model.share && model.control)
    XCTAssertFalse(model.mic || audio.recording)
    var marks: [String] = []
    model.draw = { items, bounds in
      XCTAssertNil(bounds)
      marks = items.compactMap { $0["id"] as? String }
    }
    model.receive([
      "epoch": 1, "turn": 0, "event": "overlay", "window": desktop.identity,
      "marks": [
        ["id": "guide", "shape": "arrow"], ["id": CaptionDisplay.id, "shape": "ring"],
        ["id": CaptionDisplay.id, "shape": "label", "text": "Hello"],
      ],
    ])
    XCTAssertEqual(marks, [CaptionDisplay.id])
    model.stop()
    XCTAssertFalse(model.active || model.control || model.share || capture.ready)
    XCTAssertTrue(marks.isEmpty)
  }

  func testLaunchWaitsForRealWindowAndHonorsProtection() {
    let app = Surface(app: Chrome.bundle, pid: 11, id: 1, bounds: display)
    XCTAssertEqual(WindowFollow.route(current: nil, front: desktop), .replace)
    XCTAssertEqual(WindowFollow.route(current: desktop, front: desktop), .keep)
    XCTAssertEqual(WindowFollow.route(current: desktop, front: app), .replace)
    XCTAssertEqual(WindowFollow.route(current: app, front: desktop), .replace)
    XCTAssertEqual(WindowFollow.route(current: desktop, front: nil), .pause)
    XCTAssertEqual(WindowFollow.route(current: desktop, front: desktop, protected: true), .pause)
    for expected in [Chrome.bundle, finder] {
      XCTAssertEqual(
        WindowFollow.route(current: nil, front: desktop, expected: expected, waiting: true), .wait)
      XCTAssertEqual(WindowFollow.route(current: nil, front: desktop, expected: expected), .pause)
    }
    XCTAssertEqual(WindowFollow.route(current: nil, front: app, expected: Chrome.bundle), .replace)
  }
}
