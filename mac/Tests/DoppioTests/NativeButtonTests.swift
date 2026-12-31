import AppKit
import XCTest

@testable import Doppio

final class NativeButtonTests: XCTestCase {
  func testSheetOwnerRequiresUniqueSameProcessGeometryAndListedSheet() {
    let rect = CGRect(x: 14, y: 51, width: 550, height: 360)
    let sheet = Surface(
      app: "App", pid: 7, id: 1, bounds: CGRect(x: 31, y: 70, width: 200, height: 120))
    let parent = Surface(app: "App", pid: 7, id: 2, bounds: rect)
    let peer = Surface(app: "App", pid: 7, id: 3, bounds: rect)
    let other = Surface(app: "App", pid: 8, id: 4, bounds: rect)
    func owner(_ all: [Surface]) -> Surface? {
      WindowDirectory.SheetOwner.candidate(sheet: sheet, bounds: rect, windows: all)
    }
    XCTAssertEqual(owner([other, sheet, parent]), parent)
    XCTAssertNil(owner([sheet, other]))
    XCTAssertNil(owner([sheet, parent, peer]))
    XCTAssertNil(owner([parent]))
    XCTAssertNil(owner([sheet]))
    let binding = WindowDirectory.SheetOwner(
      sheet: sheet, parent: parent, element: AXUIElementCreateApplication(getpid()))
    let shrinking = Surface(app: sheet.app, pid: sheet.pid, id: sheet.id, bounds: .zero)
    XCTAssertTrue(binding.canRetire(change: sheet))
    XCTAssertTrue(binding.canRetire(change: shrinking))
    XCTAssertTrue(binding.canRetire(change: parent))
    XCTAssertFalse(binding.canRetire(change: peer))
    XCTAssertFalse(binding.canRetire(change: other))
    XCTAssertNil(binding.destination(change: shrinking, front: parent))
    XCTAssertNil(binding.destination(change: sheet, front: parent))
    XCTAssertNil(binding.destination(change: parent, front: sheet))
    XCTAssertNil(binding.destination(change: parent, front: peer))
    XCTAssertEqual(binding.destination(change: parent, front: parent), parent)
    XCTAssertNil(binding.destination(change: sheet, front: peer))
    XCTAssertNil(binding.destination(change: other, front: parent))
    XCTAssertNil(binding.destination(change: sheet, front: nil))
  }

  func testOnlyForegroundDialogButtonsGetDismissalTime() {
    var item = Control(
      id: "a", role: "AXButton", title: "Continue", point: .zero,
      element: AXUIElementCreateApplication(getpid()))
    XCTAssertEqual(item.pressTimeout(foregroundButton: true), 0.25)
    item.dialog = 4
    XCTAssertEqual(item.pressTimeout(foregroundButton: false), 0.25)
    XCTAssertEqual(item.pressTimeout(foregroundButton: true), 0.5)
    item.windowAction = "close"
    XCTAssertEqual(item.pressTimeout(foregroundButton: true), 0.25)
  }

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
