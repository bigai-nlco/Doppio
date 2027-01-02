import AppKit
import XCTest

@testable import Doppio

final class DesktopTaskTests: XCTestCase {
  func testPlacementHasNoCoordinatesAndRespectsVisibleFrame() {
    XCTAssertNil(WindowPlacement.side(["op": "place_window", "side": "left", "x": 0]))
    XCTAssertNil(WindowPlacement.side(["op": "place_window", "side": "middle"]))
    XCTAssertEqual(WindowPlacement.side(["op": "place_window", "side": "right"]), "right")
    let area = CGRect(x: -1600, y: 30, width: 1600, height: 810)
    XCTAssertEqual(
      WindowPlacement.desired("left", area: area), CGRect(x: -1600, y: 30, width: 800, height: 810))
    XCTAssertEqual(WindowPlacement.desired("right", area: area)?.maxX, 0)
    XCTAssertNil(WindowPlacement.desired("right", area: .zero))
  }

  let screen = CGRect(x: 0, y: 0, width: 1600, height: 900)
  func window(_ number: UInt32, _ x: CGFloat, _ width: CGFloat, app: String = "example") -> Surface
  {
    Surface(app: app, pid: 100, id: number, bounds: CGRect(x: x, y: 30, width: width, height: 820))
  }
  func testWindowPlacementShrinksBeforeMovingThenGrowsWithinTheTarget() {
    let start = CGRect(x: 60, y: 160, width: 1100, height: 580)
    let goal = CGRect(x: 800, y: 20, width: 800, height: 880)
    let route = WindowPlacement.path(from: start, to: goal)
    XCTAssertEqual(
      route,
      [
        CGRect(x: 60, y: 160, width: 800, height: 580),
        CGRect(x: 800, y: 20, width: 800, height: 580), goal,
      ])
    XCTAssertTrue(WindowPlacement.path(from: goal, to: goal).isEmpty)
    XCTAssertEqual(WindowPlacement.path(from: goal.offsetBy(dx: -800, dy: 0), to: goal), [goal])
    XCTAssertTrue(route.allSatisfy { CGRect(x: 0, y: 0, width: 1600, height: 900).contains($0) })
  }

  func testActivationWithoutAXRequiresUniqueOwnerAcrossSpacesAndExactGeometry() {
    let target = window(9, 0, 800)
    let row: Message = [
      kCGWindowOwnerPID as String: target.pid, kCGWindowNumber as String: target.id,
      kCGWindowLayer as String: 0,
      kCGWindowBounds as String: target.bounds.dictionaryRepresentation,
      kCGWindowIsOnscreen as String: true,
    ]
    func allowed(_ rows: [Message], previous: pid_t = 101) -> Bool {
      WindowDirectory.soleWindow(target, previous: previous, in: rows)
    }
    XCTAssertTrue(allowed([row]))
    XCTAssertFalse(allowed([row], previous: target.pid))
    XCTAssertFalse(allowed([]))
    var hidden = row
    hidden[kCGWindowIsOnscreen as String] = false
    hidden[kCGWindowNumber as String] = UInt32(10)
    XCTAssertFalse(allowed([hidden, row]))
    XCTAssertFalse(allowed([hidden]))
    var moved = row
    moved[kCGWindowBounds as String] = target.bounds.offsetBy(dx: 5, dy: 0).dictionaryRepresentation
    XCTAssertFalse(allowed([moved]))
  }

  func testLogicalIdentitySurvivesMovementButNotAuthorityOrAnotherWindow() {
    let a = window(6, 0, 760)
    let moved = window(6, 15, 760)
    XCTAssertEqual(WindowDirectory.logicalKey(a), WindowDirectory.logicalKey(moved))
    XCTAssertNotEqual(WindowDirectory.logicalKey(a), WindowDirectory.logicalKey(window(7, 0, 760)))
    XCTAssertNotEqual(WindowDirectory.key(a), WindowDirectory.key(moved))
    XCTAssertNil(WindowDirectory.resolve(WindowDirectory.key(a), in: [moved]))
  }
  func testDominantSideSurvivesSmallDividerOverlapAndCoveredWindow() {
    let left = window(1, 0, 799, app: "other")
    let right = window(2, 799, 801)
    let back = window(3, 0, 1600)
    let layout = WindowLayout([right, left, back], front: right, displays: [screen])
    XCTAssertTrue(layout.relations(right).contains("right"))
    XCTAssertTrue(layout.relations(left).contains("left"))
    XCTAssertTrue(layout.relations(back).isEmpty)
    let centered = window(4, 400, 800)
    XCTAssertTrue(
      WindowLayout([centered], front: centered, displays: [screen]).relations(centered).isEmpty)
  }
  func testDocumentBoundLinksSurviveARepaintWithoutGivingFieldAuthority() {
    let t = window(1, 0, 800, app: Chrome.bundle)
    let first = Snapshot(surface: t, digest: Data([1]), time: 10, seq: 1, foreground: true)
    let end = Snapshot(surface: t, digest: Data([2]), time: 10.08, seq: 2, foreground: true)
    let link: Message = [
      "role": "AXLink", "id": String(repeating: "a", count: 16), "label": "Details",
    ]
    var scan = ControlScan(
      items: [link, ["role": "AXInsertField"]], page: URL(string: "https://example.org/test"))
    XCTAssertNil(scan.message(epoch: 1, from: first, through: end))
    scan.document = String(repeating: "b", count: 16)
    let result = scan.message(epoch: 1, from: first, through: end)
    XCTAssertEqual(
      (result?["items"] as? [Message])?.compactMap { $0["role"] as? String }, ["AXLink"])
  }
}
