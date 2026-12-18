import AppKit
import Carbon

/// A one-shot binding for text selection. A word can be a static text leaf
/// several levels below an editor. It need not itself be a writable field.
struct DoubleClick {
  let point: CGPoint
  private let element: AXUIElement
  private let role: String
  private let root: AXUIElement
  private let location: URL?

  static func point(_ action: Message, on surface: Surface) -> CGPoint? {
    guard action.count == 4, action["op"] as? String == "click",
      action["button"] as? String == "double", !surface.bounds.isEmpty,
      ["x", "y"].allSatisfy({ key in
        guard let value = action[key] as? NSNumber else { return false }
        return CFGetTypeID(value) != CFBooleanGetTypeID() && value.doubleValue.isFinite
      })
    else { return nil }
    return surface.point(action)
  }

  static func resolve(_ action: Message, on surface: Surface) throws -> Self {
    guard let point = point(action, on: surface) else {
      throw Failure("Invalid double-click point")
    }
    return try resolve(point, on: surface)
  }

  static func passive(_ role: String) -> Bool {
    [
      "AXStaticText", "AXGroup", "AXGenericElement", "AXParagraph", "AXHeading", "AXScrollArea",
      "AXInlineTextBox", "AXText", "AXLayoutArea",
    ].contains(role)
  }

  static func permitsEditor(role: String, subrole: String?, enabled: Bool?, labels: [String])
    -> Bool
  {
    (role == "AXTextArea" || role == "AXTextField") && subrole != "AXSecureTextField"
      && enabled != false && !labels.contains(where: RoutineInput.sensitive)
      && !labels.contains(where: Chrome.isSend)
  }

  func belongs(to field: AXUIElement) -> Bool { target.editable && CFEqual(element, field) }

  static func resolve(_ point: CGPoint, on surface: Surface) throws -> Self {
    guard !surface.isDesktop, surface.bounds.contains(point), !IsSecureEventInputEnabled()
    else { throw Failure("Invalid double-click point") }
    let system = AXUIElementCreateSystemWide()
    AXUIElementSetMessagingTimeout(system, 0.05)
    var hit: AXUIElement?
    var pid: pid_t = 0
    guard
      AXUIElementCopyElementAtPosition(system, Float(point.x), Float(point.y), &hit) == .success,
      let hit, AXUIElementGetPid(hit, &pid) == .success, pid == surface.pid
    else { throw Failure("Text point obscured") }
    let deadline = ProcessInfo.processInfo.systemUptime + 0.32
    let browser = surface.app == Chrome.bundle
    if browser, let editor = try editorOwner(hit, at: point, surface: surface, until: deadline) {
      return editor
    }
    var node = hit
    var text: AXUIElement?
    var canActivate = false
    for _ in 0..<36 {
      guard !Task.isCancelled, ProcessInfo.processInfo.systemUptime < deadline,
        AXUIElementGetPid(node, &pid) == .success, pid == surface.pid
      else { throw Failure("Text owner unavailable") }
      AXUIElementSetMessagingTimeout(node, 0.025)
      let subrole = Accessibility.attribute(node, kAXSubroleAttribute) as? String
      guard let role = Accessibility.attribute(node, kAXRoleAttribute) as? String,
        subrole != "AXSecureTextField"
      else { throw Failure("Text point protected") }
      if role == "AXTextArea" || role == "AXTextField" {
        // Static glyphs can have AXEnabled=false even though their parent is
        // editable. Check enabled state and field labels on the actual owner.
        guard !canActivate,
          permitsEditor(
            role: role, subrole: subrole,
            enabled: Accessibility.attribute(node, kAXEnabledAttribute) as? Bool,
            labels: Accessibility.labels(node))
        else { throw Failure("Text point protected") }
        guard
          BrowserFields.bounds(of: node)?.contains(point) == true
            || text.map({ BrowserFields.bounds(of: $0)?.contains(point) == true }) == true
        else { throw Failure("Point outside editor") }
        if browser {
          return try web(node, role: role, point: point, surface: surface)
        }
        let app = AXUIElementCreateApplication(surface.pid)
        AXUIElementSetMessagingTimeout(app, 0.04)
        guard surface.app != "com.apple.Safari",
          Accessibility.webAncestor(node, pid: pid) == nil,
          let window = Accessibility.attribute(node, kAXWindowAttribute),
          CFGetTypeID(window) == AXUIElementGetTypeID(),
          let front = Accessibility.attribute(app, kAXFocusedWindowAttribute),
          CFEqual(window, front)
        else { throw Failure("Text window changed") }
        return Self(
          point: point, element: node, role: role, root: window as! AXUIElement, location: nil)
      }
      if role == "AXWebArea", browser {
        if let field = focusedGlyph(at: point, on: surface) {
          return try web(field, role: "AXTextArea", point: point, surface: surface)
        }
        guard let text, !canActivate else {
          throw Failure("No selectable text at the double-click point")
        }
        return try web(text, role: "AXStaticText", point: point, surface: surface)
      }
      guard passive(role) else {
        if role == "AXButton" || role == "AXLink" || role == "AXMenuButton" {
          throw Failure("Text point is an interactive control")
        }
        throw Failure("Non-text control at the double-click point")
      }
      if role == "AXStaticText", text == nil { text = node }
      if !canActivate {
        canActivate =
          hasPress(node)
          || Accessibility.labels(node).contains(where: RoutineInput.sensitive)
      }
      guard let parent = Accessibility.attribute(node, kAXParentAttribute),
        CFGetTypeID(parent) == AXUIElementGetTypeID()
      else { throw Failure("Text owner unavailable") }
      node = parent as! AXUIElement
    }
    throw Failure("Text owner unavailable")
  }

