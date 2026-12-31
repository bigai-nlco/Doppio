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
  var panelField = false
  var windowAction: String?
  var sameListing = false

  // AppKit may finish a sheet dismissal synchronously inside AXPress.
  // Bound only the original call. A late or missing reply never permits a retry.
  func pressTimeout(foregroundButton: Bool) -> Float {
    foregroundButton && dialog != nil && role == "AXButton" && windowAction == nil ? 0.5 : 0.25
  }

  /// AX messaging timeouts belong to the element reference. A short scan
  /// budget must not turn a posted action into an apparent read timeout.
  /// The gate has already validated the target. Never retry a failed press.
  @MainActor func pressOnce(foregroundButton: Bool = false) -> Bool {
    guard
      AXUIElementSetMessagingTimeout(element, pressTimeout(foregroundButton: foregroundButton))
        == .success, !Task.isCancelled
    else {
      return false
    }
    return AXUIElementPerformAction(element, kAXPressAction as CFString) == .success
  }

  var json: Message {
    var data: Message = ["id": id, "role": role, "label": title]
    if dialog != nil && !panelField { data["modal"] = true }
    if let enabled { data["enabled"] = enabled }
    if let windowAction { data["window_action"] = windowAction }
    if sameListing { data["listing_peer"] = true }
    return data
  }
}

enum Accessibility {
  static func document(_ target: Surface) -> AXUIElement? {
    document(target, at: CGPoint(x: target.bounds.midX, y: target.bounds.midY))
  }

