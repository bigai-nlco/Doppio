import AppKit
import XCTest

@testable import Doppio

/// These tests use synthetic WindowServer metadata. No desktop lookup, capture
/// or application activation is required, even for the cancellation cases.
final class WindowDirectoryTests: XCTestCase {
  private let bounds = CGRect(x: -1320, y: 94, width: 800, height: 560)

  private func window(
    _ id: CGWindowID, pid: pid_t = 900_011, app: String = "example.editor", offset: CGFloat = 0
  ) -> Surface {
    Surface(app: app, pid: pid, id: id, bounds: bounds.offsetBy(dx: offset, dy: 0))
  }

  private func row(_ item: Surface) -> Message {
    [
      kCGWindowLayer as String: 0,
      kCGWindowOwnerPID as String: item.pid,
      kCGWindowNumber as String: item.id,
      kCGWindowBounds as String: item.bounds.dictionaryRepresentation,
      kCGWindowSharingState as String: 1,
      kCGWindowIsOnscreen as String: true,
      kCGWindowAlpha as String: 1.0,
    ]
  }

  func testOpaqueKeysBindTheWholeSurfaceAndRejectAmbiguousResults() {
    let original = window(7)
    let key = WindowDirectory.key(original)
    XCTAssertEqual(key, WindowDirectory.key(original))
    XCTAssertNotNil(key.range(of: "^[0-9a-f]{16}$", options: .regularExpression))
    XCTAssertEqual(WindowDirectory.resolve(key, in: [window(8), original]), original)
    for changed in [
      window(8), window(7, pid: 900_012), window(7, app: "example.another"),
      window(7, offset: 1),
    ] {
      XCTAssertNotEqual(WindowDirectory.key(changed), key)
      XCTAssertNil(WindowDirectory.resolve(key, in: [changed]))
    }
    XCTAssertNil(WindowDirectory.resolve(key, in: [original, original]))
    XCTAssertNil(WindowDirectory.resolve(key, in: []))
    XCTAssertNil(WindowDirectory.resolve(original.identity, in: [original]))
  }

  func testTargetGrantNeverIncludesEmptyOrProtectedOwners() {
    for bundle in [
      "", "com.apple.SecurityAgent", "dev.doppio.companion", "com.apple.keychainaccess",
    ] {
      XCTAssertFalse(DesktopAccess.canControl(bundle))
    }
  }

  func testReferenceSurvivesResizeWithoutGrantingInput() {
    let original = window(7)
    let reference = WindowDirectory.reference(original)
    XCTAssertEqual(reference, WindowDirectory.reference(window(7, offset: 24)))
    XCTAssertNil(WindowDirectory.resolve(reference, in: [original]))
    for other in [window(8), window(7, pid: 900_012), window(7, app: "example.another")] {
      XCTAssertNotEqual(reference, WindowDirectory.reference(other))
    }
  }

  func testDirectoryIncludesAllEligibleWindowsInZOrder() {
    let windows = (1...22).map { window(CGWindowID($0)) }
    var rows = windows.map(row)
    rows.insert(rows[1], at: 2)
    let result = WindowDirectory.candidates(rows) { row, pid in
      guard let id = row[kCGWindowNumber as String] as? CGWindowID else { return nil }
      return self.window(id, pid: pid)
    }
    XCTAssertEqual(result, windows)
    let candidates = WindowCandidate.describe(result, front: windows[19])
    XCTAssertEqual(candidates.count, 22)
    XCTAssertTrue(candidates[19].front)
  }

  func testHiddenProtectedAndDifferentlyOwnedWindowsCannotBeOffered() {
    let original = window(10)
    for (field, invalid) in [
      (kCGWindowIsOnscreen, false as Any), (kCGWindowLayer, 3), (kCGWindowSharingState, 0),
      (kCGWindowAlpha, 0.0), (kCGWindowOwnerPID, ProcessInfo.processInfo.processIdentifier),
    ] {
      var item = row(original)
      item[field as String] = invalid
      XCTAssertTrue(WindowDirectory.candidates([item]) { _, _ in original }.isEmpty)
    }
    for blocked in [
      window(10, pid: 900_012), window(10, app: "com.apple.SecurityAgent"),
      window(10, app: "com.apple.Passwords"), window(10, app: "dev.doppio.companion"),
      window(0),
    ] {
      XCTAssertTrue(WindowDirectory.candidates([row(original)]) { _, _ in blocked }.isEmpty)
    }
    XCTAssertTrue(WindowDirectory.candidates([row(original)]) { _, _ in nil }.isEmpty)
  }

