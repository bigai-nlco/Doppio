import AppKit

/// An independent model vote can narrow, never extend, what the Mac can do
/// without another interaction. Unknown controls cannot inherit a routine grant.
enum RoutineInput {
  struct Target {
    var role: String
    var label: String
    var webLink = false
    var editable = false
    var emptySelection = false
    var ordinaryWebControl = false
    // Set only by DoubleClick after excluding actionable ancestors.
    var passiveText = false
  }

  /// The OS must identify the same control as a standard button on the focused
  /// window. Matching an app-supplied title or an in-document button never suffices.
  static func allowsWindowButton(
    _ action: Message, control: Control, on surface: Surface,
    matches: (String) -> Bool
  ) -> Bool {
    guard action["op"] as? String == "press", action["id"] as? String == control.id,
      control.role == "AXButton", control.enabled == true, control.dialog == nil,
      surface.app != Chrome.bundle, surface.app != "com.apple.PhotoBooth",
      surface.bounds.contains(control.point), !sensitive(control.title)
    else { return false }
    switch control.windowAction {
    case "close": return matches(kAXCloseButtonAttribute)
    case "minimize": return matches(kAXMinimizeButtonAttribute)
    case "zoom": return matches(kAXZoomButtonAttribute)
    default: return false
    }
  }

