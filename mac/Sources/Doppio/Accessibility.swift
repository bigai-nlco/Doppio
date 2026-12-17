import AppKit
import Carbon
import CryptoKit

/// Read visible control labels on a background queue. Never read text field values.
struct Control {
  let id: String
  let role: String
  let title: String
  let point: CGPoint
  let element: AXUIElement
  var dialog: CFHashCode? = nil
  var enabled: Bool? = nil
  var json: Message {
    var data: Message = ["id": id, "role": role, "label": title]
    if dialog != nil { data["modal"] = true }
    if let enabled { data["enabled"] = enabled }
    return data
  }
}

enum Accessibility {
  static func document(_ target: Surface) -> AXUIElement? {
    guard target.app == Chrome.bundle else { return nil }
    let app = AXUIElementCreateApplication(target.pid)
    AXUIElementSetMessagingTimeout(app, 0.05)
    var hit: AXUIElement?
    guard
      AXUIElementCopyElementAtPosition(
        app, Float(target.bounds.midX), Float(target.bounds.midY), &hit) == .success,
      let hit
    else { return nil }
    return webAncestor(hit, pid: target.pid)
  }

  static func ownsPoint(_ control: Control, on target: Surface, passiveChildrenOnly: Bool = false)
    -> Bool
  {
    guard target.bounds.contains(control.point) else { return false }
    let root = AXUIElementCreateSystemWide()
    AXUIElementSetMessagingTimeout(root, 0.06)
    var hit: AXUIElement?
    guard
      AXUIElementCopyElementAtPosition(root, Float(control.point.x), Float(control.point.y), &hit)
        == .success,
      var node = hit
    else { return false }
    for _ in 0..<12 {
      var pid: pid_t = 0
      guard AXUIElementGetPid(node, &pid) == .success, pid == target.pid,
        attribute(node, kAXSubroleAttribute) as? String != "AXSecureTextField"
      else { return false }
      if CFEqual(node, control.element) { return true }
      if passiveChildrenOnly {
        guard let role = attribute(node, kAXRoleAttribute) as? String,
          passiveChild(role, labels: labels(node))
        else { return false }
      }
      guard let parent = attribute(node, kAXParentAttribute),
        CFGetTypeID(parent) == AXUIElementGetTypeID()
      else { return false }
      node = parent as! AXUIElement
    }
    return false
  }

  static func passiveChild(_ role: String, labels: [String]) -> Bool {
    ["AXStaticText", "AXGroup", "AXImage", "AXHeading", "AXGenericElement"].contains(role)
      && !labels.contains(where: RoutineInput.sensitive)
  }

  static func webAncestor(_ element: AXUIElement, pid: pid_t) -> AXUIElement? {
    var node = element
    for _ in 0..<36 {
      var owner: pid_t = 0
      guard AXUIElementGetPid(node, &owner) == .success, owner == pid else { return nil }
      AXUIElementSetMessagingTimeout(node, 0.04)
      if attribute(node, kAXRoleAttribute) as? String == "AXWebArea" { return node }
      guard let parent = attribute(node, kAXParentAttribute),
        CFGetTypeID(parent) == AXUIElementGetTypeID()
      else { return nil }
      node = parent as! AXUIElement
    }
    return nil
  }
  static func attribute(_ node: AXUIElement, _ name: String) -> CFTypeRef? {
    var value: CFTypeRef?
    guard AXUIElementCopyAttributeValue(node, name as CFString, &value) == .success else {
      return nil
    }
    return value
  }