  func testAutomaticSharingExcludesProtectedOwnersInBothModes() {
    XCTAssertTrue(Surface.permitsApplication("example.editor"))
    for bundle in [
      "", "com.apple.SecurityAgent", "com.apple.AuthorizationHost", "com.apple.CoreAuthUI",
      "com.apple.Terminal", "com.apple.PASSWORDS", "com.googlecode.iterm2",
      "com.agilebits.1Password", "dev.doppio.companion",
    ] {
      XCTAssertFalse(Surface.permitsApplication(bundle))
      let candidate = window(11, app: bundle)
      XCTAssertTrue(WindowDirectory.candidates([row(candidate)]) { _, _ in candidate }.isEmpty)
    }
  }

  func testAXMatchCannotSelectOverlappingWindowsOfOneApp() {
    let target = window(13)
    let samePosition = window(14)
    let twinElsewhere = window(15, pid: 900_012)
    XCTAssertTrue(WindowDirectory.uniqueGeometry(target, in: [row(twinElsewhere), row(target)]))
    XCTAssertFalse(WindowDirectory.uniqueGeometry(target, in: [row(target), row(samePosition)]))
    XCTAssertFalse(WindowDirectory.uniqueGeometry(target, in: [row(samePosition)]))
    XCTAssertFalse(WindowDirectory.uniqueGeometry(target, in: [row(window(13, offset: 1))]))
    XCTAssertFalse(
      WindowDirectory.uniqueGeometry(target, in: [row(target), row(window(15, offset: 1))]))
    XCTAssertFalse(WindowDirectory.uniqueGeometry(target, in: [row(window(13, offset: 10))]))
    XCTAssertTrue(WindowDirectory.matches(bounds, bounds.offsetBy(dx: 0.5, dy: -0.5)))
    XCTAssertFalse(WindowDirectory.matches(bounds, bounds.insetBy(dx: 3, dy: 0)))
  }

  func testApplicationLabelIsSingleLineAndBounded() {
    XCTAssertEqual(WindowDirectory.displayName(nil), "Application")
    XCTAssertEqual(WindowDirectory.displayName(" \n\t "), "Application")
    XCTAssertEqual(WindowDirectory.displayName("  调色\n板\u{0000} "), "调色板")
    let oversized = String(repeating: "🧭", count: 100)
    XCTAssertEqual(WindowDirectory.displayName(oversized).unicodeScalars.count, 64)
  }

  func testActiveDocumentCanFollowAnAuxiliaryWindowInZOrder() {
    let panel = window(7)
    let document = window(8, offset: 400)
    let other = window(10, pid: 500, offset: 400)
    let focused = document.bounds.offsetBy(dx: 0.5, dy: -0.5)
    XCTAssertEqual(WindowDirectory.foreground([panel, document], focusedBounds: focused), document)
    XCTAssertEqual(WindowDirectory.foreground([panel, other], focusedBounds: focused), panel)
    XCTAssertEqual(
      WindowDirectory.foreground(
        [panel, document, window(9, offset: 400)], focusedBounds: focused), panel)
    XCTAssertEqual(WindowDirectory.foreground([panel, document], focusedBounds: nil), panel)
    XCTAssertNil(WindowDirectory.foreground([], focusedBounds: focused))
    XCTAssertNil(WindowDirectory.Focus.unavailable.verified)
    for result in [WindowDirectory.Focus.mismatch, .nonunique, .unreadable] {
      XCTAssertEqual(result.verified, false)
    }
  }

  @MainActor func testLaunchScopeExcludesNavigationAndRequiresCurrentOwner() {
    for key in ["preview", "notes", "chrome", "textedit"] {
      XCTAssertEqual(Adapters.standaloneLaunch(["op": "open", "target": key]), key)
    }
    for invalid: Message in [
      ["op": "open", "target": "gmail"], ["op": "open", "target": "photobooth"],
      ["op": "open", "target": "unknown"], ["op": "search", "target": "preview"],
      ["op": "open", "target": "notes", "text": "extra"],
    ] {
      XCTAssertNil(Adapters.standaloneLaunch(invalid))
    }
    let origin = window(5)
    let sameOwner = window(6)
    func accepts(_ pid: pid_t, _ candidates: [Surface]) -> Bool {
      WindowDirectory.ownsLaunchSource(origin, pid: pid, app: origin.app, windows: candidates)
    }
    XCTAssertTrue(accepts(origin.pid, [sameOwner, origin]))
    XCTAssertFalse(accepts(88, [origin]))
    XCTAssertFalse(accepts(origin.pid, [sameOwner]))
    XCTAssertFalse(accepts(origin.pid, [window(5, offset: 3)]))
    XCTAssertFalse(accepts(origin.pid, [origin, origin]))
    let protected = window(9, app: "com.apple.SecurityAgent")
    XCTAssertFalse(
      WindowDirectory.ownsLaunchSource(
        protected, pid: protected.pid, app: protected.app, windows: [protected]))
  }