  static func document(_ target: Surface, at point: CGPoint) -> AXUIElement? {
    guard target.app == Chrome.bundle, target.bounds.contains(point) else { return nil }
    let app = AXUIElementCreateApplication(target.pid)
    AXUIElementSetMessagingTimeout(app, 0.05)
    var hit: AXUIElement?
    guard
      AXUIElementCopyElementAtPosition(app, Float(point.x), Float(point.y), &hit) == .success,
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

  private static let labelKeys = [
    kAXTitleAttribute, kAXDescriptionAttribute, kAXPlaceholderValueAttribute, kAXHelpAttribute,
  ]

  static func labels(_ node: AXUIElement) -> [String] {
    labelKeys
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
      || [
        "AXDialog", "AXSystemDialog", "AXApplicationDialog", "AXAlertDialog",
        "AXApplicationAlertDialog",
      ].contains(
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
    scan(target, documentRoot: documentRoot, discovery: discovery).controls
  }

  static func scan(
    _ target: Surface, documentRoot: AXUIElement? = nil, discovery: Discovery = .all,
    fieldPoint: CGPoint? = nil
  ) -> AXScan {
    guard DesktopAccess.canControl(target.app), !IsSecureEventInputEnabled() else {
      return .incomplete(.unavailable)
    }
    let start = ProcessInfo.processInfo.systemUptime
    let webDocument = target.app == Chrome.bundle && discovery == .all
    let reader = AXReader.native(pid: target.pid, deadline: start + (webDocument ? 0.48 : 0.25))
    let app = AXUIElementCreateApplication(target.pid)
    guard
      let window = try? reader.attributes(app, [kAXFocusedWindowAttribute])[
        kAXFocusedWindowAttribute],
      CFGetTypeID(window) == AXUIElementGetTypeID()
    else { return .incomplete(.readFailed) }
    var root = window as! AXUIElement
    var pageURL: URL?
    var seeds = [AXUIElement]()
    if target.app == Chrome.bundle {
      // Never offer browser chrome as page content. A scoped field probe
      // still has to match the exact document and requested opaque ID.
      guard let page = documentRoot ?? document(target),
        let pageInfo = try? reader.attributes(page, [kAXURLAttribute])
      else { return .incomplete(.readFailed) }
      root = page
      pageURL = pageInfo[kAXURLAttribute] as? URL
      if discovery == .nearbyFields, let fieldPoint {
        // Re-hit the original location. Neither a cached point nor a
        // matching name can substitute for the document-bound field ID.
        guard let hit = BrowserFields.named(at: fieldPoint, on: target),
          let owner = webAncestor(hit.element, pid: target.pid), CFEqual(owner, page)
        else { return .incomplete(.unavailable) }
        seeds = [hit.element]
      } else if discovery == .focusedField {
        guard
          let field = BrowserFields.focused(
            on: target, application: app, page: page, deadline: start + 0.07)
        else { return .incomplete(.unavailable) }
        seeds = [field]
      } else if discovery == .nearbyFields {
        seeds = BrowserFields.visible(
          on: target, application: app, page: page, deadline: start + 0.135)
      }
    }
    let result = scanTree(
      target, root: root, reader: reader, seeds: seeds,
      discovery: discovery, pageURL: pageURL)
    guard result.failure == nil else { return result }
    guard !Task.isCancelled, !IsSecureEventInputEnabled(), DesktopAccess.canControl(target.app),
      let current = try? reader.attributes(app, [kAXFocusedWindowAttribute])[
        kAXFocusedWindowAttribute],
      CFEqual(current, window)
    else { return .incomplete(.unavailable) }
    return ProcessInfo.processInfo.systemUptime < reader.deadline ? result : .incomplete(.deadline)
  }

  static func ownsWindowButton(_ control: Control, on target: Surface, attribute key: String)
    -> Bool
  {
    let app = AXUIElementCreateApplication(target.pid)
    AXUIElementSetMessagingTimeout(app, 0.05)
    guard let raw = attribute(app, kAXFocusedWindowAttribute),
      CFGetTypeID(raw) == AXUIElementGetTypeID()
    else { return false }
    let window = raw as! AXUIElement
    AXUIElementSetMessagingTimeout(window, 0.05)
    guard let button = attribute(window, key) else { return false }
    return CFEqual(button, control.element)
  }

  static func windowOperation(_ subrole: String?) -> String? {
    switch subrole {
    case kAXCloseButtonSubrole: return "close"
    case kAXMinimizeButtonSubrole: return "minimize"
    case kAXZoomButtonSubrole: return "zoom"
    default: return nil
    }
  }

  static func scanTree(
    _ target: Surface, root: AXUIElement, reader: AXReader,
    seeds: [AXUIElement] = [], discovery: Discovery = .all, pageURL: URL? = nil
  ) -> AXScan {
    let roles: Set<String> = [
      "AXButton", "AXCheckBox", "AXRadioButton", "AXLink", "AXMenuButton", "AXPopUpButton",
      "AXDisclosureTriangle", "AXTab", "AXMenuItem",
    ]
    var seen = Set<String>()
    // A hit-test seed has no ancestor context. It must never suppress
    // the document walk's copy of a field in a nested panel.
    let roots = discovery == .all ? [root] : seeds
    let webDocument = target.app == Chrome.bundle && discovery == .all
    return reader.walk(roots, in: target, limit: webDocument ? 128 : 48, webDocument: webDocument) {
      item, role, subrole, owner in
      let field = ["AXTextField", "AXTextArea", "AXComboBox"].contains(role)
      guard field || roles.contains(role) else {
        return discovery == .all && role != "AXStaticText" ? .descend : .skip
      }
      if discovery != .all && !field { return .skip }
      var keys = labelKeys + [kAXEnabledAttribute, kAXPositionAttribute, kAXSizeAttribute]
      if role == "AXLink" { keys.append(kAXURLAttribute) }
      let attrs = try reader.attributes(item, keys)
      let names = labelKeys.compactMap { attrs[$0] as? String }
        .filter { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
      let enabled = attrs[kAXEnabledAttribute] as? Bool
      // A native title-bar button may have no localized title. Its subrole,
      // never a document label, determines the capability bound into its ID.
      let windowAction =
        role == "AXButton" && !webDocument && owner == nil
        ? windowOperation(subrole) : nil
      // A native document can be an untitled, taller-than-window AXTextArea.
      // Expose it only as a focus hint, never as a destination for a named fill.
      let anonymous =
        role == "AXTextArea" && !webDocument && names.isEmpty
        && owner == nil && discovery == .all
      guard let title = names.first ?? windowAction ?? (anonymous ? "Document" : nil),
        title.count <= 320, enabled != false
      else {
        return .skip
      }
      let bounds = try AXReader.bounds(attrs)
      let rect = anonymous ? bounds.intersection(target.bounds) : bounds
      let center = CGPoint(x: rect.midX, y: rect.midY)
      guard rect.size.width > 0, rect.size.height > 0, target.bounds.contains(center) else {
        return .skip
      }
      let url = attrs[kAXURLAttribute] as? URL
      let scoped = field && discovery != .all && target.app == Chrome.bundle
      let container = scoped ? try reader.fieldPanel(item, root: root) : owner
      let id = controlID(
        target, role: windowAction.map { "window." + $0 } ?? role, title: title, center: center,
        url: url, pageURL: pageURL,
        root: CFHash(root), element: CFHash(item),
        dialog: role == "AXButton" || field ? container : nil)
      guard seen.insert(id).inserted else { return .skip }
      let host = Chrome.resultHost(page: pageURL, link: url)
      var kind = host == nil ? role : "AXSearchResult"
      if field {
        guard !names.contains(where: RoutineInput.sensitive) else { return .skip }
        var fieldKeys = [kAXSubroleAttribute, kAXFocusedAttribute, kAXNumberOfCharactersAttribute]
        if role == "AXComboBox" { fieldKeys.append(kAXSelectedTextRangeAttribute) }
        let state = try reader.attributes(item, fieldKeys)
        guard state[kAXSubroleAttribute] as? String != "AXSecureTextField" else {
          throw AXScanFailure.unavailable
        }
        var caret: Int?
        if let value = state[kAXSelectedTextRangeAttribute],
          CFGetTypeID(value) == AXValueGetTypeID()
        {
          var range = CFRange()
          if AXValueGetValue(value as! AXValue, .cfRange, &range) {
            caret = RoutineInput.caret(range)
          }
        }
        guard
          let fieldRole = FieldWriter.role(
            native: role, empty: state[kAXNumberOfCharactersAttribute] as? Int == 0,
            focused: state[kAXFocusedAttribute] as? Bool == true,
            browser: target.app == Chrome.bundle,
            safePage: pageURL.map(Chrome.safeLink) == true, comboCaret: caret)
        else { return .skip }
        if anonymous && fieldRole != "AXFocusedField" { return .skip }
        kind = fieldRole
      }
      let label = host.map { String(($0 + " · " + title).prefix(450)) } ?? title
      return .control(
        Control(
          id: id, role: kind, title: label, point: center, element: item,
          dialog: container, enabled: enabled, panelField: scoped && container != nil,
          windowAction: windowAction,
          sameListing: role == "AXLink" && Chrome.sameListing(page: pageURL, link: url)))
    }
  }

  static func resolve(_ id: String, on target: Surface, webPoint: CGPoint? = nil) async throws
    -> Control
  {
    let lookup = Task.detached { () -> [Control] in
      guard let webPoint else { return visible(target) }
      // Chrome resolves a point asynchronously. Start the existing document
      // lookup at the reviewed control so the full scan overlaps hit testing.
      // This local hint can never replace the document-scoped ID or final hit.
      guard let page = document(target, at: webPoint) else { return [] }
      return visible(target, documentRoot: page)
    }
    let controls = await withTaskCancellationHandler {
      await lookup.value
    } onCancel: {
      lookup.cancel()
    }
    try Task.checkCancellation()
    return try unique(id, in: controls, webPoint: webPoint)
  }

  static func unique(_ id: String, in controls: [Control], webPoint: CGPoint?) throws -> Control {
    let matches = controls.filter { $0.id == id }
    guard matches.count == 1, let item = matches.first, webPoint == nil || webPoint == item.point
    else { throw Failure("Control is no longer unique or visible") }
    return item
  }
}