  static func allows(_ action: Message, app: String, target: Target? = nil) -> Bool {
    guard let op = action["op"] as? String else { return false }
    switch op {
    case "open":
      guard let key = action["target"] as? String else { return false }
      return key != "photobooth"
    case "search":
      return (try? Chrome.search(action)) != nil
    case "play": return app == Chrome.bundle
    case "video", "scan": return app == "com.apple.QuickTimePlayerX"
    case "key":
      guard let key = action["key"] as? String, let mods = action["modifiers"] as? [String]
      else { return false }
      if ["pageup", "pagedown"].contains(key) { return mods.isEmpty }
      if mods == ["cmd"] {
        return ["f", "plus", "minus"].contains(key)
          || (key == "t" && app == Chrome.bundle)
          || (key == "n" && ["com.apple.TextEdit", "com.apple.Notes"].contains(app))
      }
      if app == "com.apple.calculator", mods.isEmpty,
        key.range(of: #"^([0-9]|enter|period|minus|plus|slash)$"#, options: .regularExpression)
          != nil
      {
        return true
      }
      return (mods.isEmpty || mods == ["shift"])
        && ["tab", "up", "down", "left", "right", "home", "end"].contains(key)
    case "press", "click", "type":
      guard let target, !sensitive(target.label), app != "com.apple.PhotoBooth" else {
        return false
      }
      if op == "type" {
        guard let text = action["text"] as? String, target.editable, target.emptySelection,
          !text.isEmpty, text.count <= 2000, text.rangeOfCharacter(from: .controlCharacters) == nil
        else { return false }
        return true
      }
      if op == "click" {
        switch action["button"] as? String {
        case "double":
          return (target.editable && ["AXTextArea", "AXTextField"].contains(target.role))
            || (target.passiveText && target.role == "AXStaticText")
        case "left": break
        default: return false
        }
      }
      if target.editable || target.role == "AXTab" { return true }
      if target.role == "AXLink" { return target.webLink }
      if app == Chrome.bundle, target.ordinaryWebControl {
        return !target.label.isEmpty && ["AXButton", "AXRadioButton"].contains(target.role)
      }
      if app == Chrome.bundle { return false }
      guard target.role == "AXButton", !target.label.isEmpty else { return false }
      return app == "com.apple.calculator"
        || [
          "back", "forward", "compose", "new message", "写邮件", "撰写", "返回", "前进",
          "next", "previous", "play", "pause", "search", "搜索", "下一页", "上一页",
        ]
        .contains(target.label.lowercased())
    default: return false
    }
  }

  static func sensitive(_ value: String) -> Bool {
    let label = value.lowercased()
    return [
      "send", "post", "submit", "share", "publish", "confirm", "allow", "purchase",
      "buy", "checkout", "delete", "discard", "overwrite", "save", "replace", "install",
      "download", "pay", "record", "capture", "password", "security", "verification",
      "address and search", "sign in", "log in", "sign out", "signout", "logout", "unsubscribe",
      "authorize",
      "发送", "提交", "确认", "删除", "同意", "付款", "购买", "密码", "录像", "保存",
      "地址栏", "登录", "授权", "下载", "覆盖", "分享", "发布", "验证码",
    ].contains {
      label.contains($0)
    }
  }

  // A nonactivating command panel can temporarily own system focus. A
  // process-directed event can still target the foreground app's own editor.
  // Never redirect input across two fields, two apps, or to the panel.
  static func panelHandoff(owner: pid_t, panel: pid_t, sameField: Bool, front: Bool) -> Bool {
    owner > 0 && owner == panel && sameField && front
  }

  static func inspect(
    _ surface: Surface, at point: CGPoint?, expecting field: AXUIElement? = nil
  ) -> Target? {
    let root = AXUIElementCreateSystemWide()
    AXUIElementSetMessagingTimeout(root, 0.06)
    var hit: AXUIElement?
    if let point {
      guard surface.bounds.contains(point),
        AXUIElementCopyElementAtPosition(root, Float(point.x), Float(point.y), &hit) == .success
      else { return nil }
    } else if let focused = Accessibility.attribute(root, kAXFocusedUIElementAttribute),
      CFGetTypeID(focused) == AXUIElementGetTypeID()
    {
      hit = (focused as! AXUIElement)
    }
    guard var node = hit else { return nil }
    if let field, !CFEqual(field, node) {
      var owner: pid_t = 0
      guard point == nil, surface.app == Chrome.bundle,
        AXUIElementGetPid(node, &owner) == .success,
        panelHandoff(
          owner: owner, panel: ProcessInfo.processInfo.processIdentifier,
          sameField: FieldWriter.ownsFocus(field, target: surface),
          front: Surface.front() == surface),
        Accessibility.attribute(field, kAXFocusedAttribute) as? Bool == true,
        let page = Accessibility.webAncestor(field, pid: surface.pid),
        let current = Accessibility.document(surface), CFEqual(current, page)
      else { return nil }
      node = field
    }
    for _ in 0..<9 {
      var pid: pid_t = 0
      guard AXUIElementGetPid(node, &pid) == .success, pid == surface.pid else { return nil }
      AXUIElementSetMessagingTimeout(node, 0.035)
      guard let role = Accessibility.attribute(node, kAXRoleAttribute) as? String,
        Accessibility.attribute(node, kAXSubroleAttribute) as? String != "AXSecureTextField",
        Accessibility.attribute(node, kAXEnabledAttribute) as? Bool != false
      else { return nil }
      let label = Accessibility.labels(node)
      if label.contains(where: sensitive) { return nil }
      if ["AXButton", "AXLink", "AXTab", "AXTextArea", "AXTextField", "AXComboBox"].contains(role)
        || BrowserChoice.selectors.contains(role)
      {
        let url = Accessibility.attribute(node, kAXURLAttribute) as? URL
        let safeLink = url.map { Chrome.safeLink($0) } ?? false
        let text = ["AXTextArea", "AXTextField", "AXComboBox"].contains(role)
        if text && (surface.app == Chrome.bundle || surface.app == "com.apple.Safari") {
          // Browser chrome (including the omnibox) is never a draft.
          guard Accessibility.webAncestor(node, pid: pid) != nil else { return nil }
        }
        var result = Target(
          role: role, label: label.first ?? "", webLink: safeLink, editable: text,
          emptySelection: text && point == nil && insertionPoint(node) != nil)
        if surface.app == Chrome.bundle, point != nil,
          role == "AXButton" || role == "AXRadioButton",
          let page = Accessibility.webAncestor(node, pid: pid),
          let url = Accessibility.attribute(page, kAXURLAttribute) as? URL
        {
          result.ordinaryWebControl = BrowserChoice.navigation(role: role, labels: label, page: url)
        }
        return result
      }
      if point == nil || role == "AXWebArea" { return nil }
      guard let parent = Accessibility.attribute(node, kAXParentAttribute),
        CFGetTypeID(parent) == AXUIElementGetTypeID()
      else { return nil }
      node = parent as! AXUIElement
    }
    return nil
  }

  // Do not retrieve the user's selected text. Unknown selection state requires review.
  static func insertionPoint(_ node: AXUIElement) -> Int? {
    selectedRange(node).flatMap(caret)
  }

  static func selectedRange(_ node: AXUIElement) -> CFRange? {
    guard let value = Accessibility.attribute(node, kAXSelectedTextRangeAttribute),
      CFGetTypeID(value) == AXValueGetTypeID()
    else { return nil }
    var selection = CFRange()
    guard AXValueGetValue(value as! AXValue, .cfRange, &selection),
      selection.location >= 0, selection.length >= 0,
      selection.location < Int.max - selection.length
    else { return nil }
    return selection
  }

  static func caret(_ range: CFRange) -> Int? {
    range.location >= 0 && range.length == 0 ? range.location : nil
  }
}
