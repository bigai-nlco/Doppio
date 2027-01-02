import AppKit
import CryptoKit

/// Script programs are app resources. No model text is interpreted as AppleScript or JavaScript.
@MainActor final class Adapters {
  private static let apps = [
    "calculator": "com.apple.calculator", "dictionary": "com.apple.Dictionary",
    "freeform": "com.apple.freeform", "gimp": "org.gimp.gimp",
    "photos": "com.apple.Photos", "books": "com.apple.iBooks", "stickies": "com.apple.Stickies",
    "finder": "com.apple.finder", "quicktime": "com.apple.QuickTimePlayerX",
    "photobooth": "com.apple.PhotoBooth", "illustrator": "com.adobe.illustrator",
    "premiere": "com.adobe.PremierePro", "chrome": "com.google.Chrome",
    "notes": "com.apple.Notes", "textedit": "com.apple.TextEdit", "preview": "com.apple.Preview",
    "pages": "com.apple.iWork.Pages", "numbers": "com.apple.iWork.Numbers",
    "keynote": "com.apple.iWork.Keynote", "calendar": "com.apple.iCal",
    "reminders": "com.apple.reminders",
    "mail": "com.apple.mail", "maps": "com.apple.Maps", "music": "com.apple.Music",
    "safari": "com.apple.Safari", "gmail": Chrome.bundle,
    "excalidraw": Chrome.bundle,
  ]
  private static var localApps = [String: InstalledApplication]()

  static func refreshApplications() -> [Message] {
    let installed = InstalledApplication.discover(
      excluding: Set(apps.values).union(["com.adobe.PremierePro.27"]))
    localApps = Dictionary(uniqueKeysWithValues: installed.map { ($0.key, $0) })
    return installed.map(\.descriptor)
  }

  private var clockID: String?

  /// Resolve only known identifiers. Launch Services can return an alias, so
  /// verify the bundle before offering it or binding capture to its process.
  static func installed(
    _ key: String,
    locate: (String) -> URL? = { NSWorkspace.shared.urlForApplication(withBundleIdentifier: $0) },
    identify: (URL) -> String? = { Bundle(url: $0)?.bundleIdentifier }
  ) -> (id: String, url: URL)? {
    guard let original = apps[key] else { return nil }
    let candidates = key == "premiere" ? ["com.adobe.PremierePro.27", original] : [original]
    for id in candidates {
      if let url = locate(id), identify(url) == id {
        return (id, url)
      }
    }
    return nil
  }

  static var availableApps: [String] {
    apps.keys.filter { installed($0) != nil }.sorted()
  }

  /// An empty Finder desktop has no input target. Only the same fixed launch
  /// registry and encoded public search accepted by the adapters are valid.
  static func allowsDesktopLaunch(_ action: Message) -> Bool {
    switch action["op"] as? String {
    case "open":
      guard action.count == 2, let key = action["target"] as? String else { return false }
      return apps[key] != nil || localApps[key] != nil
    case "search": return (try? Chrome.search(action)) != nil
    default: return false
    }
  }

  /// Only registered services resolve to a page. Ordinary apps launch without a URL.
  static func launchPage(_ key: String) throws -> URL? {
    switch key {
    case "gmail": return Chrome.mail
    case "excalidraw": return URL(string: "https://excalidraw.com/")!
    default: return nil
    }
  }

  /// Only plain, registered applications may launch without a source editor.
  /// Page navigation and assisted operations keep their normal review path.
  static func standaloneLaunch(_ action: Message) -> String? {
    guard action["op"] as? String == "open", allowsDesktopLaunch(action),
      let key = action["target"] as? String, key != "photobooth"
    else { return nil }
    do { return try launchPage(key) == nil ? key : nil } catch { return nil }
  }

  func open(_ key: String, capture: Capture, request: String = "", recheck: () throws -> Void = {})
    throws
  {
    let target: (id: String, url: URL)
    if let local = Self.localApps[key] {
      guard local.matches(request), InstalledApplication.read(local.url) == local,
        NSWorkspace.shared.urlForApplication(withBundleIdentifier: local.bundle)?
          .standardizedFileURL.path == local.url.path
      else { throw Failure("Application identity changed") }
      target = (local.bundle, local.url)
    } else if let registered = Self.installed(key) {
      target = registered
    } else {
      throw Failure("Install the selected application first")
    }
    let page = try Self.launchPage(key)
    try recheck()
    try capture.expect(target.id, page: page)
    if let page {
      NSWorkspace.shared.open(
        [page], withApplicationAt: target.url, configuration: NSWorkspace.OpenConfiguration())
    } else {
      let config = NSWorkspace.OpenConfiguration()
      config.activates = true
      NSWorkspace.shared.openApplication(
        at: target.url, configuration: config,
        completionHandler: capture.activationHandler(for: target.id))
    }
  }

  private func resource(_ name: String) throws -> String {
    guard let root = Bundle.main.resourceURL else { throw Failure("No resources") }
    return try String(contentsOf: root.appendingPathComponent(name), encoding: .utf8)
  }

