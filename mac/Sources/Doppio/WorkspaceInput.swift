import AppKit
import Carbon
import UniformTypeIdentifiers

/// Resolve objects only behind the foreground fence. Never expose native paths to policy.
@MainActor enum WorkspaceInput {
  static func location(_ surface: Surface) -> URL? {
    guard let window = WindowDirectory.axWindow(surface),
      let value = Accessibility.attribute(window, kAXDocumentAttribute),
      let url = (value as? URL) ?? (value as? String).flatMap(URL.init(string:)),
      url.isFileURL, url.host == nil || url.host == "" || url.host == "localhost"
    else { return nil }
    return url.standardizedFileURL
  }

  static func show(_ url: URL, folder: Bool, valid: () -> Bool) async throws {
    let identity = try url.resourceValues(forKeys: [.fileResourceIdentifierKey])
      .fileResourceIdentifier
    guard let identity, valid() else { throw FileIssue.denied }
    if folder {
      guard NSWorkspace.shared.selectFile(nil, inFileViewerRootedAtPath: url.path) else {
        throw FileIssue.unconfirmed
      }
    } else {
      // Avoid running an executable, a workflow, or a document's arbitrary URL handler.
      let type = try url.resourceValues(forKeys: [.contentTypeKey]).contentType
      guard let type,
        type.conforms(to: .text) || type.conforms(to: .image) || type.conforms(to: .pdf)
          || ["docx", "rtf", "odt"].contains(url.pathExtension.lowercased())
      else { throw FileIssue.denied }
      let viewer =
        type.conforms(to: .image) || type.conforms(to: .pdf)
        ? "com.apple.Preview" : "com.apple.TextEdit"
      guard let application = NSWorkspace.shared.urlForApplication(withBundleIdentifier: viewer),
        application.path.hasPrefix("/System/Applications/"), valid()
      else { throw FileIssue.denied }
      _ = try await NSWorkspace.shared.open(
        [url], withApplicationAt: application, configuration: NSWorkspace.OpenConfiguration())
    }
    for _ in 0..<50 {
      try Task.checkCancellation()
      if let front = Surface.front(), let shown = location(front), shown.path == url.path,
        let file = try? shown.resourceValues(forKeys: [.fileResourceIdentifierKey])
          .fileResourceIdentifier,
        identity.isEqual(file)
      {
        return
      }
      try await Task.sleep(for: .milliseconds(60))
    }
    throw FileIssue.unconfirmed
  }

  // Only browser chrome, never page-provided AX tabs, can confer tab identity.
  static func tabs(_ target: Surface) -> ([AXUIElement], Int)? {
    guard let window = WindowDirectory.axWindow(target) else { return nil }
    var pending = [window]
    let limit = ProcessInfo.processInfo.systemUptime + 0.3
    for _ in 0..<100 {
      guard let node = pending.popLast(), ProcessInfo.processInfo.systemUptime < limit else {
        return nil
      }
      AXUIElementSetMessagingTimeout(node, 0.03)
      let role = Accessibility.attribute(node, kAXRoleAttribute) as? String
      if ["AXWebArea", "AXSheet", "AXDialog", "AXToolbar"].contains(role) { continue }
      if role == "AXTabGroup",
        let tabs = Accessibility.attribute(node, kAXTabsAttribute) as? [AXUIElement], tabs.count > 0
      {
        let selected = tabs.indices.filter {
          (Accessibility.attribute(tabs[$0], kAXValueAttribute) as? NSNumber)?.boolValue == true
            || Accessibility.attribute(tabs[$0], kAXSelectedAttribute) as? Bool == true
        }
        if selected.count == 1 { return (tabs, selected[0]) }
      }
      if let children = Accessibility.attribute(node, kAXChildrenAttribute) as? [AXUIElement] {
        pending.append(contentsOf: children.prefix(60).reversed())
      }
    }
    return nil
  }

  static func tab(_ data: Message, on target: Surface, valid: () -> Bool, started: () -> Void)
    async throws -> UInt64
  {
    guard target.app == Chrome.bundle, data.count == 2, let verb = data["verb"] as? String,
      ["close", "previous"].contains(verb),
      let (before, index) = tabs(target), before.count > 1, valid()
    else { throw Failure("View changed") }
    let closing = verb == "close"
    let prior = before[(index + before.count - 1) % before.count]
    started()
    let time = try Input.key(closing ? "w" : "tab", closing ? ["cmd"] : ["ctrl", "shift"], target)
    for _ in 0..<25 {
      try await Task.sleep(for: .milliseconds(60))
      guard valid() else { throw Failure("Review authority changed") }
      guard let (after, next) = tabs(target) else { continue }
      if closing
        ? (after.count == before.count - 1
          && !after.contains(where: { CFEqual($0, before[index]) }))
        : (after.count == before.count && CFEqual(after[next], prior))
      {
        return time
      }
    }
    throw Failure("Control activation unconfirmed")
  }

  nonisolated static func gestureKeys(_ keys: [String]) -> Bool {
    guard (2...16).contains(keys.count),
      !keys.dropLast().contains(where: { ["enter", "escape"].contains($0) })
    else { return false }
    return keys.enumerated().allSatisfy { index, key in
      if key.hasPrefix("shift+") {
        return index == 0 && key.range(of: #"^shift\+[a-z]\z"#, options: .regularExpression) != nil
      }
      return key.range(
        of: #"^([a-z0-9]|minus|period|left|right|up|down|enter|escape|tab|space)\z"#,
        options: .regularExpression) != nil
    }
  }

  static func sequence(_ data: Message, on target: Surface, valid: () -> Bool, started: () -> Void)
    async throws -> UInt64
  {
    guard !target.isDesktop,
      ![Chrome.bundle, "com.apple.Safari", "com.apple.finder", "com.apple.Terminal"].contains(
        target.app),
      data.count == 2, data["op"] as? String == "keys", let keys = data["keys"] as? [String],
      gestureKeys(keys)
    else { throw Failure("Unsupported key") }
    var time: UInt64 = 0
    for key in keys {
      if time > 0 { try await Task.sleep(for: .milliseconds(52)) }
      guard valid(), let window = WindowDirectory.axWindow(target),
        Accessibility.attribute(window, kAXSubroleAttribute) as? String != "AXDialog",
        (Accessibility.attribute(window, "AXSheets") as? [AXUIElement] ?? []).isEmpty
      else { throw Failure("Review authority changed") }
      if let focused = FieldWriter.currentFocus(target) {
        let role = Accessibility.attribute(focused, kAXRoleAttribute) as? String
        guard !["AXTextField", "AXTextArea", "AXComboBox", "AXButton"].contains(role),
          Accessibility.attribute(focused, kAXSubroleAttribute) as? String != "AXSecureTextField",
          Accessibility.attribute(focused, "AXEditable") as? Bool != true
        else { throw Failure("Review protected input") }
      }
      guard valid() else { throw Failure("Review authority changed") }
      started()
      let shifted = key.hasPrefix("shift+")
      time = try Input.key(shifted ? String(key.suffix(1)) : key, shifted ? ["shift"] : [], target)
    }
    return time
  }
}