  /// Chrome may return a text run or an ignored layout child to the system
  /// hit-test. Resolve both the system hit and Chrome's own hit up to the
  /// *same* editable element. A covered field or a link in a field fails.
  private static func editorOwner(
    _ hit: AXUIElement, at point: CGPoint, surface: Surface, until deadline: TimeInterval
  ) throws -> Self? {
    let app = AXUIElementCreateApplication(surface.pid)
    AXUIElementSetMessagingTimeout(app, 0.04)
    var local: AXUIElement?
    guard AXUIElementCopyElementAtPosition(app, Float(point.x), Float(point.y), &local) == .success,
      let local, let field = BrowserFields.field(local, pid: surface.pid, deadline: deadline),
      let role = Accessibility.attribute(field, kAXRoleAttribute) as? String,
      permitsEditor(
        role: role, subrole: Accessibility.attribute(field, kAXSubroleAttribute) as? String,
        enabled: Accessibility.attribute(field, kAXEnabledAttribute) as? Bool,
        labels: Accessibility.labels(field)),
      let bounds = BrowserFields.bounds(of: field), bounds.contains(point)
    else { return nil }

    func belongs(_ start: AXUIElement) -> Bool {
      guard let owner = textOwner(start, pid: surface.pid, until: deadline) else { return false }
      return CFEqual(owner, field)
    }
    guard belongs(hit), CFEqual(hit, local) || belongs(local) else { return nil }
    return try web(field, role: role, point: point, surface: surface)
  }

  /// A focus query and a hit test can expose different passive descendants of
  /// the same editor. Never walk through another field or an actionable child.
  static func textOwner(_ start: AXUIElement, pid expected: pid_t, until deadline: TimeInterval)
    -> AXUIElement?
  {
    var node = start
    for _ in 0..<12 {
      var pid: pid_t = 0
      guard ProcessInfo.processInfo.systemUptime < deadline, !Task.isCancelled,
        AXUIElementGetPid(node, &pid) == .success, pid == expected
      else { return nil }
      AXUIElementSetMessagingTimeout(node, 0.025)
      guard let role = Accessibility.attribute(node, kAXRoleAttribute) as? String,
        Accessibility.attribute(node, kAXSubroleAttribute) as? String != "AXSecureTextField"
      else { return nil }
      if role == "AXTextArea" || role == "AXTextField" { return node }
      guard acceptsChild(role, hasAction: hasPress(node)),
        let parent = Accessibility.attribute(node, kAXParentAttribute),
        CFGetTypeID(parent) == AXUIElementGetTypeID()
      else { return nil }
      node = parent as! AXUIElement
    }
    return nil
  }

  private static func hasPress(_ node: AXUIElement) -> Bool {
    var actions: CFArray?
    return AXUIElementCopyActionNames(node, &actions) != .success
      || (actions as? [String])?.contains(kAXPressAction) != false
  }

  static func acceptsChild(_ role: String, hasAction: Bool) -> Bool {
    !hasAction && (passive(role) || ["AXUnknown", "AXLayoutItem", "AXMark"].contains(role))
  }

