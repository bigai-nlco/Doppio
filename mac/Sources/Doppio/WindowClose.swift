import AppKit
import Carbon

enum WindowClose {
  /// Never substitute a keyboard shortcut, a page button, a tab or a dialog.
  static func button(_ target: Surface) -> AXUIElement? {
    guard !target.isDesktop, Surface.permitsApplication(target.app), !IsSecureEventInputEnabled(),
      Surface.front() == target, WindowDirectory.focused(target) == true
    else { return nil }
    let app = AXUIElementCreateApplication(target.pid)
    AXUIElementSetMessagingTimeout(app, 0.05)
    func element(_ parent: AXUIElement, _ key: String) -> AXUIElement? {
      guard let value = Accessibility.attribute(parent, key),
        CFGetTypeID(value) == AXUIElementGetTypeID()
      else { return nil }
      let node = value as! AXUIElement
      var pid: pid_t = 0
      guard AXUIElementGetPid(node, &pid) == .success, pid == target.pid else { return nil }
      return node
    }
    guard let window = element(app, kAXFocusedWindowAttribute),
      Accessibility.attribute(window, kAXSubroleAttribute) as? String == kAXStandardWindowSubrole,
      Accessibility.attribute(window, kAXModalAttribute) as? Bool != true,
      Accessibility.attribute(window, "AXEdited") as? Bool != true,
      let button = element(window, kAXCloseButtonAttribute),
      Accessibility.attribute(button, kAXRoleAttribute) as? String == kAXButtonRole,
      Accessibility.attribute(button, kAXSubroleAttribute) as? String == kAXCloseButtonSubrole,
      Accessibility.attribute(button, kAXEnabledAttribute) as? Bool == true,
      let owner = element(button, kAXWindowAttribute), CFEqual(owner, window),
      let current = element(app, kAXFocusedWindowAttribute), CFEqual(current, window),
      WindowDirectory.focused(target) == true, Surface.front() == target
    else { return nil }
    return button
  }

  static func removed(_ target: Surface) -> Bool {
    // Offscreen and minimized windows still exist. A failed query cannot prove closure.
    let rows = CGWindowListCopyWindowInfo(.optionAll, kCGNullWindowID) as? [Message]
    return absent(target, rows: rows)
  }

  static func absent(_ target: Surface, rows: [Message]?) -> Bool {
    guard !target.isDesktop, let rows, !rows.isEmpty else { return false }
    return rows.allSatisfy {
      guard let id = $0[kCGWindowNumber as String] as? CGWindowID else { return false }
      return id != target.id
    }
  }
}
