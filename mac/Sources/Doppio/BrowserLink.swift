import AppKit
import Carbon

enum LinkRefusal: String, Error {
  case document = "link_document"
  case identity = "link_identity"
  case hit = "link_hit"
  case unavailable = "link_unavailable"
}

/// A foreground web link is bound to one page, one AX element, and one
/// locally proven hit. Neither the URL nor the hit point is sent to a model.
struct BrowserLink {
  struct Identity: Equatable {
    private let surface: Surface
    private let destination: URL?

    func arrived(at page: URL?, on current: Surface) -> Bool {
      surface == current && destination != nil && destination == page
    }
    let id: String
    let role: String
    let label: String
    let bounds: CGRect

    init?(
      surface: Surface, labels: [String], bounds: CGRect, url: URL, page: URL,
      root: CFHashCode, element: CFHashCode
    ) {
      let center = CGPoint(x: bounds.midX, y: bounds.midY)
      guard surface.app == Chrome.bundle, surface.bounds.contains(center),
        bounds.width > 0, bounds.height > 0,
        let title = labels.first, !title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
        title.count <= 320, !labels.contains(where: RoutineInput.sensitive),
        Chrome.safeLink(page), Chrome.safeLink(url)
      else { return nil }
      let host = Chrome.resultHost(page: page, link: url)
      self.surface = surface
      destination = url != page ? url : nil
      role = host == nil ? "AXLink" : "AXSearchResult"
      label = host.map { String(($0 + " · " + title).prefix(450)) } ?? title
      id = Accessibility.controlID(
        surface, role: "AXLink", title: title, center: center, url: url, pageURL: page,
        root: root, element: element)
      self.bounds = bounds
    }

    func accepts(_ action: Message, point: CGPoint, on surface: Surface) -> Bool {
      guard self.surface == surface, bounds.contains(point), surface.bounds.contains(point)
      else { return false }
      switch action["op"] as? String {
      case "press": return action.count == 2 && action["id"] as? String == id
      case "click":
        return action.count == 4 && action["button"] as? String == "left"
          && ["x", "y"].allSatisfy {
            guard let value = action[$0] as? NSNumber else { return false }
            return CFGetTypeID(value) != CFBooleanGetTypeID()
          }
          && surface.point(action) == point
      default: return false
      }
    }
  }

  let identity: Identity
  let browserOwned: Bool
  let point: CGPoint
  private let element: AXUIElement
  private let page: AXUIElement

  static func isLink(_ role: String) -> Bool { role == "AXLink" || role == "AXSearchResult" }

  private static let content = [
    "AXHeading", "AXStaticText", "AXImage", "AXGroup", "AXGenericElement",
  ]

  /// A wrapped link can enclose whitespace, a sibling link, or a menu button.
  /// Probe labels first. A probe never moves the cursor or dispatches input.
  static func hitPoint(
    bounds: CGRect, window: CGRect, children: [(role: String, rect: CGRect)],
    owns: (CGPoint) -> Bool
  ) -> CGPoint? {
    let visible = bounds.intersection(window)
    guard !visible.isEmpty else { return nil }
    var points: [CGPoint] = []
    func add(_ rect: CGRect, x: CGFloat = 0.5, y: CGFloat = 0.5) {
      let area = visible.intersection(rect)
      guard !area.isEmpty else { return }
      let point = CGPoint(x: area.minX + area.width * x, y: area.minY + area.height * y)
      if visible.contains(point), !points.contains(point) { points.append(point) }
    }
    for role in content {
      for child in children.prefix(16) where child.role == role {
        add(child.rect)
        if points.count >= 7 { break }
      }
      if points.count >= 7 { break }
    }
    add(visible)
    add(visible, x: 0.2, y: 0.25)
    add(visible, x: 0.8, y: 0.25)
    add(visible, x: 0.2, y: 0.75)
    add(visible, x: 0.8, y: 0.75)
    return points.first(where: owns)
  }

  private static func children(
    of link: AXUIElement, pid: pid_t, until deadline: TimeInterval
  ) -> [(String, CGRect)] {
    var pending = [(link, 0)]
    var found = [(String, CGRect)]()
    var index = 0
    var budget = 16
    while index < pending.count, budget > 0,
      ProcessInfo.processInfo.systemUptime < deadline
    {
      let (parent, depth) = pending[index]
      index += 1
      guard depth < 3 else { continue }
      var values: CFArray?
      guard
        AXUIElementCopyAttributeValues(
          parent, kAXChildrenAttribute as CFString, 0, min(8, budget), &values)
          == .success, let nodes = values as? [AXUIElement]
      else { continue }
      for node in nodes {
        guard budget > 0, ProcessInfo.processInfo.systemUptime < deadline else { return found }
        budget -= 1
        var owner: pid_t = 0
        guard AXUIElementGetPid(node, &owner) == .success, owner == pid else { continue }
        AXUIElementSetMessagingTimeout(node, 0.025)
        guard let role = Accessibility.attribute(node, kAXRoleAttribute) as? String,
          content.contains(role)
        else { continue }
        if let rect = BrowserFields.bounds(of: node) { found.append((role, rect)) }
        if role != "AXStaticText" && role != "AXImage" { pending.append((node, depth + 1)) }
      }
    }
    return found
  }

