import Foundation

typealias Message = [String: Any]

/// Only the child receives the pipe handles. There is no socket or web server for control.
final class Bridge {
  private let process = Process()
  private let incoming = Pipe()
  private let outgoing = Pipe()
  private let writer = DispatchQueue(label: "doppio.to-agent", qos: .userInitiated)
  private let reader = DispatchQueue(label: "doppio.from-agent", qos: .userInitiated)
  private let quota = DispatchSemaphore(value: 65)
  private var writing = true
  var onMessage: (Message) -> Void = { _ in }
  var onExit: () -> Void = {}
  private let environment: [String: String]

  init(environment: [String: String] = ProcessInfo.processInfo.environment) {
    self.environment = environment
  }

  func replacement() -> Bridge {
    Bridge(environment: environment)
  }

  private lazy var project: URL? = {
    if let override = environment["DOPPIO_ROOT"] {
      return URL(fileURLWithPath: override)
    }
    let parent = Bundle.main.bundleURL.deletingLastPathComponent().deletingLastPathComponent()
    return FileManager.default.fileExists(
      atPath: parent.appendingPathComponent("doppio/__main__.py").path)
      && Bundle.main.bundleURL.deletingLastPathComponent().lastPathComponent == ".build"
      ? parent : nil
  }()

  lazy var root: URL =
    project
    ?? FileManager.default.urls(
      for: .applicationSupportDirectory,
      in: .userDomainMask)[0].appendingPathComponent("Doppio")
  lazy var configURL: URL = {
    if let config = environment["DOPPIO_CONFIG"] {
      return URL(fileURLWithPath: (config as NSString).expandingTildeInPath, relativeTo: root)
    }
    return root.appendingPathComponent(
      project == nil ? "credentials.yaml" : "config/credentials.yaml")
  }()

