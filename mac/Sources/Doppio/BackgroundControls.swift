import AppKit
import Carbon
import CryptoKit

/// A covered window can expose a small set of buttons through Accessibility.
/// The only effect here is one AXPress addressed to a freshly resolved element.
enum BackgroundControls {
  private static var allowed: Bool {
    AXIsProcessTrusted() && CGPreflightScreenCaptureAccess() && !IsSecureEventInputEnabled()
  }

  struct Button {
    let role: String
    let subrole: String?
    let enabled: Bool?
    let hidden: Bool
    let pressable: Bool
    let labels: [String]
    let bounds: CGRect

    func label(in target: Surface) -> String? {
      guard role == "AXButton", subrole == nil || subrole == "AXUnknown",
        enabled == true, !hidden, pressable,
        !bounds.isNull, !bounds.isInfinite, bounds.size.width > 0, bounds.size.height > 0,
        target.bounds.contains(bounds), ActionApproval.protectedLabel(labels) == nil,
        let label = labels.first, !label.isEmpty,
        labels.allSatisfy({
          $0.count <= 128 && !RoutineInput.sensitive($0) && !Chrome.isSend($0)
            && $0.rangeOfCharacter(from: .controlCharacters) == nil
        }),
        RoutineInput.allows(
          ["op": "press"], app: target.app, target: .init(role: role, label: label))
      else { return nil }
      return label
    }
  }

  /// Keep page identity local. A changed document, route, frame or AX object invalidates the ID.
  static func identifier(
    window: String, root: CFHashCode, page: URL?, button: CFHashCode, label: String, rect: CGRect
  ) -> String {
    let scope =
      "background|\(window)|\(root)|\(page?.absoluteString ?? "")|\(rect)|\(button)|\(label)"
    return SHA256.hash(data: Data(scope.utf8)).prefix(8).map { String(format: "%02x", $0) }
      .joined()
  }

  static func permittedPage(_ url: URL) -> Bool {
    Chrome.safeLink(url) && Chrome.service(url) != "excalidraw"
  }

  static func uniqueIDs(_ entries: [(id: String, label: String)]) -> Set<String> {
    let ids = Dictionary(grouping: entries, by: \.id)
    let names = Dictionary(grouping: entries) { $0.label.lowercased() }
    return Set(
      entries.compactMap { entry in
        guard ids[entry.id]?.count == 1, names[entry.label.lowercased()]?.count == 1 else {
          return nil
        }
        return entry.id
      })
  }

  private struct Scope {
    let target: Surface
    let window: AXUIElement
    let root: AXUIElement
    let page: URL?
    let application: AXUIElement
    let deadline: TimeInterval

    init?(_ target: Surface) {
      guard allowed, let window = WindowDirectory.axWindow(target) else { return nil }
      self.target = target
      self.window = window
      application = AXUIElementCreateApplication(target.pid)
      AXUIElementSetMessagingTimeout(application, 0.04)
      if target.app == Chrome.bundle {
        guard let area = Accessibility.document(target),
          let owner = Accessibility.attribute(area, kAXWindowAttribute), CFEqual(owner, window),
          let url = Accessibility.attribute(area, kAXURLAttribute) as? URL, permittedPage(url)
        else { return nil }
        root = area
        page = url
      } else {
        root = window
        page = nil
      }
      deadline = ProcessInfo.processInfo.systemUptime + 0.3
    }

    var current: Bool { !Task.isCancelled && ProcessInfo.processInfo.systemUptime < deadline }

    /// One bounded IPC per ancestor. Unsupported optional attributes arrive as
    /// AX errors in the corresponding slots, leaving the array positions stable.
    private func read(_ node: AXUIElement, _ names: [String]) -> [String: AnyObject]? {
      var pid: pid_t = 0
      var raw: CFArray?
      guard current, AXUIElementGetPid(node, &pid) == .success, pid == target.pid,
        AXUIElementSetMessagingTimeout(node, 0.03) == .success,
        AXUIElementCopyMultipleAttributeValues(node, names as CFArray, [], &raw) == .success,
        let values = raw as? [AnyObject], values.count == names.count
      else { return nil }
      return Dictionary(uniqueKeysWithValues: zip(names, values))
    }

    /// Hit-test within the owning process so a different app covering this window
    /// cannot receive the action. A covering window of the same app causes refusal.
    func owns(_ button: AXUIElement, point: CGPoint) -> Bool {
      var hit: AXUIElement?
      guard current,
        AXUIElementCopyElementAtPosition(application, Float(point.x), Float(point.y), &hit)
          == .success, var node = hit
      else { return false }
      var found = false
      for _ in 0..<36 {
        guard
          let attrs = read(
            node,
            [
              kAXRoleAttribute, kAXSubroleAttribute, kAXHiddenAttribute, kAXEnabledAttribute,
              kAXParentAttribute,
            ]), let role = attrs[kAXRoleAttribute] as? String,
          attrs[kAXSubroleAttribute] as? String != "AXSecureTextField",
          attrs[kAXHiddenAttribute] as? Bool != true,
          attrs[kAXEnabledAttribute] as? Bool != false
        else { return false }
        if CFEqual(node, root) {
          guard found, current else { return false }
          if let page { return Accessibility.attribute(node, kAXURLAttribute) as? URL == page }
          return true
        }
        if role == "AXButton" {
          guard CFEqual(node, button) else { return false }
          found = true
        } else if ["AXWindow", "AXWebArea", "AXSheet", "AXDrawer", "AXLink"].contains(role) {
          return false
        }
        guard let parent = attrs[kAXParentAttribute],
          CFGetTypeID(parent) == AXUIElementGetTypeID()
        else { return false }
        node = parent as! AXUIElement
      }
      return false
    }

