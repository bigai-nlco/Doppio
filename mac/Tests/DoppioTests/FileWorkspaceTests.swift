import AppKit
import XCTest

@testable import Doppio

final class FileWorkspaceTests: XCTestCase {
  private let fm = FileManager.default
  private var root: URL!
  private var store: FileWorkspace!
  private var current: URL { root.appendingPathComponent("Current") }
  private var bin: URL { root.appendingPathComponent("Trash") }

  override func setUpWithError() throws {
    root = fm.temporaryDirectory.resolvingSymlinksInPath().appendingPathComponent(
      "workspace-" + UUID().uuidString)
    store = FileWorkspace()
    try fm.createDirectory(at: current, withIntermediateDirectories: true)
  }
  override func tearDownWithError() throws { if let root { try fm.removeItem(at: root) } }
  private func command(
    _ verb: String, _ name: String, _ kind: String = "file", _ args: [String: String] = [:],
    request: String? = nil
  ) throws -> FileCommand {
    let data = ["op": "file", "verb": verb, "name": name, "base": "desktop", "kind": kind].merging(
      args
    ) { _, new in new }
    return try FileCommand(data, request: request ?? data.values.joined(separator: " "))
  }
  @discardableResult private func apply(_ c: FileCommand, valid: () -> Bool = { true }) throws
    -> URL
  {
    try store.apply(c, desktop: root, current: current, trash: bin, valid: valid)
  }
  func testOneGestureOnlyAndNoCommandModifiers() {
    XCTAssertTrue(WorkspaceInput.gestureKeys(["shift+a", "x", "2", "enter"]))
    for keys in [
      ["a", "shift+x"], ["cmd+s", "enter"], ["q", "enter", "n"], ["s", "3\n"],
      ["shift+ctrl+x", "x"],
    ] {
      XCTAssertFalse(WorkspaceInput.gestureKeys(keys))
    }
  }

