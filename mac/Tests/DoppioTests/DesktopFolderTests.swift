import Foundation
import XCTest

@testable import Doppio

final class DesktopFolderTests: XCTestCase {
  private func folder(_ name: String) throws -> DesktopFolder {
    try XCTUnwrap(
      DesktopFolder(
        ["op": "create_folder", "name": name, "target": "desktop"], request: "New folder " + name))
  }

  private func temporaryDesktop() throws -> URL {
    let url = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: url, withIntermediateDirectories: false)
    addTeardownBlock { try FileManager.default.removeItem(at: url) }
    return url
  }

  private func transfer(_ source: String = "Notes", _ destination: String = "Archive")
    -> FolderTransfer?
  {
    FolderTransfer(
      ["op": "move_folder", "target": "desktop", "name": source, "destination": destination],
      request: "Move " + source + " into " + destination)
  }

  func testOnlyMovesTheSameFolderOnceIntoAnExistingDirectory() throws {
    let root = try temporaryDesktop()
    let fd = try DesktopFolder.directory(root)
    defer { close(fd) }
    let identity = try folder("Notes").create(in: fd) { true }
    try folder("Archive").create(in: fd) { true }
    let transfer = try XCTUnwrap(transfer())
    let proof = try transfer.proof(in: root)
    var count = 0
    XCTAssertThrowsError(
      try transfer.move(in: root, proof: proof, valid: { false }, started: { count += 1 }))
    try transfer.move(in: root, proof: proof, valid: { true }, started: { count += 1 })
    XCTAssertTrue(identity.matches(root.appendingPathComponent("Archive/Notes")))
    XCTAssertFalse(identity.matches(root.appendingPathComponent("Notes")))
    XCTAssertThrowsError(
      try transfer.move(in: root, proof: proof, valid: { true }, started: { count += 1 }))
    XCTAssertEqual(count, 1)
  }

  func testMoveRefusesCollisionReplacedDirectoryAndLinks() throws {
    let root = try temporaryDesktop()
    let fd = try DesktopFolder.directory(root)
    defer { close(fd) }
    let identity = try folder("Notes").create(in: fd) { true }
    try folder("Archive").create(in: fd) { true }
    let manager = FileManager.default
    let dest = root.appendingPathComponent("Archive")
    let op = try XCTUnwrap(transfer())
    let proof = try op.proof(in: root)
    try manager.createDirectory(
      at: dest.appendingPathComponent("Notes"), withIntermediateDirectories: false)
    XCTAssertThrowsError(
      try op.move(in: root, proof: proof, valid: { true }, started: { XCTFail() }))
    try manager.moveItem(at: dest, to: root.appendingPathComponent("old"))
    try folder("Archive").create(in: fd) { true }
    XCTAssertThrowsError(
      try op.move(in: root, proof: proof, valid: { true }, started: { XCTFail() }))
    try manager.createSymbolicLink(
      at: root.appendingPathComponent("Link"), withDestinationURL: dest)
    XCTAssertThrowsError(try XCTUnwrap(transfer("Notes", "Link")).proof(in: root))
    XCTAssertThrowsError(try XCTUnwrap(transfer("Link", "Notes")).proof(in: root))
    XCTAssertTrue(identity.matches(root.appendingPathComponent("Notes")))
    for bad in ["", ".hidden", "Archive/Notes", "Archive", "../Notes", "Notes\u{202E}"] {
      XCTAssertNil(transfer(bad))
    }
  }

  func testCreatesExactlyOneEmptyFolderAndRefusesExistingItems() throws {
    let desktop = try temporaryDesktop()
    let root = try DesktopFolder.directory(desktop)
    defer { close(root) }
    let occupied = desktop.appendingPathComponent("occupied")
    try Data([4, 2]).write(to: occupied)
    let item = try folder("资料 2027")
    try item.create(in: root) { true }
    XCTAssertEqual(
      try FileManager.default.contentsOfDirectory(atPath: desktop.path).sorted(),
      ["occupied", item.name].sorted())
    XCTAssertTrue(
      try FileManager.default.contentsOfDirectory(
        atPath: desktop.appendingPathComponent(item.name).path
      ).isEmpty)
    XCTAssertThrowsError(try item.create(in: root) { true })
    XCTAssertThrowsError(try folder("occupied").create(in: root) { true })
    XCTAssertEqual(try Data(contentsOf: occupied), Data([4, 2]))
  }

  func testDefaultNameCancellationAndSymlinkCollision() throws {
    let desktop = try temporaryDesktop()
    let root = try DesktopFolder.directory(desktop)
    defer { close(root) }
    let item = try folder("")
    XCTAssertFalse(item.name.isEmpty)
    XCTAssertThrowsError(try item.create(in: root) { false })
    XCTAssertTrue(try FileManager.default.contentsOfDirectory(atPath: desktop.path).isEmpty)
    try item.create(in: root) { true }
    let link = desktop.appendingPathComponent("alias")
    try FileManager.default.createSymbolicLink(at: link, withDestinationURL: desktop)
    XCTAssertThrowsError(try DesktopFolder.directory(link))
    XCTAssertThrowsError(try folder("alias").create(in: root) { true })
    XCTAssertEqual(
      try FileManager.default.destinationOfSymbolicLink(atPath: link.path), desktop.path)
    XCTAssertTrue(
      try FileManager.default.contentsOfDirectory(
        atPath: desktop.appendingPathComponent(item.name).path
      ).isEmpty)
  }

  func testRejectsPathsExtraArgumentsAndInventedNames() {
    for name in [
      "..", ".", ".hidden", "/tmp", "a/b", "a:b", "a\\b", " x", "x.", "x\n", "x\u{0}z",
      String(repeating: "a", count: 101),
    ] {
      XCTAssertNil(
        DesktopFolder(
          ["op": "create_folder", "target": "desktop", "name": name], request: "Make " + name))
    }
    let base: Message = ["op": "create_folder", "target": "desktop", "name": "Reports"]
    XCTAssertNil(DesktopFolder(base, request: "Notes"))
    XCTAssertNil(
      DesktopFolder(base.merging(["path": "elsewhere"]) { _, new in new }, request: "Reports"))
    XCTAssertNil(
      DesktopFolder(base.merging(["target": "home"]) { _, new in new }, request: "Reports"))
  }

  func testNavigationUsesIdentityAndUniqueVisibleChild() throws {
    let root = try temporaryDesktop()
    let fd = try DesktopFolder.directory(root)
    defer { close(fd) }
    let identity = try folder("Project").create(in: fd) { true }
    let oldURL = root.appendingPathComponent("Project")
    let request = "Open desktop folder"
    let unique = try XCTUnwrap(
      FolderNavigation(
        ["op": "open_folder", "target": "desktop", "selection": "unique", "name": ""],
        request: request))
    let last = try XCTUnwrap(
      FolderNavigation(
        ["op": "open_folder", "target": "desktop", "selection": "last_created", "name": ""],
        request: request))
    XCTAssertThrowsError(try last.resolve(in: root, last: nil))
    XCTAssertEqual(try unique.resolve(in: root, last: nil), identity)
    try folder("Second").create(in: fd) { true }
    XCTAssertThrowsError(try unique.resolve(in: root, last: nil))
    XCTAssertEqual(try last.resolve(in: root, last: identity), identity)
    let moved = root.appendingPathComponent("Moved")
    try FileManager.default.moveItem(at: oldURL, to: moved)
    try FileManager.default.createSymbolicLink(at: oldURL, withDestinationURL: moved)
    XCTAssertThrowsError(try last.resolve(in: root, last: identity))
    try FileManager.default.removeItem(at: oldURL)
    try folder("Project").create(in: fd) { true }
    XCTAssertFalse(identity.matches(oldURL))
    XCTAssertThrowsError(try last.resolve(in: root, last: identity))
  }

  func testNavigationRejectsInventedLeavesAndPaths() {
    for name in ["../Files", ".hidden", "Elsewhere", ""] {
      XCTAssertNil(
        FolderNavigation(
          ["op": "open_folder", "target": "desktop", "selection": "named", "name": name],
          request: "Open folder"))
    }
  }
}

extension DesktopFolderTests {
  func testFinderRequiresOneNewFocusedWindowWhenDocumentUnavailable() {
    XCTAssertTrue(FolderNavigation.isNewFocus(before: [], after: [3], focused: 3))
    XCTAssertTrue(FolderNavigation.isNewFocus(before: [1, 2], after: [2, 3, 1], focused: 3))
    XCTAssertFalse(FolderNavigation.isNewFocus(before: [1], after: [1, 2], focused: 1))
    XCTAssertFalse(FolderNavigation.isNewFocus(before: [1], after: [1], focused: 1))
    XCTAssertFalse(FolderNavigation.isNewFocus(before: [1], after: [1, 2, 3], focused: 2))
    XCTAssertFalse(FolderNavigation.isNewFocus(before: [1], after: [2, 3], focused: 2))
    XCTAssertFalse(FolderNavigation.isNewFocus(before: [], after: [1], focused: 2))
  }
}