  static func labels(_ node: AXUIElement) -> [String] {
    [kAXTitleAttribute, kAXDescriptionAttribute, kAXPlaceholderValueAttribute, kAXHelpAttribute]
      .compactMap { attribute(node, $0) as? String }
      .filter { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
  }

  /// A hit-tested child is a possible input location only. The advertised
  /// identity stays bound to the original element and its geometric center.
  static func controlID(
    _ target: Surface, role: String, title: String, center: CGPoint, url: URL?,
    pageURL: URL?, root: CFHashCode, element: CFHashCode, dialog: CFHashCode? = nil
  ) -> String {
    let identity =
      "\(target.identity)|\(role)|\(title)|\(center)|\(url?.absoluteString ?? "")|\(pageURL?.absoluteString ?? "")|\(root)|\(element)"
    let scoped = identity + (dialog.map { "|dialog:\($0)" } ?? "")
    return SHA256.hash(data: Data(scoped.utf8)).prefix(8).map { String(format: "%02x", $0) }
      .joined()
  }

  static func isDialog(_ role: String, subrole: String?, modal: Bool) -> Bool {
    modal || ["AXSheet", "AXDialog", "AXAlertDialog"].contains(role)
      || ["AXDialog", "AXSystemDialog", "AXApplicationDialog", "AXAlertDialog"].contains(
        subrole ?? "")
  }

  static func scoped(_ controls: [Control], dialogs: Set<CFHashCode>) -> [Control] {
    guard !dialogs.isEmpty else { return controls }
    guard dialogs.count == 1 else { return [] }
    return controls.filter { $0.dialog == dialogs.first }
  }

  static func ownsDialog(_ dialog: CFHashCode, element: AXUIElement) -> Bool {
    var node = element
    let until = ProcessInfo.processInfo.systemUptime + 0.12
    for _ in 0..<24 {
      guard ProcessInfo.processInfo.systemUptime < until,
        let parent = attribute(node, kAXParentAttribute),
        CFGetTypeID(parent) == AXUIElementGetTypeID()
      else { return false }
      node = parent as! AXUIElement
      if CFHash(node) == dialog {
        return isDialog(
          attribute(node, kAXRoleAttribute) as? String ?? "",
          subrole: attribute(node, kAXSubroleAttribute) as? String,
          modal: attribute(node, kAXModalAttribute) as? Bool == true)
      }
    }
    return false
  }

  enum Discovery { case all, focusedField, nearbyFields }

  static func visible(
    _ target: Surface, documentRoot: AXUIElement? = nil, discovery: Discovery = .all
  ) -> [Control] {
    guard AXIsProcessTrusted(), !IsSecureEventInputEnabled() else { return [] }
    let app = AXUIElementCreateApplication(target.pid)
    AXUIElementSetMessagingTimeout(app, 0.04)
    guard let root = attribute(app, kAXFocusedWindowAttribute),
      CFGetTypeID(root) == AXUIElementGetTypeID()
    else { return [] }
    let start = ProcessInfo.processInfo.systemUptime
    var queue: [AXUIElement] = [root as! AXUIElement]
    var pageURL: URL?
    if target.app == Chrome.bundle {
      // Never offer a toolbar or a tab from the browser chrome as page content.
      guard let page = documentRoot ?? document(target) else { return [] }
      queue = [page]
      pageURL = attribute(page, kAXURLAttribute) as? URL
      // A floating editor can be deeper than the bounded control walk. Seed
      // the same scan with visible fields without traversing the entire page.
      if discovery == .focusedField {
        guard
          let field = BrowserFields.focused(
            on: target, application: app, page: page, deadline: start + 0.07)
        else { return [] }
        queue.append(field)
      } else {
        queue += BrowserFields.visible(
          on: target, application: app, page: page,
          deadline: start + (discovery == .all ? 0.07 : 0.135))
      }
    }
    var found = [Control]()
    var owners = [Int: CFHashCode]()
    var dialogs = Set<CFHashCode>()
    var index = discovery == .all ? 0 : 1
    let roles = [
      "AXButton", "AXCheckBox", "AXRadioButton", "AXLink", "AXMenuButton", "AXPopUpButton",
      "AXDisclosureTriangle", "AXTab", "AXMenuItem",
    ]
    while index < min(360, queue.count), found.count < 48,
      ProcessInfo.processInfo.systemUptime - start < 0.25
    {
      let item = queue[index]
      var owner = owners[index]
      index += 1
      guard let role = attribute(item, kAXRoleAttribute) as? String else { continue }
      if discovery == .all,
        ["AXWindow", "AXSheet", "AXDialog", "AXGroup", "AXAlertDialog"].contains(role),
        isDialog(
          role, subrole: attribute(item, kAXSubroleAttribute) as? String,
          modal: attribute(item, kAXModalAttribute) as? Bool == true),
        attribute(item, "AXHidden") as? Bool != true,
        let bounds = BrowserFields.bounds(of: item), bounds.intersects(target.bounds)
      {
        owner = CFHash(item)
        dialogs.insert(CFHash(item))
      }
      let field = ["AXTextField", "AXTextArea", "AXComboBox"].contains(role)
      if roles.contains(role) || field {
        if field && attribute(item, kAXSubroleAttribute) as? String == "AXSecureTextField" {
          continue
        }
        let names = labels(item)
        let enabled = attribute(item, kAXEnabledAttribute) as? Bool
        guard let title = names.first,
          title.count <= 320,
          enabled != false,
          let pos = attribute(item, kAXPositionAttribute),
          let size = attribute(item, kAXSizeAttribute),
          CFGetTypeID(pos) == AXValueGetTypeID(), CFGetTypeID(size) == AXValueGetTypeID()
        else { continue }
        var p = CGPoint.zero
        var s = CGSize.zero
        guard AXValueGetValue(pos as! AXValue, .cgPoint, &p),
          AXValueGetValue(size as! AXValue, .cgSize, &s),
          s.width > 0, s.height > 0
        else { continue }
        let center = CGPoint(x: p.x + s.width / 2, y: p.y + s.height / 2)
        guard target.bounds.contains(center) else { continue }
        let url = role == "AXLink" ? attribute(item, kAXURLAttribute) as? URL : nil
        let id = controlID(
          target, role: role, title: title, center: center, url: url, pageURL: pageURL,
          root: CFHash(queue[0]), element: CFHash(item), dialog: role == "AXButton" ? owner : nil)
        if !found.contains(where: { $0.id == id }) {
          let host = Chrome.resultHost(page: pageURL, link: url)
          var kind = host == nil ? role : "AXSearchResult"
          if field {
            guard !names.contains(where: RoutineInput.sensitive) else { continue }
            let focused = attribute(item, kAXFocusedAttribute) as? Bool == true
            guard
              let fieldRole = FieldWriter.role(
                native: role, empty: FieldWriter.empty(item), focused: focused,
                browser: target.app == Chrome.bundle,
                safePage: pageURL.map(Chrome.safeLink) == true,
                comboCaret: role == "AXComboBox" ? RoutineInput.insertionPoint(item) : nil
              )
            else { continue }
            kind = fieldRole
          }
          let label = host.map { String(($0 + " · " + title).prefix(450)) } ?? title
          found.append(
            Control(
              id: id, role: kind, title: label, point: center, element: item,
              dialog: owner, enabled: enabled))
        }
      } else if discovery == .all && !["AXTextField", "AXTextArea", "AXStaticText"].contains(role) {
        var children: CFArray?
        if AXUIElementCopyAttributeValues(item, kAXChildrenAttribute as CFString, 0, 32, &children)
          == .success,
          let items = children as? [AXUIElement]
        {
          if let owner {
            for offset in items.indices { owners[queue.count + offset] = owner }
          }
          queue.append(contentsOf: items)
        }
      }
    }
    return scoped(found, dialogs: dialogs)
  }

  static func resolve(_ id: String, on target: Surface) async throws -> Control {
    let controls = await Task.detached { visible(target) }.value.filter { $0.id == id }
    try Task.checkCancellation()
    guard controls.count == 1 else { throw Failure("Control is no longer unique or visible") }
    return controls[0]
  }
}
