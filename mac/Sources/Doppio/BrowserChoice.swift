import AppKit
import Carbon

/// Local proof for a reversible choice. A model's coordinate alone is
/// insufficient. Bind it to the current document and the same hit control.
struct BrowserChoice {
  static let selectors: Set<String> = ["AXRadioButton", "AXListBoxOption", "AXRow"]
  let control: Control
  private let document: AXUIElement
  private let location: URL
  private let field: AXUIElement?

  // The mailbox is special because clicking an arbitrary action can release
  // or destroy a message. Its explicit send and replacement paths stay separate.
  private static let mailboxNavigation: Set<String> = [
    "back", "forward", "next", "previous", "more results", "show more", "search",
    "compose", "new message", "new document", "new item", "new tab", "play", "pause",
    "zoom in", "zoom out", "fit to screen", "first page", "last page", "next page",
    "previous page", "新建", "写邮件", "撰写", "返回", "前进", "下一页", "上一页", "搜索",
    "更多结果", "放大", "缩小", "播放", "暂停",
  ]
  private static let consequential = [
    "reset", "clear", "remove", "erase", "trash", "destroy", "archive", "replace",
    "disconnect", "connect account", "profile", "account", "log out", "logout", "sign up",
    "register", "subscribe", "unfollow", "join", "invite", "apply", "accept", "agree", "grant",
    "settings", "privacy", "permission", "enable", "billing", "upgrade", "order", "cart",
    "transfer", "deposit", "redeem", "place bet", "book now", "camera", "microphone",
    "upload", "export", "sync", "deliver", "release", "forward message", "reply", "notify",
    "重置", "清空", "移除", "销毁", "归档", "账户", "账号", "设置", "支付", "下单", "订阅", "接受",
    "注册", "权限", "隐私", "允许", "邀请", "同意", "转账", "摄像", "相机", "录音", "上传", "导出", "转发", "回复",
  ]
  private static let tools: Set<String> = [
    "selection", "hand", "rectangle", "ellipse", "diamond", "line", "arrow", "draw",
    "text", "pencil", "pen", "brush", "select", "矩形", "椭圆", "菱形", "直线", "箭头",
    "画笔", "选择", "文本", "文字",
  ]

  enum ReviewReason: String, Error {
    case document = "This page is outside the routine navigation scope."
    case control = "This control is outside the routine navigation scope."
    case sensitive = "This control may have a sensitive or lasting effect."
  }

  static func navigation(role: String, labels: [String], page: URL) -> Bool {
    reviewReason(role: role, labels: labels, page: page) == nil
  }

  static func reviewReason(role: String, labels: [String], page: URL) -> ReviewReason? {
    guard Chrome.safeLink(page) else { return .document }
    guard ["AXButton", "AXRadioButton"].contains(role), let title = labels.first,
      !title.isEmpty, title.count <= 320
    else { return .control }
    let name = title.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    guard !name.isEmpty else { return .control }
    guard !labels.contains(where: RoutineInput.sensitive), !Chrome.isSend(title),
      !labels.contains(where: { value in
        let folded = value.lowercased()
        return consequential.contains { folded.contains($0) }
      })
    else { return .sensitive }
    // Only used together with a live, scoped routine vote, exact identity,
    // ownership and a fresh hit-test. A page cannot mint this authority.
    if role == "AXButton" {
      if Chrome.isMailbox(page) { return mailboxNavigation.contains(name) ? nil : .control }
      guard !["yes", "ok", "continue", "proceed", "done", "确定", "继续", "完成"].contains(name)
      else { return .control }
      return nil
    }
    return Chrome.service(page) == "excalidraw" && page.fragment == nil && page.query == nil
      && (page.path.isEmpty || page.path == "/") && tools.contains(name) ? nil : .control
  }

  /// A semantic press starts with a control resolved from the current document.
  /// A text child under its center can have different labels and enabled state.
  /// Classify the actual control. The final hit still has to belong to it.
  static func named(_ item: Control, on surface: Surface) throws -> Self {
    guard surface.app == Chrome.bundle, !item.id.isEmpty,
      item.role == "AXButton" || item.role == "AXRadioButton",
      !IsSecureEventInputEnabled(), let page = Accessibility.document(surface),
      let owner = Accessibility.webAncestor(item.element, pid: surface.pid), CFEqual(owner, page),
      let url = Accessibility.attribute(page, kAXURLAttribute) as? URL,
      Accessibility.attribute(item.element, kAXRoleAttribute) as? String == item.role,
      Accessibility.attribute(item.element, kAXEnabledAttribute) as? Bool != false,
      let bounds = BrowserFields.bounds(of: item.element)
    else { throw Failure("View changed before dispatch") }
    let labels = Accessibility.labels(item.element)
    let center = CGPoint(x: bounds.midX, y: bounds.midY)
    guard center == item.point, surface.bounds.contains(center), labels.first == item.title,
      item.id
        == Accessibility.controlID(
          surface, role: item.role, title: item.title, center: center, url: nil, pageURL: url,
          root: CFHash(page), element: CFHash(item.element),
          dialog: item.role == "AXButton" ? item.dialog : nil),
      item.dialog.map({ Accessibility.ownsDialog($0, element: item.element) }) ?? true
    else { throw Failure("View changed before dispatch") }
    if let reason = reviewReason(role: item.role, labels: labels, page: url) { throw reason }
    return Self(control: item, document: page, location: url, field: nil)
  }

