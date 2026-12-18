import AppKit

/// Some rich editors expose the selection's formatting only through a pressed
/// toolbar button. This is a read-only witness. Never press it, infer "off"
/// from missing attributes, or take a shortcut from the page.
struct StyleToggle {
  let control: Control
  let kind: ExactText.Style.Kind

  static func advertises(_ kind: ExactText.Style.Kind, labels: [String]) -> Bool {
    guard !labels.contains(where: RoutineInput.sensitive) else { return false }
    // Exact modifier and key, including localized labels with a shortcut hint.
    let pattern =
      #"(?i)(?:^|[（(])\s*(?:⌘\s*\+?|(?:cmd|command|meta)\s*\+)\s*"# + kind.key + #"\s*(?:[)）]|$)"#
    return labels.contains { $0.range(of: pattern, options: .regularExpression) != nil }
  }

  static func binary(_ value: NSNumber?) -> Bool? {
    guard let value, value.doubleValue == 0 || value.doubleValue == 1 else { return nil }
    return value.boolValue
  }

  private static func labels(_ node: AXUIElement) -> [String] {
    var labels = Accessibility.labels(node)
    if let shortcut = Accessibility.attribute(node, "AXKeyShortcutsValue") as? String {
      labels.append(shortcut)
    }
    return labels
  }

  static func find(_ kind: ExactText.Style.Kind, on surface: Surface, editor: AXUIElement)
    async throws -> Self?
  {
    let found = await Task.detached { Accessibility.visible(surface) }.value
    try Task.checkCancellation()
    let fields = found.filter {
      $0.role == "AXInsertField" || $0.role == "AXFocusedField"
    }
    guard fields.count == 1, CFEqual(fields[0].element, editor) else { return nil }
    let toggles = found.filter {
      ["AXButton", "AXCheckBox"].contains($0.role)
        && $0.dialog == fields[0].dialog && advertises(kind, labels: labels($0.element))
    }
    guard toggles.count == 1 else { return nil }
    return Self(control: toggles[0], kind: kind)
  }

  func read(on surface: Surface, owner: AXUIElement) -> Bool? {
    let node = control.element
    guard Accessibility.attribute(node, kAXRoleAttribute) as? String == control.role,
      Accessibility.attribute(node, kAXEnabledAttribute) as? Bool == true,
      Accessibility.attribute(node, "AXHidden") as? Bool != true,
      Self.advertises(kind, labels: Self.labels(node)),
      let box = BrowserFields.bounds(of: node), !box.isEmpty,
      surface.bounds.contains(box), box.contains(control.point),
      Accessibility.ownsPoint(control, on: surface, passiveChildrenOnly: true)
    else { return nil }
    if surface.app == Chrome.bundle {
      guard let page = Accessibility.webAncestor(node, pid: surface.pid), CFEqual(page, owner)
      else { return nil }
    } else {
      guard let window = Accessibility.attribute(node, kAXWindowAttribute), CFEqual(window, owner)
      else { return nil }
    }
    return Self.binary(Accessibility.attribute(node, kAXValueAttribute) as? NSNumber)
  }

  /// A toggle can report "off" for a mixed selection. Require one style run.
  /// When AX has no style range, only one passive text leaf may own the
  /// entire selected glyph rectangle. Never cross a link or another editor.
  static func singleRun(_ range: NSRange, in node: AXUIElement, on surface: Surface, glyph: CGRect?)
    -> Bool
  {
    var result: CFTypeRef?
    let status = AXUIElementCopyParameterizedAttributeValue(
      node, kAXStyleRangeForIndexParameterizedAttribute as CFString, range.location as NSNumber,
      &result)
    if status == .success {
      var run = CFRange()
      guard let result, CFGetTypeID(result) == AXValueGetTypeID(),
        AXValueGetValue(result as! AXValue, .cfRange, &run), run.location >= 0,
        run.length > 0, run.location < Int.max - run.length
      else { return false }
      return run.location <= range.location && run.location + run.length >= NSMaxRange(range)
    }
    guard status == .parameterizedAttributeUnsupported || status == .noValue,
      let glyph, !glyph.isEmpty, surface.bounds.contains(glyph)
    else { return false }
    let system = AXUIElementCreateSystemWide()
    AXUIElementSetMessagingTimeout(system, 0.05)
    var hit: AXUIElement?
    guard
      AXUIElementCopyElementAtPosition(
        system, Float(glyph.midX), Float(glyph.midY), &hit) == .success, let hit,
      Accessibility.attribute(hit, kAXRoleAttribute) as? String == "AXStaticText",
      BrowserFields.bounds(of: hit)?.contains(glyph) == true,
      let field = DoubleClick.textOwner(
        hit, pid: surface.pid, until: ProcessInfo.processInfo.systemUptime + 0.12)
    else { return false }
    return CFEqual(field, node)
  }
}
