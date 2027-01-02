import AppKit

/// On-demand check for the signed Live build. Restrict all selection, capture
/// and geometry changes to two new child processes with disposable profiles.
@MainActor enum WindowCheck {
  static func run(_ report: URL) -> Never {
    NSApp.setActivationPolicy(.accessory)
    Task { @MainActor in
      var stages = [String]()
      var passed = false
      do {
        try await check { stages.append($0) }
        passed = true
      } catch let issue as WindowIssue {
        stages.append(issue.rawValue)
      } catch {}
      let result: Message = ["passed": passed, "stages": stages]
      if let data = try? JSONSerialization.data(withJSONObject: result) {
        try? data.write(to: report, options: .atomic)
      }
      exit(passed ? 0 : 1)
    }
    NSApp.run()
    exit(1)
  }

  private static func check(_ record: (String) -> Void) async throws {
    guard DesktopAccess.current().complete else { throw WindowIssue.accessibility }
    let root = FileManager.default.temporaryDirectory.resolvingSymlinksInPath()
      .appendingPathComponent("Doppio-Workspace-" + UUID().uuidString, isDirectory: true)
    guard mkdir(root.path, 0o700) == 0 else { throw Failure("Scratch unavailable") }
    let browser = Process()
    let editor = Process()
    let children = [browser, editor]
    defer {
      for child in children where child.isRunning { child.terminate() }
      for _ in 0..<35 where children.contains(where: { $0.isRunning }) {
        usleep(50_000)
      }
      if !children.contains(where: { $0.isRunning }) {
        try? FileManager.default.removeItem(at: root)
      }
    }
    func start(_ child: Process, _ path: String, _ args: [String]) throws {
      child.executableURL = URL(fileURLWithPath: path)
      child.arguments = args
      child.environment = [
        "HOME": root.path, "TMPDIR": root.path, "BLENDER_USER_CONFIG": root.path,
        "BLENDER_USER_RESOURCES": root.path, "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
      ]
      child.currentDirectoryURL = root
      child.standardOutput = FileHandle.nullDevice
      child.standardError = FileHandle.nullDevice
      try child.run()
    }
    func awaitCondition(_ predicate: () -> Bool) async throws {
      for _ in 0..<100 {
        if predicate() { return }
        try await Task.sleep(for: .milliseconds(60))
      }
      throw Failure("Evidence unavailable")
    }
    func childWindow(_ child: Process) -> Surface? {
      guard child.isRunning else { return nil }
      let candidates = WindowDirectory.list().filter { $0.pid == child.processIdentifier }
      return candidates.count == 1 ? candidates.first : nil
    }
    record("start_editor")
    try start(
      editor, "/Applications/Blender.app/Contents/MacOS/Blender",
      [
        "--factory-startup", "--offline-mode", "--disable-autoexec", "-noaudio",
        "--window-geometry", "25", "70", "820", "640",
      ])
    try await awaitCondition { childWindow(editor) != nil }
    try await Task.sleep(for: .milliseconds(850))
    record("start_browser")
    try start(
      browser, "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
      [
        "--no-first-run", "--no-default-browser-check", "--disable-sync", "--disable-extensions",
        "--disable-background-networking", "--disable-component-update",
        "--user-data-dir=" + root.appendingPathComponent("browser").path, "--new-window",
        "about:blank",
      ])
    try await awaitCondition { childWindow(browser) != nil }
    record("browser_indexed")
    guard let owner = NSRunningApplication(processIdentifier: browser.processIdentifier),
      browser.isRunning, owner.bundleIdentifier == "com.google.Chrome"
    else { throw WindowIssue.candidate }
    if !owner.isActive {
      guard owner.activate(options: []) else { throw WindowIssue.activation }
    }
    try await awaitCondition { Surface.front()?.pid == browser.processIdentifier }
    record("browser_active")
    try await Task.sleep(for: .milliseconds(650))
    guard let front = childWindow(browser), let other = childWindow(editor),
      Surface.front() == front
    else { throw WindowIssue.origin }
    record("place")
    var placed = false
    do {
      try await WindowPlacement.run("right", on: front, valid: { browser.isRunning }, started: {})
      placed = true
    } catch {
      switch (error as? Failure)?.message {
      case "Window resize unconfirmed": record("resize_unknown")
      case "Window move unconfirmed": record("move_unknown")
      case "Window size mismatch": record("size_mismatch")
      case "Window position mismatch": record("origin_mismatch")
      case "Review authority changed": record("placement_revoked")
      default: record("placement_failed")
      }
      // Record the failed placement. The separate capture test starts with
      // a new lease only if it is still the same owned temporary browser.
      try await Task.sleep(for: .milliseconds(350))
    }
    guard let source = childWindow(browser), Surface.front() == source, source.id == front.id else {
      throw WindowIssue.foreground
    }
    if placed { record("placed") }
    let capture = Capture()
    defer { capture.stop() }
    var last: Snapshot?
    capture.publish = { [weak capture] snap, pixels in
      if pixels.count > 100 && (snap.surface == source || snap.surface == other) { last = snap }
      DispatchQueue.main.async { capture?.ack(snap.seq) }
    }
    capture.start(source)
    try await awaitCondition {
      last?.surface == source
        && capture.published?.windows.contains(where: { $0.key == WindowDirectory.key(other) })
          == true
    }
    record("source_image")
    func select(_ target: Surface, _ present: Bool) async throws {
      guard let snapshot = capture.published, childWindow(browser) == source,
        childWindow(editor) == other
      else { throw WindowIssue.candidate }
      last = nil
      try await capture.select(
        key: WindowDirectory.key(target), present: present, from: snapshot,
        stage: { record($0.rawValue) }
      ) {
        editor.isRunning && browser.isRunning
      }
      try await awaitCondition {
        last?.surface == target && last?.foreground == present && (last?.seq ?? 0) > snapshot.seq
          && Surface.front() == other
      }
    }
    try await select(other, true)
    record("destination_image")
    try await select(source, false)
    record("background_image")
    try await select(other, true)
    record("destination_rebound")
    guard placed else { throw Failure("Placement did not pass") }
  }
}