  static func suggestion(
    role: String, parent: String, fieldRole: String, expanded: Bool, linked: Bool
  ) -> Bool {
    guard linked, expanded, ["AXListBoxOption", "AXRow"].contains(role),
      parent == "AXList" || parent == "AXListBox"
    else { return false }
    return fieldRole == "AXComboBox" || fieldRole == "AXTextField"
  }

  static func viewport(_ data: Message, on surface: Surface) -> Bool {
    guard surface.app == Chrome.bundle, data.count == 4, data["op"] as? String == "scroll",
      let lines = data["lines"] as? Int, (-12...12).contains(lines), lines != 0,
      let point = surface.point(data), let hit = Chrome.webTarget(point, on: surface),
      !hit.send, Chrome.safeLink(hit.page), let page = Accessibility.document(surface),
      Accessibility.attribute(page, kAXURLAttribute) as? URL == hit.page,
      !IsSecureEventInputEnabled(), Surface.front() == surface
    else { return false }
    return true
  }

  private static func ownsList(_ field: AXUIElement, _ list: AXUIElement) -> Bool {
    if let parent = Accessibility.attribute(list, kAXParentAttribute), CFEqual(parent, field) {
      return true
    }
    guard
      let related = Accessibility.attribute(field, kAXLinkedUIElementsAttribute) as? [AXUIElement]
    else { return false }
    return related.prefix(16).contains { CFEqual($0, list) }
  }

  static func at(_ point: CGPoint, on surface: Surface) -> Self? {
    guard surface.app == Chrome.bundle, surface.bounds.contains(point),
      !IsSecureEventInputEnabled(), let page = Accessibility.document(surface),
      let url = Accessibility.attribute(page, kAXURLAttribute) as? URL, Chrome.safeLink(url),
      let area = Chrome.webTarget(point, on: surface), area.page == url, !area.send
    else { return nil }
    let root = AXUIElementCreateSystemWide()
    AXUIElementSetMessagingTimeout(root, 0.04)
    var hit: AXUIElement?
    guard AXUIElementCopyElementAtPosition(root, Float(point.x), Float(point.y), &hit) == .success,
      var node = hit
    else { return nil }
    for _ in 0..<9 {
      var pid: pid_t = 0
      guard AXUIElementGetPid(node, &pid) == .success, pid == surface.pid,
        let role = Accessibility.attribute(node, kAXRoleAttribute) as? String,
        Accessibility.attribute(node, kAXSubroleAttribute) as? String != "AXSecureTextField",
        Accessibility.attribute(node, kAXEnabledAttribute) as? Bool != false,
        let parent = Accessibility.attribute(node, kAXParentAttribute),
        CFGetTypeID(parent) == AXUIElementGetTypeID()
      else { return nil }
      let container = parent as! AXUIElement
      if role == "AXButton" || selectors.contains(role) {
        let labels = Accessibility.labels(node)
        guard let label = labels.first, !labels.contains(where: RoutineInput.sensitive),
          !Chrome.isSend(label), let owner = Accessibility.webAncestor(node, pid: pid),
          CFEqual(owner, page), BrowserFields.bounds(of: node)?.contains(point) == true
        else { return nil }
        var field: AXUIElement?
        if !navigation(role: role, labels: labels, page: url) {
          guard let focus = FieldWriter.currentFocus(surface),
            let form = Accessibility.webAncestor(focus, pid: pid), CFEqual(form, page),
            !Accessibility.labels(focus).contains(where: RoutineInput.sensitive),
            Accessibility.attribute(focus, kAXSubroleAttribute) as? String != "AXSecureTextField",
            let fieldRole = Accessibility.attribute(focus, kAXRoleAttribute) as? String,
            let parentRole = Accessibility.attribute(container, kAXRoleAttribute) as? String,
            suggestion(
              role: role, parent: parentRole, fieldRole: fieldRole,
              expanded: Accessibility.attribute(focus, kAXExpandedAttribute) as? Bool == true,
              linked: ownsList(focus, container))
          else { return nil }
          field = focus
        }
        let control = Control(id: "", role: role, title: label, point: point, element: node)
        return Self(control: control, document: page, location: url, field: field)
      }
      guard ["AXStaticText", "AXGroup", "AXImage", "AXHeading"].contains(role)
      else { return nil }
      node = container
    }
    return nil
  }

  func matches(_ surface: Surface) -> Bool {
    if !control.id.isEmpty {
      guard let other = try? Self.named(control, on: surface) else { return false }
      return other.location == location && CFEqual(other.document, document)
    }
    guard let other = Self.at(control.point, on: surface),
      other.location == location, CFEqual(other.document, document),
      other.control.title == control.title, other.control.role == control.role,
      CFEqual(other.control.element, control.element)
    else { return false }
    if let field { return other.field.map { CFEqual(field, $0) } ?? false }
    return other.field == nil
  }
}