  private static func focusedGlyph(at point: CGPoint, on surface: Surface) -> AXUIElement? {
    var position = point
    var result: CFTypeRef?
    var range = CFRange()
    var glyph = CGRect.zero
    guard let focus = FieldWriter.currentFocus(surface),
      Accessibility.attribute(focus, kAXRoleAttribute) as? String == "AXTextArea",
      RoutineInput.inspect(surface, at: nil, expecting: focus)?.editable == true,
      BrowserFields.bounds(of: focus)?.contains(point) == true,
      let location = AXValueCreate(.cgPoint, &position),
      AXUIElementCopyParameterizedAttributeValue(
        focus, kAXRangeForPositionParameterizedAttribute as CFString, location, &result
      ) == .success, let span = result, CFGetTypeID(span) == AXValueGetTypeID(),
      AXValueGetValue(span as! AXValue, .cfRange, &range),
      range.location >= 0, (1...16).contains(range.length),
      AXUIElementCopyParameterizedAttributeValue(
        focus, kAXBoundsForRangeParameterizedAttribute as CFString, span, &result
      ) == .success, let rect = result, CFGetTypeID(rect) == AXValueGetTypeID(),
      AXValueGetValue(rect as! AXValue, .cgRect, &glyph), glyph.contains(point)
    else { return nil }
    return focus
  }

  private static func web(
    _ element: AXUIElement, role: String, point: CGPoint, surface: Surface
  ) throws -> Self {
    guard let owner = Accessibility.webAncestor(element, pid: surface.pid),
      let current = Accessibility.document(surface), CFEqual(owner, current),
      let url = Accessibility.attribute(owner, kAXURLAttribute) as? URL,
      Chrome.safeLink(url), let hit = Chrome.webTarget(point, on: surface),
      hit.page == url, !hit.send
    else { throw Failure("Text document changed") }
    return Self(point: point, element: element, role: role, root: owner, location: url)
  }

  var target: RoutineInput.Target {
    .init(
      role: role, label: "", editable: role != "AXStaticText", passiveText: role == "AXStaticText")
  }

  func matches(_ surface: Surface) -> Bool {
    guard let fresh = try? Self.resolve(point, on: surface) else { return false }
    return role == fresh.role && location == fresh.location && CFEqual(element, fresh.element)
      && CFEqual(root, fresh.root)
  }

  /// Only range metadata is inspected. Never return selected characters.
  @MainActor func selectionVisible(on surface: Surface, valid: () -> Bool) async -> Bool {
    guard target.editable else { return false }
    for _ in 0..<7 {
      guard !Task.isCancelled, valid(), !IsSecureEventInputEnabled() else { return false }
      if FieldWriter.ownsFocus(element, target: surface),
        (RoutineInput.selectedRange(element)?.length ?? 0) > 0
      {
        return true
      }
      try? await Task.sleep(for: .milliseconds(15))
    }
    return false
  }
}

/// A reviewed native item open is never evidence of a text selection.
struct ItemOpen {
  let point: CGPoint
  private let element: AXUIElement
  private let window: AXUIElement

  static func resolve(_ data: Message, on surface: Surface) -> Self? {
    guard let point = DoubleClick.point(data, on: surface) else { return nil }
    return resolve(point, on: surface)
  }

  private static func resolve(_ point: CGPoint, on surface: Surface) -> Self? {
    guard ![Chrome.bundle, "com.apple.Safari"].contains(surface.app), !surface.isDesktop,
      !IsSecureEventInputEnabled(), surface.bounds.contains(point)
    else { return nil }
    let system = AXUIElementCreateSystemWide()
    AXUIElementSetMessagingTimeout(system, 0.04)
    var node: AXUIElement?
    var pid: pid_t = 0
    let app = AXUIElementCreateApplication(surface.pid)
    AXUIElementSetMessagingTimeout(app, 0.04)
    guard
      AXUIElementCopyElementAtPosition(system, Float(point.x), Float(point.y), &node) == .success,
      let node, AXUIElementGetPid(node, &pid) == .success, pid == surface.pid,
      let role = Accessibility.attribute(node, kAXRoleAttribute) as? String,
      ["AXRow", "AXCell", "AXImage"].contains(role),
      Accessibility.attribute(node, kAXEnabledAttribute) as? Bool != false,
      !Accessibility.labels(node).contains(where: RoutineInput.sensitive),
      Accessibility.webAncestor(node, pid: pid) == nil,
      let window = Accessibility.attribute(node, kAXWindowAttribute),
      CFGetTypeID(window) == AXUIElementGetTypeID(),
      let current = Accessibility.attribute(app, kAXFocusedWindowAttribute),
      CFEqual(window, current)
    else { return nil }
    return Self(point: point, element: node, window: window as! AXUIElement)
  }

  func matches(_ surface: Surface) -> Bool {
    guard let other = Self.resolve(point, on: surface) else { return false }
    return CFEqual(element, other.element) && CFEqual(window, other.window)
  }
}
