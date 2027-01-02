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
}