  private func script(_ body: String, _ target: Surface) async throws -> String {
    // Running the bridge in its own process keeps stop and audio responsive.
    try Task.checkCancellation()
    guard Surface.front() == target else { throw Failure("Window changed") }
    let child = Process()
    let input = Pipe()
    let output = Pipe()
    child.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
    child.arguments = ["-"]
    child.standardInput = input
    child.standardOutput = output
    child.standardError = FileHandle.nullDevice
    try child.run()
    let program = Data("with timeout of 8 seconds\n\(body)\nend timeout\n".utf8)
    return try await withTaskCancellationHandler {
      let result = try await Task.detached(priority: .userInitiated) {
        try input.fileHandleForWriting.write(contentsOf: program)
        try input.fileHandleForWriting.close()
        let data = output.fileHandleForReading.readDataToEndOfFile()
        child.waitUntilExit()
        guard child.terminationStatus == 0 else {
          throw Failure("Check Automation permission and active document")
        }
        return String(decoding: data, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
      }.value
      try Task.checkCancellation()
      guard !result.hasPrefix("ERROR") else { throw Failure(String(result.prefix(120))) }
      return result
    } onCancel: {
      if child.isRunning { child.terminate() }
    }
  }

  private func quoted(_ source: String) -> String {
    "\""
      + source.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(
        of: "\"", with: "\\\"") + "\""
  }

  private func chrome(_ target: Surface, _ payload: Message) async throws -> String {
    guard target.app == Self.apps["chrome"] else {
      throw Failure("Use Chrome for assisted web edits")
    }
    let data = try JSONSerialization.data(withJSONObject: payload).base64EncodedString()
    let js = try resource("editor.js").replacingOccurrences(of: "__DOPPIO_PAYLOAD__", with: data)
    let result = try await script(
      """
      tell application id "com.google.Chrome"
        if not frontmost then error
        return execute active tab of front window javascript \(quoted(js))
      end tell
      """, target)
    guard !result.isEmpty, result != "missing value" else { throw Failure("No editor response") }
    return result
  }

  func preview(_ target: Surface) async throws -> String {
    let binding = try await chrome(target, ["op": "preview"])
    guard binding.utf8.count < 60000,
      (try? JSONSerialization.jsonObject(with: Data(binding.utf8)) as? Message)?["draft"] != nil
    else { throw Failure("No bounded draft preview") }
    return binding
  }

  private func fenceSend(_ binding: String) throws {
    guard let draft = try JSONSerialization.jsonObject(with: Data(binding.utf8)) as? Message,
      let id = draft["draft"] as? String, let sender = draft["sender"] as? String
    else {
      throw Failure("Unknown mail identity")
    }
    let dir = try FileManager.default.url(
      for: .applicationSupportDirectory, in: .userDomainMask,
      appropriateFor: nil, create: true
    ).appendingPathComponent("Doppio/Unresolved")
    try FileManager.default.createDirectory(
      at: dir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
    let digest = SHA256.hash(data: Data((sender + "\n" + id).utf8)).map {
      String(format: "%02x", $0)
    }.joined()
    let url = dir.appendingPathComponent(digest)
    do { try Data("send pending\n".utf8).write(to: url, options: .withoutOverwriting) } catch {
      throw Failure("Unresolved send. Inspect Sent before reconciliation.")
    }
  }

  func execute(_ review: Review) async throws -> String {
    let target = review.frame.surface
    let data = review.action
    switch review.op {
    case "compose", "send":
      guard !review.binding.isEmpty else { throw Failure("Incomplete draft") }
      if review.op == "send" { try fenceSend(review.binding) }
      var payload = data
      payload["expected"] = review.binding
      return try await chrome(target, payload)
    case "video", "sample":
      guard target.app == Self.apps["quicktime"], let t = data["seconds"] as? Double,
        t.isFinite, t >= 0, t <= 86400
      else { throw Failure("Select QuickTime Player") }
      let player = try await QuickTimeTransport.open(target)
      guard review.movie == player.movie, ProcessInfo.processInfo.systemUptime < review.expires
      else { throw Failure("Movie changed or request expired") }
      return try await player.seek(t, play: review.op == "video" && data["play"] as? Bool == true)
    case "clock":
      let create = data["create"] as? Bool == true
      guard create || clockID != nil else { throw Failure("No owned clock document") }
      let id = create ? UUID().uuidString : clockID!
      let size = max(300, min(1600, data["size"] as? Int ?? 800))
      let railway = data["style"] as? String == "railway"
      let result = try await illustrator(target, id, create ? "create" : "style", size, railway)
      clockID = id
      return result
    default: throw Failure("Unknown editor command")
    }
  }

  private func illustrator(
    _ target: Surface, _ id: String, _ operation: String, _ size: Int, _ rail: Bool
  ) async throws -> String {
    guard target.app == Self.apps["illustrator"] else { throw Failure("Select Illustrator") }
    let js = try resource("clock.jsx")
      .replacingOccurrences(of: "__ID__", with: id)
      .replacingOccurrences(of: "__MODE__", with: operation)
      .replacingOccurrences(of: "__SIZE__", with: String(size))
      .replacingOccurrences(of: "__RAIL__", with: rail ? "true" : "false")
    return try await script(
      """
      tell application id "com.adobe.illustrator"
        if not frontmost then error
        return do javascript \(quoted(js))
      end tell
      """, target)
  }

  func tick(_ target: Surface) async throws {
    guard let id = clockID else { throw Failure("Clock lost") }
    _ = try await illustrator(target, id, "tick", 0, false)
  }
}
