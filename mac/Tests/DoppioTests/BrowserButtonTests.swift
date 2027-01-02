import AppKit
import XCTest

@testable import Doppio

final class BrowserButtonTests: XCTestCase {
  private let window = Surface(
    app: "sample", pid: 10, id: 44, bounds: CGRect(x: -300, y: -50, width: 500, height: 420))

  @MainActor func testOneUnmodifiedLeftClickAtResolvedPointWithoutHostPosting() throws {
    let point = CGPoint(x: -221, y: 329)
    let events = try AgentPointer.events(for: .click, at: point, on: window)
    var received = [CGEvent]()
    let before = HostClock.nowNS
    let time = try AgentPointer.deliver(events, permitted: { true }, post: { received.append($0) })
    XCTAssertGreaterThanOrEqual(time, before)
    XCTAssertEqual(received.map(\.type), [.mouseMoved, .leftMouseDown, .leftMouseUp])
    XCTAssertEqual(received.map { $0.getIntegerValueField(.mouseEventClickState) }, [0, 1, 1])
    for event in received {
      XCTAssertEqual(event.location, point)
      XCTAssertEqual(NSEvent(cgEvent: event)?.windowNumber, Int(window.id))
      XCTAssertTrue(event.flags.isEmpty)
      XCTAssertEqual(event.getIntegerValueField(.eventSourceUserData), Input.tag)
    }
  }

  @MainActor func testEvidenceClockStartsAfterFinalMouseUp() throws {
    let events = try AgentPointer.events(for: .doubleClick, at: .zero, on: window)
    var releases = [UInt64]()
    let receipt = try AgentPointer.deliver(events, permitted: { true }) {
      if $0.type == .leftMouseUp { releases.append(HostClock.nowNS) }
    }
    XCTAssertEqual(releases.count, 2)
    XCTAssertGreaterThanOrEqual(receipt, try XCTUnwrap(releases.last))
  }

  @MainActor func testChangedTargetAndCancelledTurnPostNothing() async throws {
    let events = try AgentPointer.events(for: .click, at: CGPoint(x: 10, y: 10), on: window)
    XCTAssertThrowsError(
      try AgentPointer.deliver(events, permitted: { false }, post: { _ in XCTFail("Stale") }))
    let task = Task { @MainActor in
      withUnsafeCurrentTask { $0?.cancel() }
      XCTAssertThrowsError(
        try AgentPointer.deliver(events, permitted: { true }, post: { _ in XCTFail("Cancelled") }))
    }
    try await task.value
  }
}