  // Both the session and the offline settings editor must use the same helper and files.
  private func prepare(_ process: Process, command: String) throws {
    let fm = FileManager.default
    if project == nil {
      try fm.createDirectory(
        at: root, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
      if !fm.fileExists(atPath: configURL.path),
        environment["DOPPIO_CONFIG"] == nil,
        let example = Bundle.main.resourceURL?.appendingPathComponent("credentials.example.yaml")
      {
        try fm.copyItem(at: example, to: configURL)
        try fm.setAttributes([.posixPermissions: 0o600], ofItemAtPath: configURL.path)
      }
    }
    process.currentDirectoryURL = root
    var env = environment
    env["DOPPIO_CONFIG"] = configURL.path
    env.removeValue(forKey: "PYTHONPATH")
    env.removeValue(forKey: "PYTHONHOME")
    let bundled = Bundle.main.bundleURL.appendingPathComponent(
      "Contents/Helpers/doppio-service")
    if fm.isExecutableFile(atPath: bundled.path) {
      process.executableURL = bundled
      process.arguments = [command]
    } else if project != nil {
      process.executableURL = root.appendingPathComponent(".venv/bin/python")
      process.arguments = ["-B", "-m", "doppio", command]
      // Explicitly armed, one launch only. The marker cannot supply a path or service options.
      if command == "serve", env["DOPPIO_METRICS_PATH"] == nil,
        let output = Self.nextMeasurement(in: root)
      {
        env["DOPPIO_METRICS_PATH"] = output.path
      }
    } else {
      throw Failure("Missing bundled service")
    }
    process.environment = env
  }

  func launch(settingsOnly: Bool = false) throws {
    try prepare(process, command: settingsOnly ? "model-settings" : "serve")
    if settingsOnly { process.standardError = FileHandle.nullDevice }
    process.standardInput = outgoing
    process.standardOutput = incoming
    process.terminationHandler = { [weak self] _ in
      DispatchQueue.main.async { self?.onExit() }
    }
    try process.run()
    reader.async { [weak self] in
      guard let self else { return }
      var bytes = Data()
      while true {
        let more = incoming.fileHandleForReading.availableData
        if more.isEmpty { break }
        bytes.append(more)
        while let eol = bytes.firstIndex(of: 10) {
          let line = bytes[..<eol]
          if let value = try? PipeRecord.decode(line) {
            DispatchQueue.main.async { self.onMessage(value) }
          }
          bytes.removeSubrange(...eol)
        }
        if bytes.count > 2_000_000 {
          process.terminate()
          break
        }
      }
    }
  }

  static func nextMeasurement(in root: URL, now: Date = Date()) -> URL? {
    let marker = root.appendingPathComponent(".build/measure-next-start")
    guard
      let values = try? marker.resourceValues(forKeys: [
        .isRegularFileKey, .isSymbolicLinkKey, .contentModificationDateKey, .fileSizeKey,
      ]), values.isRegularFile == true, values.isSymbolicLink != true, values.fileSize == 0,
      let modified = values.contentModificationDate,
      (0..<900).contains(now.timeIntervalSince(modified))
    else { return nil }
    do {
      try FileManager.default.removeItem(at: marker)
    } catch { return nil }
    return root.appendingPathComponent("var/metrics/desktop.jsonl")
  }

  @discardableResult
  func send(_ value: Message, media: Bool = false) -> Bool {
    if media && quota.wait(timeout: .now()) != .success { return false }
    writer.async { [self] in
      defer { if media { quota.signal() } }
      guard writing else { return }
      do {
        let data = try PipeRecord.encode(value)
        try outgoing.fileHandleForWriting.write(contentsOf: data)
      } catch {
        writing = false
        DispatchQueue.main.async { self.onExit() }
      }
    }
    return true
  }

  func stop(waitForCleanup: Bool = false) {
    guard process.isRunning else { return }
    // EOF lets the service close its model pools and detector subprocess.
    // Never let a stuck write prevent local revocation or trap the UI on exit.
    let closed = DispatchSemaphore(value: 0)
    writer.async { [self] in
      writing = false
      try? outgoing.fileHandleForWriting.close()
      closed.signal()
    }
    if closed.wait(timeout: .now() + 0.25) != .success {
      if process.isRunning { process.terminate() }
      return
    }
    if waitForCleanup {
      let until = ProcessInfo.processInfo.systemUptime + 5
      while process.isRunning && ProcessInfo.processInfo.systemUptime < until {
        Thread.sleep(forTimeInterval: 0.025)
      }
      if process.isRunning { process.terminate() }
    }
  }
}

/// A separate pipe pair serves the Models pane. Keep one offline helper for its lifetime
/// so that each field edit doesn't unpack and launch the bundled executable again.
@MainActor final class ModelSettingsClient: ObservableObject {
  private var helper: Bridge?
  private var pending: CheckedContinuation<Message, Error>?
  private var timeout: Task<Void, Never>?

  deinit { helper?.stop() }

  func stop() {
    timeout?.cancel()
    helper?.stop()
    helper = nil
    pending?.resume(throwing: Failure("The model editor stopped. Reopen it to reload the file."))
    pending = nil
  }

  private func complete(_ response: Message) {
    timeout?.cancel()
    if let problem = response["error"] as? String {
      pending?.resume(throwing: Failure(problem))
    } else {
      pending?.resume(returning: response)
    }
    pending = nil
  }

  func request(_ message: Message, using session: Bridge) async throws -> Message {
    guard try PipeRecord.encode(message).count <= 65536 else {
      throw Failure("Model settings are too large.")
    }
    // A dismissed sheet may still have an unanswered read. Don't route its reply to another role.
    if pending != nil { stop() }
    // First launch of a signed one-file helper can include macOS validation
    // and extraction. Keep the ordinary deadline on writes and warm reads.
    let startingRead = helper == nil && message["changes"] == nil
    if helper == nil {
      let process = session.replacement()
      process.onMessage = { [weak self, weak process] value in
        guard let self, self.helper === process else { return }
        self.complete(value)
      }
      process.onExit = { [weak self, weak process] in
        guard let self, self.helper === process else { return }
        self.stop()
      }
      try process.launch(settingsOnly: true)
      helper = process
    }
    return try await withCheckedThrowingContinuation { continuation in
      pending = continuation
      timeout = Task { [weak self] in
        do { try await Task.sleep(for: .seconds(startingRead ? 45 : 15)) } catch { return }
        self?.stop()
      }
      helper?.send(message)
    }
  }
}
