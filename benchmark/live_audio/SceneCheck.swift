import AppKit
import Carbon

/// Only the signed, isolated test app links this harness. It owns the child,
/// accepts no paths or scripts, and binds all input to that child's viewport.
@MainActor enum SceneCheck {
  private static var stage = "access"
  static func run() -> Never {
    NSApp.setActivationPolicy(.accessory)
    Task { @MainActor in
      do {
        try await operate()
        exit(0)
      } catch {
        print("{\"failure\":true,\"stage\":\"\(stage)\"}")
        fflush(stdout)
        exit(1)
      }
    }
    NSApp.run()
    exit(1)
  }

  static func operate() async throws {
    let session = CGSessionCopyCurrentDictionary() as? [String: Any]
    if IsSecureEventInputEnabled() || session?["CGSSessionScreenIsLocked"] as? Bool == true {
      stage = "locked"
      throw Failure("Inactive session")
    }
    let root = FileManager.default.temporaryDirectory.resolvingSymlinksInPath()
      .appendingPathComponent("scene-" + UUID().uuidString)
    guard DesktopAccess.current().complete, mkdir(root.path, 0o700) == 0,
      let script = Bundle.main.url(forResource: "scene-observer", withExtension: "py")
    else { throw Failure("access") }
    let config = NSWorkspace.OpenConfiguration()
    config.createsNewApplicationInstance = true
    config.activates = true
    config.addsToRecentItems = false
    config.environment = ["PATH": "/usr/bin:/bin"]
    for key in [
      "HOME", "TMPDIR", "BLENDER_USER_RESOURCES", "BLENDER_USER_SCRIPTS", "BLENDER_USER_CONFIG",
      "BLENDER_USER_EXTENSIONS",
    ] {
      let dir = root.appendingPathComponent(key)
      try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: false)
      config.environment[key] = dir.path
    }
    config.arguments = [
      "--factory-startup", "--offline-mode", "--disable-autoexec", "-noaudio", "--window-geometry",
      "64", "64", "1152", "768", "--python-exit-code", "8", "--python", script.path, "--",
      root.path, "--native-input",
    ]
    stage = "child"
    let existing = Set(
      NSRunningApplication.runningApplications(
        withBundleIdentifier: "org.blenderfoundation.blender"
      ).map(\.processIdentifier))
    let child = try await NSWorkspace.shared.openApplication(
      at: URL(fileURLWithPath: "/Applications/Blender.app"), configuration: config)
    guard !existing.contains(child.processIdentifier),
      child.bundleIdentifier == "org.blenderfoundation.blender"
    else { throw Failure("No owned instance") }
    let capture = Capture()
    func finish() async {
      capture.stop()
      if !child.isTerminated { child.terminate() }
      // AppKit updates isTerminated on the main run loop. Blocking this
      // actor can leave the scene and Blender's exit autosave behind.
      let deadline = ContinuousClock.now + .seconds(5)
      while !child.isTerminated && ContinuousClock.now < deadline {
        try? await Task.sleep(for: .milliseconds(50))
      }
      if child.isTerminated { try? FileManager.default.removeItem(at: root) }
    }
    do {
      try await observe(child, capture: capture, root: root)
    } catch {
      await finish()
      throw error
    }
    await finish()
  }

  private static func observe(
    _ child: NSRunningApplication, capture: Capture, root: URL
  ) async throws {
    stage = "target"
    try await Task.sleep(for: .milliseconds(1500))
    let issue = Failure("No owned viewport")
    func owned() -> Surface? {
      guard !child.isTerminated, let target = Surface.front(),
        target.pid == child.processIdentifier,
        target.app == "org.blenderfoundation.blender", !IsSecureEventInputEnabled(),
        DesktopAccess.current().complete
      else { return nil }
      return target
    }
    var attempted = false
    for _ in 0..<170 where owned() == nil {
      if child.isTerminated {
        stage = "terminated"
        throw issue
      }
      if !attempted, let app = NSRunningApplication(processIdentifier: child.processIdentifier),
        app.isFinishedLaunching, app.bundleIdentifier == "org.blenderfoundation.blender"
      {
        attempted = app.activate(options: [])
      }
      try await Task.sleep(for: .milliseconds(70))
    }
    guard let target = owned() else {
      if let app = NSRunningApplication(processIdentifier: child.processIdentifier) {
        stage =
          app.bundleIdentifier != "org.blenderfoundation.blender"
          ? "bundle" : (app.isActive ? "window" : "inactive")
      } else {
        stage = "owner"
      }
      throw issue
    }
    var image = Data()
    var counter = 0
    capture.publish = { [weak capture] snap, bytes in
      if snap.surface == target && snap.foreground {
        if !bytes.isEmpty { image = bytes }
        counter += 1
      }
      DispatchQueue.main.async { capture?.ack(snap.seq) }
    }
    stage = "capture"
    capture.start(target)
    let pointer = AgentPointer()
    var viewport = CGRect.zero
    var number = 0
    func valid() -> Bool { owned() == target && !InputEvidence.held }
    while let line = await Task.detached(operation: { readLine() }).value {
      stage = "focus"
      guard line.utf8.count < 3000,
        let d = try JSONSerialization.jsonObject(with: Data(line.utf8)) as? Message,
        let op = d["op"] as? String, valid()
      else { throw issue }
      stage = "input"
      if op == "click" || op == "hover" {
        guard let pt = target.point(d), viewport.contains(pt),
          op == "hover" || d["button"] as? String == "left"
        else { throw issue }
        _ = try pointer.perform(d, on: target, valid: valid)
      } else if op == "key" || op == "keys" || op == "type" {
        let keys: [String]
        if op == "type", let text = d["text"] as? String,
          text.range(of: #"^-?[0-9]{1,5}(?:\.[0-9]{1,4})?$"#, options: .regularExpression) != nil
        {
          keys = text.map { $0 == "-" ? "minus" : $0 == "." ? "period" : String($0) }
        } else if op == "keys" {
          keys = d["keys"] as? [String] ?? []
        } else {
          keys = [d["key"] as? String ?? ""]
        }
        let mods = d["modifiers"] as? [String] ?? []
        guard !keys.isEmpty, keys.count <= 16, mods.isEmpty || (keys == ["d"] && mods == ["shift"])
        else { throw issue }
        if pointer.last == nil {
          _ = try pointer.perform(["op": "hover", "x": 0.38, "y": 0.45], on: target, valid: valid)
          try await Task.sleep(for: .milliseconds(80))
        }
        for key in keys {
          guard valid(),
            [
              "g", "s", "r", "x", "y", "z", "enter", "escape", "tab", "minus", "period", "0", "1",
              "shift+d",
              "2", "3", "4", "5", "6", "7", "8", "9",
            ].contains(key) || (key == "d" && mods == ["shift"])
          else { throw issue }
        }
        if op == "keys" {
          _ = try await WorkspaceInput.sequence(d, on: target, valid: valid, started: {})
        } else {
          for key in keys {
            guard valid(), key != "shift+d" else { throw issue }
            _ = try Input.key(key, mods, target)
            try await Task.sleep(for: .milliseconds(65))
          }
        }
      } else if op != "observe" {
        throw issue
      }
      try await Task.sleep(for: .milliseconds(310))
      number += 1
      let raw = try JSONSerialization.data(
        withJSONObject: ["kind": "observe", "id": number] as Message)
      try raw.write(to: root.appendingPathComponent("input.json"), options: .atomic)
      let result = root.appendingPathComponent("result.json")
      let last = counter
      for _ in 0..<200 {
        if FileManager.default.fileExists(atPath: result.path) && !image.isEmpty && counter > last {
          break
        }
        try await Task.sleep(for: .milliseconds(45))
      }
      stage = !image.isEmpty && counter > last ? "scene" : "image"
      guard
        let entry = try JSONSerialization.jsonObject(with: Data(contentsOf: result)) as? Message,
        let scene = entry["scene"] as? Message, let size = scene["size"] as? [Double],
        let bounds = scene["viewport"] as? [Double], size.count == 2, bounds.count == 4, valid(),
        !image.isEmpty, counter > last
      else { throw issue }
      try FileManager.default.removeItem(at: result)
      let width = target.bounds.width / size[0]
      let height = target.bounds.height / size[1]
      viewport = CGRect(
        x: target.bounds.minX + bounds[0] * width,
        y: target.bounds.maxY - (bounds[1] + bounds[3]) * height, width: bounds[2] * width,
        height: bounds[3] * height
      ).insetBy(dx: 5, dy: 5)
      let output = try JSONSerialization.data(
        withJSONObject: ["scene": scene, "image": image.base64EncodedString()] as Message)
      FileHandle.standardOutput.write(output + Data([10]))
    }
  }
}
