import AppKit
import Carbon

/// Launch Services cannot address a particular window. Only a new tab of the
/// selected browser can receive the locally constructed public search URL.
@MainActor enum WindowSearch {
  enum Stage: String {
    case tab, address, readback, results
  }

  static func destination(_ data: Message, on target: Surface) throws -> URL {
    guard target.app == Chrome.bundle, target.id != kCGNullWindowID, data.count == 2,
      ["search_window", "search_current"].contains(data["op"] as? String ?? ""),
      let query = data["query"] as? String
    else { throw Failure("View changed") }
    return try Chrome.search(["op": "search", "query": query])
  }

  static func newTab(_ url: URL) -> Bool {
    ["chrome://newtab/", "chrome://new-tab-page/", "chrome-search://local-ntp/local-ntp.html"]
      .contains(url.absoluteString)
  }

  // A page can claim any label. Require the browser's focused field under its
  // own toolbar and an uninterrupted AX path to this exact window.
  static func addressField(on target: Surface, window: AXUIElement) -> AXUIElement? {
    guard let field = FieldWriter.currentFocus(target),
      let role = Accessibility.attribute(field, kAXRoleAttribute) as? String,
      ["AXTextField", "AXComboBox"].contains(role),
      Accessibility.attribute(field, kAXSubroleAttribute) as? String != "AXSecureTextField",
      Accessibility.attribute(field, kAXFocusedAttribute) as? Bool == true,
      Accessibility.attribute(field, kAXEnabledAttribute) as? Bool != false
    else { return nil }
    var node = field
    var toolbar = false
    for _ in 0..<16 {
      var owner: pid_t = 0
      guard AXUIElementGetPid(node, &owner) == .success, owner == target.pid,
        AXUIElementSetMessagingTimeout(node, 0.04) == .success,
        let role = Accessibility.attribute(node, kAXRoleAttribute) as? String,
        !["AXWebArea", "AXSheet", "AXDialog", "AXPopover"].contains(role)
      else { return nil }
      if role == "AXWindow" { return toolbar && CFEqual(node, window) ? field : nil }
      if role == "AXToolbar" { toolbar = true }
      guard let parent = Accessibility.attribute(node, kAXParentAttribute),
        CFGetTypeID(parent) == AXUIElementGetTypeID()
      else { return nil }
      node = parent as! AXUIElement
    }
    return nil
  }

  static func run(
    _ data: Message, on target: Surface, valid: () -> Bool, started: (Stage) -> Void
  ) async throws -> UInt64 {
    let destination = try destination(data, on: target)
    let url = destination.absoluteString
    func check() throws {
      try Task.checkCancellation()
      guard valid(), !IsSecureEventInputEnabled(), !InputEvidence.held else {
        throw Failure("Review authority changed")
      }
    }
    try check()
    guard let window = WindowDirectory.axWindow(target),
      let previous = Accessibility.document(target)
    else { throw Failure("View changed") }
    try check()
    let reuse = data["op"] as? String == "search_current"
    started(reuse ? .address : .tab)
    _ = try Input.key(reuse ? "l" : "t", ["cmd"], target)
    let deadline = ContinuousClock.now.advanced(by: .seconds(2))
    while true {
      try await Task.sleep(for: .milliseconds(45))
      try check()
      guard ContinuousClock.now < deadline else { throw Failure("Field focus interrupted") }
      guard let document = Accessibility.document(target),
        let page = Accessibility.attribute(document, kAXURLAttribute) as? URL,
        reuse ? CFEqual(document, previous) : (!CFEqual(document, previous) && newTab(page))
      else { continue }
      started(.address)
      guard let field = addressField(on: target, window: window),
        reuse || Accessibility.attribute(field, kAXValueAttribute) as? String == ""
      else { continue }
      try check()
      guard FieldWriter.ownsFocus(field, target: target),
        reuse || Accessibility.attribute(field, kAXValueAttribute) as? String == "",
        AXUIElementSetAttributeValue(field, kAXValueAttribute as CFString, url as CFString)
          == .success
      else { throw Failure("Field focus interrupted") }
      started(.readback)
      try await Task.sleep(for: .milliseconds(45))
      try check()
      guard let current = Accessibility.document(target), CFEqual(current, document),
        let focused = addressField(on: target, window: window), CFEqual(field, focused),
        Accessibility.attribute(field, kAXValueAttribute) as? String == url
      else { throw Failure("Field focus interrupted") }
      try check()
      break
    }
    started(.results)
    let posted = try Input.key("enter", [], target)
    let landing = ContinuousClock.now.advanced(by: .seconds(6))
    while ContinuousClock.now < landing {
      try await Task.sleep(for: .milliseconds(80))
      try check()
      guard let current = Accessibility.document(target), reuse || !CFEqual(current, previous),
        let actual = Accessibility.attribute(current, kAXURLAttribute) as? URL,
        Chrome.matches(destination, actual: actual)
      else { continue }
      try check()
      return posted
    }
    throw Failure("Control activation unconfirmed")
  }
}