    func inspect(_ node: AXUIElement) -> Control? {
      guard
        let attrs = read(
          node,
          [
            kAXRoleAttribute, kAXWindowAttribute, kAXPositionAttribute, kAXSizeAttribute,
            kAXSubroleAttribute, kAXEnabledAttribute, kAXHiddenAttribute, kAXTitleAttribute,
            kAXDescriptionAttribute, kAXHelpAttribute,
          ]), attrs[kAXRoleAttribute] as? String == "AXButton",
        let owner = attrs[kAXWindowAttribute], CFEqual(owner, window),
        let pos = attrs[kAXPositionAttribute], let size = attrs[kAXSizeAttribute],
        CFGetTypeID(pos) == AXValueGetTypeID(), CFGetTypeID(size) == AXValueGetTypeID()
      else { return nil }
      var origin = CGPoint.zero
      var extent = CGSize.zero
      var actions: CFArray?
      guard AXValueGetValue(pos as! AXValue, .cgPoint, &origin),
        AXValueGetValue(size as! AXValue, .cgSize, &extent),
        AXUIElementCopyActionNames(node, &actions) == .success, let actions = actions as? [String]
      else { return nil }
      let rect = CGRect(origin: origin, size: extent)
      let labels = [kAXTitleAttribute, kAXDescriptionAttribute].compactMap { attrs[$0] as? String }
        .filter { !$0.isEmpty }
      guard !labels.isEmpty else { return nil }
      let button = Button(
        role: "AXButton", subrole: attrs[kAXSubroleAttribute] as? String,
        enabled: attrs[kAXEnabledAttribute] as? Bool,
        hidden: attrs[kAXHiddenAttribute] as? Bool == true,
        pressable: actions.contains(kAXPressAction),
        labels: labels + [attrs[kAXHelpAttribute] as? String ?? ""],
        bounds: rect)
      let center = CGPoint(x: rect.midX, y: rect.midY)
      guard let label = button.label(in: target), owns(node, point: center) else { return nil }
      let id = identifier(
        window: WindowDirectory.key(target), root: CFHash(root), page: page,
        button: CFHash(node), label: label, rect: rect)
      return Control(id: id, role: "AXButton", title: label, point: center, element: node)
    }
  }

  static func visible(_ target: Surface) -> [Control] {
    guard let scope = Scope(target) else { return [] }
    var queue = [scope.root]
    var index = 0
    var controls = [Control]()
    while index < queue.count, index < 360, controls.count < 24, scope.current {
      let item = queue[index]
      index += 1
      AXUIElementSetMessagingTimeout(item, 0.03)
      guard let role = Accessibility.attribute(item, kAXRoleAttribute) as? String else { continue }
      if role == "AXButton" {
        if let button = scope.inspect(item) { controls.append(button) }
      } else if !["AXTextField", "AXTextArea", "AXStaticText", "AXComboBox", "AXLink"].contains(
        role)
        && (role != "AXWebArea" || CFEqual(scope.root, item))
      {
        var children: CFArray?
        if AXUIElementCopyAttributeValues(item, kAXChildrenAttribute as CFString, 0, 32, &children)
          == .success, let items = children as? [AXUIElement]
        {
          queue.append(contentsOf: items)
        }
      }
    }
    guard !Task.isCancelled, allowed else { return [] }
    let kept = uniqueIDs(controls.map { ($0.id, $0.title) })
    return controls.filter { kept.contains($0.id) }
  }

  @MainActor static func press(
    id: String, on target: Surface, starting: () -> Void = {}, valid: () -> Bool
  ) async throws
    -> UInt64
  {
    try Task.checkCancellation()
    guard valid(), allowed, let front = Surface.front(), front != target else {
      throw Failure("Background control unavailable")
    }
    let lookup = Task.detached(priority: .userInitiated) { () -> (Control, TimeInterval)? in
      let matches = visible(target).filter { $0.id == id }
      guard matches.count == 1, !Task.isCancelled, let scope = Scope(target),
        let fresh = scope.inspect(matches[0].element), fresh.id == id
      else { return nil }
      return (fresh, ProcessInfo.processInfo.systemUptime)
    }
    let result = await withTaskCancellationHandler {
      await lookup.value
    } onCancel: {
      lookup.cancel()
    }
    try Task.checkCancellation()
    guard let (control, checkedAt) = result else { throw Failure("Background control unavailable") }
    return try pressOnce(
      checkedAt: checkedAt,
      valid: {
        guard let current = Surface.front(), current != target else { return false }
        return WindowDirectory.resolve(WindowDirectory.key(target)) == target && allowed && valid()
      },
      prepare: { AXUIElementSetMessagingTimeout(control.element, $0) == .success },
      perform: {
        starting()
        return AXUIElementPerformAction(control.element, kAXPressAction as CFString) == .success
      }
    )
  }

  @MainActor static func pressOnce(
    checkedAt: TimeInterval, valid: () -> Bool, prepare: (Float) -> Bool = { _ in true },
    perform: () -> Bool
  ) throws -> UInt64 {
    try Task.checkCancellation()
    // The 30 ms discovery timeout can expire while AppKit animates a successful
    // press. Give the single action its own bounded acknowledgement window.
    guard valid(), (0...0.15).contains(ProcessInfo.processInfo.systemUptime - checkedAt),
      prepare(0.25)
    else { throw Failure("Background control unavailable") }
    try Task.checkCancellation()
    let started = HostClock.nowNS
    guard perform() else { throw Failure("Control activation unconfirmed") }
    return started
  }
}
