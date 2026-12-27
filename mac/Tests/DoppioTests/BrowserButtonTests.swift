import AppKit
import XCTest

@testable import Doppio

final class BrowserButtonTests: XCTestCase {
  func testWebPointNeverResolvesAMovedDuplicateOrDifferentControl() throws {
    let point = CGPoint(x: 54, y: 109)
    let element = AXUIElementCreateApplication(getpid())
    let item = Control(id: "a", role: "AXCheckBox", title: "Option", point: point, element: element)
    let moved = Control(
      id: "a", role: "AXCheckBox", title: "Option", point: .zero, element: element)
    XCTAssertEqual(try Accessibility.unique("a", in: [item], webPoint: point).point, point)
    XCTAssertThrowsError(try Accessibility.unique("b", in: [item], webPoint: point))
    XCTAssertThrowsError(try Accessibility.unique("a", in: [moved], webPoint: point))
    XCTAssertThrowsError(try Accessibility.unique("a", in: [item, moved], webPoint: point))
    XCTAssertThrowsError(try Accessibility.unique("a", in: [], webPoint: nil))
  }

  @MainActor func testPressChecksPageBeforeExactOwnershipAndPostsOnce() throws {
    let page = try XCTUnwrap(URL(string: "https://example.org/form"))
    var checks = [String]()
    let start = HostClock.nowNS
    let result = try BrowserButton.press(
      pageAtPoint: {
        checks.append("page")
        return (page, false)
      },
      ownsPoint: {
        checks.append("owner")
        return true
      },
      valid: {
        checks.append("authority")
        return true
      },
      post: {
        checks.append("post")
        return true
      })
    XCTAssertGreaterThanOrEqual(result, start)
    XCTAssertEqual(checks, ["page", "owner", "authority", "post"])
  }

  @MainActor func testPressRefusesMissingPageSendWrongControlAndStaleReview() throws {
    let page = try XCTUnwrap(URL(string: "https://example.org/form"))
    for failure in ["missing", "send", "owner", "stale", "timeout"] {
      var posts = 0
      XCTAssertThrowsError(
        try BrowserButton.press(
          pageAtPoint: { failure == "missing" ? nil : (page, failure == "send") },
          ownsPoint: { failure != "owner" }, valid: { failure != "stale" },
          post: {
            posts += 1
            return false
          }))
      XCTAssertEqual(posts, failure == "timeout" ? 1 : 0, failure)
    }
  }

  @MainActor func testCancelledPressAfterHitDoesNotPost() async throws {
    let page = try XCTUnwrap(URL(string: "https://example.org/form"))
    let task = Task { @MainActor in
      XCTAssertThrowsError(
        try BrowserButton.press(
          pageAtPoint: { (page, false) }, ownsPoint: { true },
          valid: {
            withUnsafeCurrentTask { $0?.cancel() }
            return true
          },
          post: {
            XCTFail("Cancelled")
            return true
          }))
    }
    try await task.value
  }

  @MainActor func testOneUnmodifiedLeftClickAtResolvedPointWithoutHostPosting() throws {
    let point = CGPoint(x: -221, y: 329)
    let events = try BrowserButton.makeEvents(at: point)
    var received = [CGEvent]()
    let before = HostClock.nowNS
    let time = try BrowserButton.deliver(events, permitted: { true }, post: { received.append($0) })
    XCTAssertGreaterThanOrEqual(time, before)
    XCTAssertEqual(received.map(\.type), [.mouseMoved, .leftMouseDown, .leftMouseUp])
    XCTAssertEqual(received.map { $0.getIntegerValueField(.mouseEventClickState) }, [0, 1, 1])
    for event in received {
      XCTAssertEqual(event.location, point)
      XCTAssertTrue(event.flags.isEmpty)
      XCTAssertEqual(event.getIntegerValueField(.eventSourceUserData), Input.tag)
    }
  }

  @MainActor func testEvidenceClockStartsAfterFinalMouseUp() throws {
    let events = try BrowserButton.makeEvents(at: .zero, selectWord: true)
    var releases = [UInt64]()
    let receipt = try BrowserButton.deliver(events, permitted: { true }) {
      if $0.type == .leftMouseUp { releases.append(HostClock.nowNS) }
    }
    XCTAssertEqual(releases.count, 2)
    XCTAssertGreaterThanOrEqual(receipt, try XCTUnwrap(releases.last))
  }

  @MainActor func testChangedTargetAndCancelledTurnPostNothing() async throws {
    let events = try BrowserButton.makeEvents(at: CGPoint(x: 10, y: 10))
    XCTAssertThrowsError(
      try BrowserButton.deliver(events, permitted: { false }, post: { _ in XCTFail("Stale") }))
    let task = Task { @MainActor in
      withUnsafeCurrentTask { $0?.cancel() }
      XCTAssertThrowsError(
        try BrowserButton.deliver(events, permitted: { true }, post: { _ in XCTFail("Cancelled") }))
    }
    try await task.value
  }
}