  func testScopedAliasesAndNearMisses() {
    let app = InstalledApplication(
      name: "Mountain River Studio", bundle: "net.example.MRStudio",
      url: URL(fileURLWithPath: "/fixture"), key: "app_0101010101010101")
    XCTAssertTrue(app.matches("启动 ＭＲ Studio"))
    XCTAssertFalse(app.matches("Start MRStudioNext"))
    XCTAssertFalse(app.matches("Start Studio"))
  }
  func testCreateReopenAppendRenameCopyMoveTrashRestore() throws {
    let file = try apply(
      command("create", "sonata.md", "file", ["text": "blue\n", "base": "current"]))
    XCTAssertEqual(file.deletingLastPathComponent().path, current.path)
    try apply(command("append", "sonata.md", "file", ["text": "green", "base": "current"]))
    let changed = try apply(
      command("rename", "sonata.md", "file", ["new_name": "morning.md", "base": "current"]))
    XCTAssertFalse(fm.fileExists(atPath: file.path))
    XCTAssertEqual(try String(contentsOf: changed, encoding: .utf8), "blue\ngreen")
    let opened = try apply(command("open", "morning.md", "file", ["base": "current"]))
    XCTAssertEqual(opened, changed)
    try apply(command("copy", "morning.md", "file", ["base": "current", "new_name": "second.md"]))
    let copied = current.appendingPathComponent("second.md")
    let original = try copied.resourceValues(forKeys: [.fileResourceIdentifierKey])
      .fileResourceIdentifier!
    let trashed = try apply(command("trash", "second.md", "file", ["base": "current"]))
    XCTAssertFalse(fm.fileExists(atPath: copied.path))
    XCTAssertEqual(try String(contentsOf: trashed, encoding: .utf8), "blue\ngreen")
    let restored = try apply(command("restore", "second.md", "file", ["base": "current"]))
    let restoredID = try restored.resourceValues(forKeys: [.fileResourceIdentifierKey])
      .fileResourceIdentifier!
    XCTAssertTrue(original.isEqual(restoredID))
    let moved = try apply(
      command(
        "move", "second.md", "file",
        ["parent": "Current", "destination": "Current", "new_name": "last.md"]))
    XCTAssertFalse(fm.fileExists(atPath: copied.path))
    XCTAssertEqual(try String(contentsOf: moved, encoding: .utf8), "blue\ngreen")
  }
  func testImplicitSourceRequiresSameLiveIdentityAndExplicitDestination() throws {
    let create = try command("create", "private.txt")
    let path = try apply(create)
    let request = "rename it to saved.txt"
    let data = [
      "op": "file", "verb": "rename", "name": "private.txt", "base": "desktop", "kind": "file",
      "new_name": "saved.txt",
    ]
    XCTAssertThrowsError(try store.command(data, request: request))
    try store.remember(path, after: create)
    XCTAssertThrowsError(try store.command(data, request: "rename it"))
    let next = try store.command(data, request: request)
    let moved = try apply(next)
    XCTAssertEqual(moved.lastPathComponent, "saved.txt")
    try store.remember(moved, after: next)
    let follow = try store.command(
      ["op": "file", "verb": "open", "name": "saved.txt", "base": "desktop", "kind": "file"],
      request: "open it")
    try fm.moveItem(at: moved, to: path)
    try Data().write(to: moved)
    XCTAssertThrowsError(try apply(follow))
    try store.remember(moved, after: next)
    store.reset()
    XCTAssertThrowsError(try apply(follow))
  }
  func testNoEscapeNoAliasNoOverwriteAndNoUnrequestedNames() throws {
    for leaf in ["..", "~", ".profile", "bad\\child", "new/item", "a:b", "name.app", "bad\nname"] {
      XCTAssertThrowsError(try command("create", leaf))
    }
    XCTAssertThrowsError(try command("create", "Injected", request: "create another name"))
    let file = try apply(command("create", "draft.txt", "file", ["text": "untouched"]))
    XCTAssertThrowsError(try apply(command("create", "draft.txt", "file", ["text": "overwrite"])))
    XCTAssertThrowsError(try apply(command("open", "draft.txt", "folder")))
    let link = root.appendingPathComponent("Alias")
    try fm.createSymbolicLink(at: link, withDestinationURL: current)
    XCTAssertThrowsError(try apply(command("create", "escaped.txt", "file", ["parent": "Alias"])))
    XCTAssertFalse(fm.fileExists(atPath: current.appendingPathComponent("escaped.txt").path))
    XCTAssertEqual(try String(contentsOf: file, encoding: .utf8), "untouched")
    XCTAssertThrowsError(
      try apply(
        command("append", "draft.txt", "file", ["text": "not authorized"]), valid: { false }))
  }
  func testWrongSourceOrRevocationCannotMove() throws {
    let src = try apply(command("create", "Note", "folder"))
    try Data("hello".utf8).write(to: src.appendingPathComponent("child"))
    let dst = try apply(command("copy", "Note", "folder", ["destination": "Current"]))
    XCTAssertTrue(fm.contentsEqual(atPath: src.path, andPath: dst.path))
    XCTAssertThrowsError(try apply(command("move", "Note", "folder", ["destination": "Current"])))
    var checks = 0
    XCTAssertThrowsError(
      try apply(
        command("rename", "Note", "folder", ["new_name": "Changed"]),
        valid: {
          checks += 1
          return checks < 2
        }))
    XCTAssertTrue(fm.fileExists(atPath: src.path))
    XCTAssertFalse(fm.fileExists(atPath: root.appendingPathComponent("Changed").path))
  }
  func testReplacementCannotBeRestoredOrClobberNewItem() throws {
    try apply(command("create", "draft"))
    let trashed = try apply(command("trash", "draft"))
    let replacement = try apply(command("create", "draft", "file", ["text": "new"]))
    XCTAssertThrowsError(try apply(command("restore", "draft")))
    XCTAssertTrue(fm.fileExists(atPath: trashed.path))
    XCTAssertEqual(try String(contentsOf: replacement, encoding: .utf8), "new")
    try fm.moveItem(at: replacement, to: root.appendingPathComponent("other"))
    try fm.moveItem(at: trashed, to: root.appendingPathComponent("original"))
    try Data("different".utf8).write(to: trashed)
    XCTAssertThrowsError(try apply(command("restore", "draft")))
  }
  func testUnnamedCreationDoesNotOverwrite() throws {
    let first = try apply(command("create", "", "folder"))
    let second = try apply(command("create", "", "folder"))
    XCTAssertNotEqual(first, second)
  }
  func testGeneratedDocumentReopens() throws {
    let result = try apply(command("create", "Orchid.docx", "file", ["text": "Early light"]))
    let data = try Data(contentsOf: result)
    XCTAssertEqual(Array(data.prefix(2)), [80, 75])
    let reopened = try NSAttributedString(
      data: data, options: [.documentType: NSAttributedString.DocumentType.officeOpenXML],
      documentAttributes: nil)
    XCTAssertTrue(reopened.string.contains("Early light"))
  }
}
