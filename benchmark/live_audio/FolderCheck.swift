import AppKit

/// Exercise the installed app's actual Finder readback on a private scratch root.
/// This opt-in benchmark accepts no paths and never reads the user's Desktop.
@MainActor enum FolderCheck {
  static func run(_ report: URL) -> Never {
    NSApp.setActivationPolicy(.accessory)
    Task { @MainActor in
      var stage = "access"
      var passed = false
      do {
        guard AXIsProcessTrusted() else { throw Failure("Accessibility unavailable") }
        stage = "prepare"
        try await check { stage = $0 }
        passed = true
      } catch {}
      if let data = try? JSONSerialization.data(withJSONObject: ["passed": passed, "stage": stage])
      {
        try? data.write(to: report, options: .atomic)
      }
      exit(passed ? 0 : 1)
    }
    NSApp.run()
    exit(1)
  }

  private static func check(stage: (String) -> Void) async throws {
    let root = FileManager.default.temporaryDirectory.resolvingSymlinksInPath()
      .appendingPathComponent("Doppio-" + UUID().uuidString, isDirectory: true)
    guard mkdir(root.path, 0o700) == 0 else { throw Failure("Scratch directory unavailable") }
    defer { _ = rmdir(root.path) }
    let fd = try DesktopFolder.directory(root)
    defer { close(fd) }
    let leaf = "Finder-" + UUID().uuidString
    guard
      let creation = DesktopFolder(
        ["op": "create_folder", "target": "desktop", "name": leaf], request: leaf),
      let open = FolderNavigation(
        ["op": "open_folder", "target": "desktop", "selection": "last_created", "name": ""],
        request: leaf)
    else { throw Failure("Invalid request") }
    stage("create")
    let item = try creation.create(in: fd, valid: { true })
    defer {
      if item.matches(root.appendingPathComponent(leaf)) { _ = unlinkat(fd, leaf, AT_REMOVEDIR) }
    }
    stage("identity")
    let selected = try open.resolve(in: root, last: item)
    guard selected == item else { throw Failure("Directory changed") }
    stage("open")
    try await FolderNavigation.show(
      selected, in: root, valid: { true }, started: { stage("readback") })
    stage("verified")
  }
}