  func testGreatestVisibleDisplayAndUnequalAdjacentPanes() {
    let screen = CGRect(x: 0, y: 0, width: 1500, height: 900)
    let adjacent = screen.offsetBy(dx: 1500, dy: 0)
    let first = Surface(
      app: "test", pid: 1, id: 1, bounds: CGRect(x: 0, y: 0, width: 550, height: 800))
    let second = Surface(
      app: "test", pid: 1, id: 2, bounds: CGRect(x: 550, y: 0, width: 970, height: 800))
    let screens = [screen, adjacent]
    let layout = WindowLayout([second, first], front: second, displays: screens)
    XCTAssertEqual(layout.display, screen)
    XCTAssertTrue(layout.relations(second).contains("right"))
    XCTAssertTrue(layout.relations(first).contains("left"))
    XCTAssertNil(WindowLayout.primaryDisplay(screen.offsetBy(dx: 750, dy: 0), screens))
  }

  func testActivationNeedsTheReportedProcessBeforeTheDeadline() {
    let target = window(1)
    func result(
      _ activation: WindowFollow.Activation, _ waiting: Bool = true,
      protected: Bool = false
    ) -> WindowFollow {
      WindowFollow.route(
        current: nil, front: target, protected: protected,
        expected: target.app, waiting: waiting, activation: activation)
    }
    XCTAssertEqual(result(.pending), .wait)
    XCTAssertEqual(result(.launched(target.pid + 1)), .wait)
    XCTAssertEqual(result(.launched(target.pid)), .replace)
    XCTAssertEqual(result(.launched(target.pid), false), .pause)
    XCTAssertEqual(result(.launched(target.pid), protected: true), .pause)
  }

  @MainActor func testRevokedRaiseStopsBeforeAnyDesktopLookup() async {
    do {
      try await WindowDirectory.raise(window(10)) { false }
      XCTFail("A revoked proposal must never reach an application")
    } catch let failure as Failure {
      XCTAssertEqual(failure.message, "Window changed")
    } catch {
      XCTFail("Unexpected failure")
    }
  }

  @MainActor func testCancellationStopsBeforeAWindowCanBeRaised() async {
    let task = Task { @MainActor in
      try await WindowDirectory.raise(window(10)) {
        XCTFail("Cancelled operation reached authority check")
        return false
      }
    }
    task.cancel()
    do {
      try await task.value
      XCTFail("Window activation was not cancelled")
    } catch {
      XCTAssertTrue(error is CancellationError)
    }
  }
  func testSpatialReferenceUsesGeometryRatherThanWindowOrder() {
    let screen = CGRect(x: -1600, y: 0, width: 1600, height: 900)
    let left = window(1, offset: -280)
    let right = window(2, offset: 520)
    for windows in [[right, left], [left, right]] {
      let layout = WindowLayout(windows, front: right, displays: [screen])
      XCTAssertEqual(layout.relations(left), ["left", "leftmost"])
      XCTAssertEqual(layout.relations(right), ["right", "rightmost"])
    }
    let above = Surface(
      app: left.app, pid: left.pid, id: 3, bounds: CGRect(x: -1400, y: 20, width: 300, height: 350))
    let below = Surface(
      app: left.app, pid: left.pid, id: 4, bounds: CGRect(x: -1400, y: 480, width: 300, height: 350)
    )
    let layout = WindowLayout([below, above], front: below, displays: [screen])
    XCTAssertEqual(layout.relations(above), ["above", "topmost"])
    XCTAssertEqual(layout.relations(below), ["below", "bottommost"])
  }

  func testSpatialReferenceRejectsAmbiguityAndHiddenWindows() {
    let screen = CGRect(x: -1600, y: 0, width: 1600, height: 900)
    let other = screen.offsetBy(dx: 1600, dy: 0)
    let left = window(1, offset: -280)
    let overlap = window(2, offset: 200)
    let cover = window(3, pid: 777, app: "other", offset: -280)
    let crossing = window(4, offset: 1000)
    for windows in [
      [cover, left], [left, overlap], [left, crossing],
      [left] + (5...19).map { window(CGWindowID($0), offset: 520) },
    ] {
      let layout = WindowLayout(windows, front: windows[0], displays: [screen, other])
      XCTAssertTrue(layout.relations(left).isEmpty)
    }
  }
}
