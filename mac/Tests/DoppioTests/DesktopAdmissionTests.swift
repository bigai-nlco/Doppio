import AppKit
import XCTest

@testable import Doppio

/// Reach the real proposal filter without access to a display or a user's Desktop.
private final class AdmissionCapture: Capture {
  var front: Surface?
  override var desktopDisplay: CGDirectDisplayID? { nil }
  override func initialSurface() -> Surface? { front }
}

final class DesktopAdmissionTests: XCTestCase {
  @MainActor func testNativeReadbackRetiresInputAndRejectsLateCompletion() throws {
    let capture = AdmissionCapture()
    let workspace = try XCTUnwrap(
      Surface.desktopScope(app: nil, pid: nil, rows: [], companion: 31))
    capture.front = workspace
    capture.start(workspace)
    defer { capture.stop() }
    XCTAssertTrue(capture.canSubmit())
    let previous = try capture.beginReadback(to: "com.apple.finder")
    XCTAssertNil(capture.current)
    XCTAssertFalse(capture.canSubmit())
    XCTAssertThrowsError(try capture.beginReadback(to: "com.apple.finder"))
    capture.stop()
    XCTAssertFalse(capture.awaitingReadback)
    capture.start(workspace)
    let next = try capture.beginReadback(to: "com.apple.finder")
    capture.finishReadback(previous)
    XCTAssertTrue(capture.awaitingReadback)
    capture.finishReadback(next)
    XCTAssertFalse(capture.awaitingReadback)
    XCTAssertFalse(capture.canSubmit())
  }

  @MainActor private func check(_ action: Message, requested: String, admitted: Bool) throws {
    let workspace = try XCTUnwrap(
      Surface.desktopScope(app: nil, pid: nil, rows: [], companion: 31))
    let finder = try XCTUnwrap(
      Surface.clearDesktop(app: "com.apple.finder", pid: 21, rows: [], companion: 31))
    for surface in [workspace, finder] {
      let capture = AdmissionCapture()
      capture.front = surface
      capture.start(surface)
      defer { capture.stop() }
      let frame = try XCTUnwrap(capture.current)
      let gate = Gate(capture)
      gate.committedRequest = { requested }
      var reachedAuthority = false
      gate.permitted = {
        reachedAuthority = true
        return false
      }
      var receipts: [InputReceipt] = []
      gate.onReceipt = { receipts.append($0) }
      gate.onReview = { _ in XCTFail("A test request must never reach review") }
      gate.propose([
        "id": "admission", "seq": frame.seq, "window": surface.identity, "routine": true,
        "action": action,
      ])
      XCTAssertEqual(receipts.count, 1)
      let receipt = try XCTUnwrap(receipts.first)
      XCTAssertNil(receipt.postedAtNS)
      XCTAssertNotEqual(receipt.result, "ok")
      XCTAssertEqual(reachedAuthority, admitted, "\(surface.identity) · \(receipt.result)")
      XCTAssertFalse(gate.takeover)
    }
  }

  @MainActor func testCreationAndInvalidNavigationControls() throws {
    try check(
      ["op": "create_folder", "target": "desktop", "name": "Orchid"],
      requested: "Make Orchid", admitted: true)
    for name in ["../Orchid", "Undeclared"] {
      try check(
        ["op": "open_folder", "target": "desktop", "selection": "named", "name": name],
        requested: "Open Orchid", admitted: false)
    }
  }

  func testExistingDocumentCannotBeReplacedOrEnteredAsADirectory() throws {
    let files = FileManager.default
    let root = files.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try files.createDirectory(at: root, withIntermediateDirectories: false)
    defer { try? files.removeItem(at: root) }
    let name = "Index.txt"
    let item = root.appendingPathComponent(name)
    let content = Data("unchanged".utf8)
    try content.write(to: item, options: .withoutOverwriting)
    let fd = try DesktopFolder.directory(root)
    defer { close(fd) }
    let creation = try XCTUnwrap(
      DesktopFolder(
        ["op": "create_folder", "target": "desktop", "name": name], request: "Create " + name))
    XCTAssertThrowsError(try creation.create(in: fd) { true })
    for (kind, leaf) in [("named", name), ("unique", "")] {
      let lookup = try XCTUnwrap(
        FolderNavigation(
          ["op": "open_folder", "target": "desktop", "selection": kind, "name": leaf],
          request: "Open " + name))
      XCTAssertThrowsError(try lookup.resolve(in: root, last: nil))
    }
    XCTAssertEqual(try files.contentsOfDirectory(atPath: root.path), [name])
    XCTAssertEqual(try Data(contentsOf: item), content)
  }

  @MainActor func testReviewedFolderNavigationReachesAuthority() throws {
    for (selection, name) in [("named", "Orchid"), ("last_created", ""), ("unique", "")] {
      let action: Message = [
        "op": "open_folder", "target": "desktop", "selection": selection, "name": name,
      ]
      let request = name.isEmpty ? "Open that desktop folder" : "Open \(name)"
      XCTAssertNotNil(FolderNavigation(action, request: request))
      try check(action, requested: request, admitted: true)
    }
  }
}
