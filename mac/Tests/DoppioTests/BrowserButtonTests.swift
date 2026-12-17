import AppKit
import XCTest

@testable import Doppio

final class BrowserButtonTests: XCTestCase {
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
