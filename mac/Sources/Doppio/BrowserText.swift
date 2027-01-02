import AppKit
import Carbon

/// A one-shot selection or style change in a visible web editor. The selected
/// range is local metadata. Never read or return the selected contents.
struct BrowserText {
  enum Gesture: Equatable {
    case select([CGPoint])
    case key(String, [String])

    init?(_ data: Message, on target: Surface) {
      guard target.app == Chrome.bundle || BrowserText.requiresSelection(data, on: target) else {
        return nil
      }
      switch data["op"] as? String {
      case "drag":
        guard case .drag(let points) = BrowserCanvas.Gesture(data, on: target) else { return nil }
        self = .select(points)
      case "key":
        guard data.count == 3, let name = data["key"] as? String,
          let mods = data["modifiers"] as? [String], Set(mods).count == mods.count
        else { return nil }
        let style = ["b", "i", "u"].contains(name) && mods == ["cmd"]
        let movement =
          ["left", "right", "up", "down"].contains(name)
          && [["cmd"], ["alt"]].contains(mods.filter { $0 != "shift" })
        guard style || movement else { return nil }
        self = .key(name, mods)
      default: return nil
      }
    }

    func accepts(role: String, selection: CFRange?) -> Bool {
      guard role == "AXTextArea" || role == "AXTextField" else { return false }
      switch self {
      case .select: return selection?.length == 0
      case .key(let name, _) where ["b", "i", "u"].contains(name):
        return role == "AXTextArea" && (selection?.length ?? 0) > 0
      case .key: return selection != nil
      }
    }
  }

  private let gesture: Gesture
  private let element: AXUIElement
  private let document: AXUIElement
  private let url: URL?
  private let selection: CFRange?

  var formatsSelection: Bool {
    if case .key(let key, _) = gesture { return ["b", "i", "u"].contains(key) }
    return false
  }

  private func field(at point: CGPoint, on surface: Surface) -> Control? {
    guard let hit = BrowserFields.at(point, on: surface), CFEqual(hit.element, element),
      let web = Accessibility.webAncestor(element, pid: surface.pid), CFEqual(web, document),
      Accessibility.attribute(web, kAXURLAttribute) as? URL == url
    else { return nil }
    return hit
  }

  static func requiresSelection(_ data: Message, on target: Surface) -> Bool {
    guard data["op"] as? String == "key",
      let key = data["key"] as? String, ["b", "i", "u"].contains(key.lowercased()),
      let mods = data["modifiers"] as? [String]
    else { return false }
    guard Set(mods) == ["cmd"] else { return false }
    if target.app == Chrome.bundle || target.app == "com.apple.Safari" { return true }
    // Keep native non-text shortcuts (for example, inspecting an item) reviewed separately.
    guard let focus = FieldWriter.currentFocus(target),
      let role = Accessibility.attribute(focus, kAXRoleAttribute) as? String
    else { return true }
    return ["AXTextField", "AXTextArea", "AXComboBox"].contains(role)
  }

  static func resolve(_ data: Message, on surface: Surface) -> Self? {
    guard let gesture = Gesture(data, on: surface), !IsSecureEventInputEnabled() else { return nil }
    if surface.app != Chrome.bundle {
      guard surface.app != "com.apple.Safari", let focus = FieldWriter.currentFocus(surface),
        let item = RoutineInput.inspect(surface, at: nil, expecting: focus), item.editable,
        !Chrome.isSend(item.label), Accessibility.webAncestor(focus, pid: surface.pid) == nil,
        let window = Accessibility.attribute(focus, kAXWindowAttribute),
        CFGetTypeID(window) == AXUIElementGetTypeID(),
        let range = RoutineInput.selectedRange(focus),
        gesture.accepts(role: item.role, selection: range)
      else { return nil }
      let app = AXUIElementCreateApplication(surface.pid)
      AXUIElementSetMessagingTimeout(app, 0.04)
      guard let front = Accessibility.attribute(app, kAXFocusedWindowAttribute),
        CFEqual(front, window)
      else { return nil }
      return Self(
        gesture: gesture, element: focus, document: window as! AXUIElement, url: nil,
        selection: range)
    }
    guard let doc = Accessibility.document(surface),
      let url = Accessibility.attribute(doc, kAXURLAttribute) as? URL, Chrome.safeLink(url)
    else { return nil }
    let node: AXUIElement?
    switch gesture {
    case .key:
      guard let focus = FieldWriter.currentFocus(surface),
        RoutineInput.inspect(surface, at: nil, expecting: focus)?.editable == true
      else { return nil }
      node = focus
    case .select(let path): node = BrowserFields.at(path[0], on: surface)?.element
    }
    guard let node, let page = Accessibility.webAncestor(node, pid: surface.pid),
      CFEqual(doc, page), let role = Accessibility.attribute(node, kAXRoleAttribute) as? String
    else { return nil }
    let range = RoutineInput.selectedRange(node)
    guard gesture.accepts(role: role, selection: range) else { return nil }
    let proof = Self(gesture: gesture, element: node, document: doc, url: url, selection: range)
    if case .select(let path) = gesture {
      let deadline = ProcessInfo.processInfo.systemUptime + 0.35
      guard
        path.allSatisfy({
          ProcessInfo.processInfo.systemUptime < deadline
            && proof.field(at: $0, on: surface) != nil
        })
      else { return nil }
    }
    return proof
  }

  @MainActor func perform(
    _ data: Message, on target: Surface, pointer: AgentPointer, valid: () -> Bool
  ) async throws -> UInt64 {
    guard valid(), let current = Self.resolve(data, on: target),
      current.gesture == gesture, CFEqual(element, current.element),
      CFEqual(document, current.document),
      url == current.url, current.selection?.location == selection?.location,
      current.selection?.length == selection?.length,
      !IsSecureEventInputEnabled(), NSEvent.pressedMouseButtons == 0,
      CGEventSource.flagsState(.combinedSessionState)
        .intersection([.maskCommand, .maskControl, .maskAlternate, .maskShift]).isEmpty, valid()
    else { throw Failure("Text selection changed before input") }
    switch gesture {
    case .select(let path):
      return try await pointer.drag(path, on: target, valid: valid) {
        field(at: $0, on: target) != nil
      }
    case .key(let name, let mods):
      return try Input.key(name, mods, target)
    }
  }
}
