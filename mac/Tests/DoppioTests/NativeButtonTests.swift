import AppKit
import XCTest

@testable import Doppio

final class NativeButtonTests: XCTestCase {
  @MainActor func testOnePressAfterFinalChecks() throws {
    var order: [String] = []
    let before = HostClock.nowNS
    let posted = try NativeButton.pressOnce(
      actions: {
        order.append("actions")
        return [kAXShowMenuAction, kAXPressAction]
      },
      ownsPoint: {
        order.append("owner")
        return true
      },
      enabled: {
        order.append("enabled")
        return true
      },
      valid: {
        order.append("current")
        return true
      },
      held: {
        order.append("held")
        return false
      },
      perform: {
        order.append("press")
        return true
      })
    XCTAssertGreaterThanOrEqual(posted, before)
    XCTAssertEqual(order, ["actions", "owner", "enabled", "current", "held", "press"])
  }

  @MainActor func testIncompleteOrStaleEvidenceCannotActivate() {
    for failure in ["missing", "unsupported", "covered", "unknown", "disabled", "stale", "held"] {
      XCTAssertThrowsError(
        try NativeButton.pressOnce(
          actions: {
            if failure == "missing" { return nil }
            return failure == "unsupported" ? [kAXShowMenuAction] : [kAXPressAction]
          },
          ownsPoint: { failure != "covered" },
          enabled: { failure == "unknown" ? nil : failure != "disabled" },
          valid: { failure != "stale" }, held: { failure == "held" },
          perform: {
            XCTFail(failure)
            return true
          }), failure)
    }
  }

  @MainActor func testCancelledDuringValidationCannotActivate() async throws {
    let task = Task { @MainActor in
      XCTAssertThrowsError(
        try NativeButton.pressOnce(
          actions: { [kAXPressAction] }, ownsPoint: { true }, enabled: { true },
          valid: {
            withUnsafeCurrentTask { $0?.cancel() }
            return true
          },
          held: { false },
          perform: {
            XCTFail("Cancelled")
            return true
          })
      ) { XCTAssertTrue($0 is CancellationError) }
    }
    try await task.value
  }

  @MainActor func testUncertainDeliveryStopsAfterOneAttempt() {
    var attempts = 0
    XCTAssertThrowsError(
      try NativeButton.pressOnce(
        actions: { [kAXPressAction] }, ownsPoint: { true }, enabled: { true },
        valid: { true }, held: { false },
        perform: {
          attempts += 1
          return false
        })
    ) { error in
      XCTAssertEqual((error as? Failure)?.message, "Control activation unconfirmed")
    }
    XCTAssertEqual(attempts, 1)
  }

  @MainActor func testOtherRolesBrowserAndWindowControlsStayOnTheirOwnPaths() {
    let element = AXUIElementCreateApplication(getpid())
    for (app, role, action) in [
      ("fixture", "AXLink", nil), (Chrome.bundle, "AXButton", nil),
      ("fixture", "AXButton", "close"),
    ] {
      let target = Surface(app: app, pid: getpid(), id: 1, bounds: .zero)
      let item = Control(
        id: "a", role: role, title: "Title", point: .zero,
        element: element, windowAction: action)
      XCTAssertThrowsError(
        try NativeButton.press(
          item, on: target,
          valid: {
            XCTFail()
            return true
          },
          starting: { XCTFail() }))
    }
  }
}