  /// Stop at the nearest actionable ancestor. An intervening button, field,
  /// secure element or another link must never be mistaken for the parent.
  private static func hit(_ point: CGPoint, on surface: Surface) -> AXUIElement? {
    guard surface.bounds.contains(point) else { return nil }
    let root = AXUIElementCreateSystemWide()
    AXUIElementSetMessagingTimeout(root, 0.04)
    var hit: AXUIElement?
    guard AXUIElementCopyElementAtPosition(root, Float(point.x), Float(point.y), &hit) == .success,
      var node = hit
    else { return nil }
    for _ in 0..<10 {
      var pid: pid_t = 0
      guard AXUIElementGetPid(node, &pid) == .success, pid == surface.pid else { return nil }
      AXUIElementSetMessagingTimeout(node, 0.025)
      guard let role = Accessibility.attribute(node, kAXRoleAttribute) as? String,
        role == "AXLink" || content.contains(role),
        Accessibility.attribute(node, kAXSubroleAttribute) as? String != "AXSecureTextField",
        Accessibility.attribute(node, kAXEnabledAttribute) as? Bool != false,
        !Accessibility.labels(node).contains(where: RoutineInput.sensitive)
      else { return nil }
      if role == "AXLink" { return node }
      guard let parent = Accessibility.attribute(node, kAXParentAttribute),
        CFGetTypeID(parent) == AXUIElementGetTypeID()
      else { return nil }
      node = parent as! AXUIElement
    }
    return nil
  }

  private static func read(
    _ element: AXUIElement, page: AXUIElement, on surface: Surface
  ) -> Identity? {
    guard let owner = Accessibility.webAncestor(element, pid: surface.pid), CFEqual(owner, page),
      Accessibility.attribute(element, kAXRoleAttribute) as? String == "AXLink",
      Accessibility.attribute(element, kAXEnabledAttribute) as? Bool != false,
      let bounds = BrowserFields.bounds(of: element),
      let source = Accessibility.attribute(page, kAXURLAttribute) as? URL,
      let link = Accessibility.attribute(element, kAXURLAttribute) as? URL
    else { return nil }
    return Identity(
      surface: surface, labels: Accessibility.labels(element), bounds: bounds, url: link,
      page: source, root: CFHash(page), element: CFHash(element))
  }

  static func resolve(
    _ action: Message, control: Control? = nil, on surface: Surface
  ) async throws -> Self {
    let browserOwned = ChromeBridge.available
    let result = try await Task.detached(priority: .userInitiated) { () throws -> Self in
      guard surface.app == Chrome.bundle, !IsSecureEventInputEnabled(),
        (control == nil ? "click" : "press") == action["op"] as? String,
        let page = Accessibility.document(surface)
      else { throw LinkRefusal.document }
      guard
        let element = control?.element ?? surface.point(action).flatMap({ hit($0, on: surface) }),
        let identity = read(element, page: page, on: surface)
      else { throw LinkRefusal.unavailable }
      let point: CGPoint
      if let control {
        guard control.id == identity.id, control.role == identity.role,
          control.title == identity.label
        else { throw LinkRefusal.identity }
        if browserOwned {
          // Only a proposal. Chrome must bind this exact destination to a
          // visible DOM target and hit-test it again before pointer down.
          point = CGPoint(x: identity.bounds.midX, y: identity.bounds.midY)
        } else {
          let start = ProcessInfo.processInfo.systemUptime
          let owned = hitPoint(
            bounds: identity.bounds, window: surface.bounds,
            children: children(of: element, pid: surface.pid, until: start + 0.065)
          ) { point in
            guard ProcessInfo.processInfo.systemUptime < start + 0.18,
              let candidate = hit(point, on: surface)
            else { return false }
            return CFEqual(candidate, element)
          }
          guard let owned else { throw LinkRefusal.hit }
          point = owned
        }
      } else {
        guard let requested = surface.point(action) else { throw LinkRefusal.hit }
        point = requested
      }
      guard identity.accepts(action, point: point, on: surface) else { throw LinkRefusal.identity }
      return Self(
        identity: identity, browserOwned: browserOwned, point: point, element: element, page: page)
    }.value
    try Task.checkCancellation()
    return result
  }

  /// Recheck after any review and immediately before the single click.
  func resource(on surface: Surface) -> URL? {
    guard failure(on: surface) == nil,
      let source = Accessibility.attribute(page, kAXURLAttribute) as? URL,
      let link = Accessibility.attribute(element, kAXURLAttribute) as? URL,
      Chrome.safeLink(source), Chrome.safeLink(link),
      source.host?.lowercased() == link.host?.lowercased(), link.query == nil, link.fragment == nil
    else { return nil }
    return link
  }

  func destination(on surface: Surface) -> URL? {
    guard browserOwned, let current = Accessibility.document(surface), CFEqual(current, page),
      Self.read(element, page: current, on: surface) == identity,
      let url = Accessibility.attribute(element, kAXURLAttribute) as? URL, Chrome.safeLink(url)
    else { return nil }
    return url
  }

  func failure(on surface: Surface) -> LinkRefusal? {
    guard !browserOwned else { return .unavailable }
    guard let current = Accessibility.document(surface), CFEqual(current, page)
    else { return .document }
    guard let web = Chrome.webTarget(point, on: surface), !web.send else { return .unavailable }
    guard Accessibility.attribute(current, kAXURLAttribute) as? URL == web.page
    else { return .document }
    guard Self.read(element, page: current, on: surface) == identity else { return .identity }
    guard let hit = Self.hit(point, on: surface), CFEqual(hit, element) else { return .hit }
    return nil
  }
}
