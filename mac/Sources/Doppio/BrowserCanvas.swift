import AppKit
import Carbon
import CryptoKit

/// A one-use binding to an inert web drawing surface. It never conveys
/// permission for a general click, a text edit, or a modified shortcut.
final class BrowserCanvas {
  enum Gesture: Equatable {
    case tool(String)
    case drag([CGPoint])

    init?(_ data: Message, on surface: Surface) {
      guard surface.app == Chrome.bundle, !surface.bounds.isEmpty else { return nil }
      switch data["op"] as? String {
      case "key":
        guard data.count == 3, let key = data["key"] as? String,
          ["r", "d", "o", "a", "l", "p"].contains(key),
          let modifiers = data["modifiers"] as? [String], modifiers.isEmpty
        else { return nil }
        self = .tool(key)
      case "drag":
        func point(_ raw: Message) -> CGPoint? {
          for key in ["x", "y"] {
            guard let value = raw[key] as? NSNumber, CFGetTypeID(value) != CFBooleanGetTypeID(),
              value.doubleValue.isFinite
            else { return nil }
          }
          return surface.point(raw)
        }
        guard data.count == 4, let end = data["end"] as? Message, end.count == 2,
          let a = point(data), let b = point(end)
        else { return nil }
        let dx = b.x - a.x
        let dy = b.y - a.y
        let length = hypot(dx, dy)
        guard (6...1920).contains(length) else { return nil }
        // Use the exact same samples for ownership and dispatch. An even
        // number of segments keeps the midpoint in every path.
        let count = max(4, 2 * Int(ceil(length / 40)))
        var path = [a]
        for i in 1..<count {
          let t = CGFloat(i) / CGFloat(count)
          path.append(CGPoint(x: a.x + t * dx, y: a.y + t * dy))
        }
        self = .drag(path + [b])
      default: return nil
      }
    }

    func permits(_ url: URL) -> Bool {
      guard Chrome.safeLink(url), !Chrome.isMailbox(url), url.query == nil, url.fragment == nil,
        let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
        !parts.percentEncodedPath.contains("%")
      else { return false }
      if Chrome.service(url) == "excalidraw" {
        return parts.path.isEmpty || parts.path == "/"
      }
      guard case .drag = self else { return false }
      let location = (url.host ?? "") + "/" + url.path
      return !["collab", "room", "session", "invite", "team", "shared", "meeting", "live"]
        .contains { location.lowercased().contains($0) }
    }

    func ownsPath(in canvas: CGRect, window: CGRect, hit: (CGPoint) -> Bool) -> Bool {
      let visible = canvas.intersection(window)
      guard visible.width >= 64, visible.height >= 64 else { return false }
      let center = CGPoint(x: visible.midX, y: visible.midY)
      guard hit(center) else { return false }
      if case .drag(let path) = self {
        return path.allSatisfy { visible.contains($0) && hit($0) }
      }
      return true
    }
  }

  /// Chromium exposes HTML canvas as AXImage. A name, size, or the drawing
  /// site's origin alone cannot turn an ordinary image into a drawing target.
  static func isCanvas(
    role: String, subrole: String?, description: String?, classes: [String], page: URL
  ) -> Bool {
    if role == "AXCanvas" { return true }
    guard role == "AXImage" || role == "AXGroup" else { return false }
    if ["axcanvas", "axhtmlcanvas"].contains(subrole?.lowercased() ?? "") { return true }
    if ["canvas", "drawing canvas", "web canvas", "画布", "畫布"]
      .contains(description?.lowercased() ?? "")
    {
      return true
    }
    // Only the registered Excalidraw site has a known interactive canvas
    // layer. Do not mistake its static backing layer for the input surface.
    return Chrome.service(page) == "excalidraw" && classes.contains("interactive")
      && classes.contains { $0 == "canvas" || $0.hasSuffix("__canvas") }
  }

  /// These are structural AX attributes, never the contents of a field.
  static func inert(
    role: String, subrole: String?, enabled: Bool?, modal: Bool?, editable: Bool?
  ) -> Bool {
    guard
      ["AXGroup", "AXGenericElement", "AXScrollArea", "AXWebArea", "AXCanvas", "AXImage"]
        .contains(role), enabled != false, modal != true, editable != true
    else { return false }
    let kind = subrole?.lowercased() ?? ""
    return !["dialog", "alert", "toolbar", "menu", "popover", "sheet", "secure", "editable"]
      .contains { kind.contains($0) }
  }

  private struct Proof {
    let page: AXUIElement
    let canvas: AXUIElement
    let focus: AXUIElement
    let address: SHA256.Digest
    let bounds: CGRect

    func matches(_ other: Self) -> Bool {
      CFEqual(page, other.page) && CFEqual(canvas, other.canvas) && CFEqual(focus, other.focus)
        && address == other.address && bounds == other.bounds
    }

    /// Hover can raise a menu between the initial probe and mouse-down.
    /// Check the live hit and page again for each movement, never re-route it.
    func owns(_ point: CGPoint, root: AXUIElement) -> Bool {
      var hit: AXUIElement?
      guard
        AXUIElementCopyElementAtPosition(root, Float(point.x), Float(point.y), &hit) == .success,
        let hit, CFEqual(hit, canvas),
        let source = Accessibility.attribute(page, kAXURLAttribute) as? URL,
        SHA256.hash(data: Data(source.absoluteString.utf8)) == address
      else { return false }
      return true
    }
  }

  private let surface: Surface
  private let gesture: Gesture
  private let proof: Proof
  @MainActor private var consumed = false

  private init(surface: Surface, gesture: Gesture, proof: Proof) {
    self.surface = surface
    self.gesture = gesture
    self.proof = proof
  }

  private static func element(_ node: AXUIElement, _ key: String) -> AXUIElement? {
    guard let value = Accessibility.attribute(node, key),
      CFGetTypeID(value) == AXUIElementGetTypeID()
    else { return nil }
    return (value as! AXUIElement)
  }

  private static func proof(_ gesture: Gesture, on surface: Surface) -> Proof? {
    let deadline = ProcessInfo.processInfo.systemUptime + 0.25
    func live() -> Bool {
      !Task.isCancelled && !IsSecureEventInputEnabled()
        && ProcessInfo.processInfo.systemUptime < deadline
    }
    func owned(_ node: AXUIElement) -> Bool {
      var pid: pid_t = 0
      guard live(), AXUIElementGetPid(node, &pid) == .success, pid == surface.pid else {
        return false
      }
      AXUIElementSetMessagingTimeout(node, 0.02)
      return true
    }
    let root = AXUIElementCreateSystemWide()
    AXUIElementSetMessagingTimeout(root, 0.03)
    func hit(_ p: CGPoint) -> AXUIElement? {
      var node: AXUIElement?
      guard live(), surface.bounds.contains(p),
        AXUIElementCopyElementAtPosition(root, Float(p.x), Float(p.y), &node) == .success,
        let node, owned(node)
      else { return nil }
      return node
    }

    let app = AXUIElementCreateApplication(surface.pid)
    AXUIElementSetMessagingTimeout(app, 0.025)
    guard live(), let window = element(app, kAXFocusedWindowAttribute), owned(window),
      Accessibility.attribute(window, kAXModalAttribute) as? Bool != true,
      (Accessibility.attribute(window, "AXSheets") as? [AXUIElement])?.isEmpty != false,
      let page = Accessibility.document(surface), owned(page),
      let url = Accessibility.attribute(page, kAXURLAttribute) as? URL, gesture.permits(url),
      let focus = element(root, kAXFocusedUIElementAttribute), owned(focus),
      let canvas = hit(CGPoint(x: surface.bounds.midX, y: surface.bounds.midY)),
      let role = Accessibility.attribute(canvas, kAXRoleAttribute) as? String,
      isCanvas(
        role: role, subrole: Accessibility.attribute(canvas, kAXSubroleAttribute) as? String,
        description: Accessibility.attribute(canvas, kAXRoleDescriptionAttribute) as? String,
        classes: Accessibility.attribute(canvas, "AXDOMClassList") as? [String] ?? [], page: url),
      let rect = BrowserFields.bounds(of: canvas)
    else { return nil }

    func unobstructed(_ start: AXUIElement) -> Bool {
      var node = start
      for _ in 0..<16 {
        guard owned(node), let role = Accessibility.attribute(node, kAXRoleAttribute) as? String,
          inert(
            role: role, subrole: Accessibility.attribute(node, kAXSubroleAttribute) as? String,
            enabled: Accessibility.attribute(node, kAXEnabledAttribute) as? Bool,
            modal: Accessibility.attribute(node, kAXModalAttribute) as? Bool,
            editable: Accessibility.attribute(node, "AXEditable") as? Bool)
        else { return false }
        if role == "AXWebArea" { return CFEqual(node, page) }
        guard let parent = element(node, kAXParentAttribute) else { return false }
        node = parent
      }
      return false
    }
    guard unobstructed(canvas), unobstructed(focus),
      gesture.ownsPath(
        in: rect, window: surface.bounds,
        hit: { p in
          guard let node = hit(p) else { return false }
          return CFEqual(node, canvas)
        }),
      let current = Accessibility.document(surface), CFEqual(current, page),
      Accessibility.attribute(current, kAXURLAttribute) as? URL == url,
      let focused = element(root, kAXFocusedUIElementAttribute), CFEqual(focus, focused), live()
    else { return nil }
    return Proof(
      page: page, canvas: canvas, focus: focus,
      address: SHA256.hash(data: Data(url.absoluteString.utf8)), bounds: rect)
  }

  private static func permitted(_ target: Surface) -> Bool {
    !Task.isCancelled && !IsSecureEventInputEnabled() && AXIsProcessTrusted()
      && CGPreflightScreenCaptureAccess() && Surface.front() == target
      && CGEventSource.flagsState(.combinedSessionState)
        .intersection([.maskCommand, .maskControl, .maskAlternate, .maskShift, .maskSecondaryFn])
        .isEmpty
  }

  @MainActor static func resolve(_ action: Message, on surface: Surface) async -> BrowserCanvas? {
    guard let gesture = Gesture(action, on: surface), permitted(surface),
      NSEvent.pressedMouseButtons == 0
    else { return nil }
    let evidence = await Task.detached(priority: .userInitiated) {
      proof(gesture, on: surface)
    }.value
    guard let evidence, permitted(surface), NSEvent.pressedMouseButtons == 0 else { return nil }
    return BrowserCanvas(surface: surface, gesture: gesture, proof: evidence)
  }

  /// A label is a single foreground transaction. Its point must hit the
  /// same drawing before selecting Text and again after closing Stroke.
  /// The general shortcut and click paths never receive this permission.
  @MainActor static func label(
    _ request: CanvasText, on surface: Surface, unchanged: () -> Bool, valid: () -> Bool
  ) async throws -> UInt64 {
    guard surface.app == Chrome.bundle, permitted(surface), valid(), unchanged(),
      NSEvent.pressedMouseButtons == 0,
      let site = proof(.tool("t"), on: surface),
      site.bounds.contains(request.point)
    else { throw Failure("Canvas text target unavailable") }
    let root = AXUIElementCreateSystemWide()
    AXUIElementSetMessagingTimeout(root, 0.04)
    // A popover temporarily removes the canvas from Chrome's AX tree. The
    // enclosing web area and its URL must remain bound throughout. Named
    // picker actions check their ancestry and never dispatch a pointer.
    func samePage() -> Bool {
      guard valid(), permitted(surface), NSEvent.pressedMouseButtons == 0,
        let url = Accessibility.attribute(site.page, kAXURLAttribute) as? URL,
        SHA256.hash(data: Data(url.absoluteString.utf8)) == site.address
      else { return false }
      if let focus = FieldWriter.currentFocus(surface),
        let page = Accessibility.webAncestor(focus, pid: surface.pid)
      {
        return CFEqual(page, site.page)
      }
      guard let page = Accessibility.document(surface) else { return false }
      return CFEqual(page, site.page)
    }
    guard samePage(), site.owns(request.point, root: root), unchanged(),
      let focus = element(root, kAXFocusedUIElementAttribute),
      CFEqual(focus, site.focus), valid()
    else { throw Failure("Canvas text target unavailable") }
    _ = try Input.key("t", [], surface)
    try await request.selectColor(in: site.page, on: surface, valid: samePage)
    let events = try BrowserButton.makeEvents(at: request.point)
    // Reacquire a structural proof. The exposed AX node may now have a
    // different identity. An old hit is never authority for a new click.
    for _ in 0..<10 {
      guard samePage() else { throw Failure("Canvas text target unavailable") }
      if let restored = proof(.tool("t"), on: surface),
        CFEqual(restored.page, site.page), restored.address == site.address,
        restored.bounds == site.bounds, restored.owns(request.point, root: root)
      {
        _ = try BrowserButton.deliver(
          events,
          permitted: {
            samePage() && restored.owns(request.point, root: root) && valid()
          }, post: { $0.post(tap: .cgSessionEventTap) })
        return try await request.write(in: site.page, on: surface, valid: samePage)
      }
      try await Task.sleep(for: .milliseconds(25))
    }
    throw Failure("Canvas text surface unavailable")
  }

  @MainActor func perform(
    _ action: Message, on target: Surface, valid: () -> Bool
  ) throws -> UInt64 {
    guard !consumed else { throw Failure("Canvas permission expired") }
    consumed = true
    guard surface == target, Gesture(action, on: target) == gesture, valid(),
      Self.permitted(target), NSEvent.pressedMouseButtons == 0,
      let current = Self.proof(gesture, on: target), proof.matches(current),
      Self.permitted(target), NSEvent.pressedMouseButtons == 0, valid()
    else { throw Failure("Canvas changed before input") }
    switch gesture {
    case .tool(let key):
      return try Input.key(key, [], target)
    case .drag(let path):
      let root = AXUIElementCreateSystemWide()
      AXUIElementSetMessagingTimeout(root, 0.02)
      return try Self.post(path, on: target, valid: valid) { current.owns($0, root: root) }
    }
  }

  /// Some sites expose only a WebArea for painted pixels. Never promote that
  /// to a routine canvas. A reviewed drag still needs a real pointer sequence.
  @MainActor static func reviewedDrag(
    _ review: Review, valid: () -> Bool
  ) throws -> UInt64 {
    let target = review.frame.surface
    guard review.validation == .bound, review.frame.foreground,
      case .drag(let path) = Gesture(review.action, on: target),
      permitted(target), valid(), NSEvent.pressedMouseButtons == 0,
      let page = Accessibility.document(target),
      let url = Accessibility.attribute(page, kAXURLAttribute) as? URL,
      !Chrome.isMailbox(url), Chrome.safeLink(url)
    else { throw Failure("Canvas changed before input") }
    func owned(_ point: CGPoint) -> Bool {
      guard let hit = Chrome.webTarget(point, on: target), !hit.send, hit.page == url,
        Input.hitTest(point, target),
        let current = Accessibility.document(target), CFEqual(current, page)
      else { return false }
      return true
    }
    let deadline = ProcessInfo.processInfo.systemUptime + 0.45
    guard path.allSatisfy({ ProcessInfo.processInfo.systemUptime < deadline && owned($0) })
    else { throw Failure("Canvas changed before input") }
    return try post(path, on: target, valid: valid, owns: owned)
  }

  @MainActor static func post(
    _ path: [CGPoint], on target: Surface, valid: () -> Bool, owns: (CGPoint) -> Bool
  ) throws -> UInt64 {
    let deadline = ProcessInfo.processInfo.systemUptime + 0.65
    return try drag(
      path,
      valid: { point in
        ProcessInfo.processInfo.systemUptime < deadline
          && !IsSecureEventInputEnabled() && owns(point) && valid()
          && !CGEventSource.buttonState(.hidSystemState, button: .left)
          && !CGEventSource.buttonState(.hidSystemState, button: .right)
          && CGEventSource.flagsState(.combinedSessionState)
            .intersection([
              .maskCommand, .maskControl, .maskAlternate, .maskShift, .maskSecondaryFn,
            ])
            .isEmpty
      },
      post: { $0.post(tap: .cgSessionEventTap) })
  }

  /// Allocate the complete sequence before moving. After mouse-down any
  /// failure releases at the last approved position and ends this action.
  static func drag(
    _ path: [CGPoint], valid: (CGPoint) -> Bool, post: (CGEvent) -> Void
  ) throws -> UInt64 {
    guard (5...97).contains(path.count), let start = path.first, let end = path.last
    else { throw Failure("Invalid canvas drag") }
    func event(_ type: CGEventType, _ point: CGPoint) throws -> CGEvent {
      guard
        let event = CGEvent(
          mouseEventSource: nil, mouseType: type, mouseCursorPosition: point, mouseButton: .left)
      else { throw Failure("Input unavailable") }
      event.flags = []
      event.setIntegerValueField(.eventSourceUserData, value: Input.tag)
      event.setIntegerValueField(.mouseEventClickState, value: type == .mouseMoved ? 0 : 1)
      return event
    }
    let move = try event(.mouseMoved, start)
    let down = try event(.leftMouseDown, start)
    let steps = try path.dropFirst().map { try event(.leftMouseDragged, $0) }
    let up = try event(.leftMouseUp, end)
    func check(_ point: CGPoint) throws {
      guard !Task.isCancelled, valid(point) else { throw Failure("Canvas drag interrupted") }
    }
    try check(start)
    let timestamp = HostClock.nowNS
    post(move)
    try check(start)
    post(down)
    var last = start
    defer {
      up.location = last
      post(up)
    }
    for step in steps {
      try check(step.location)
      post(step)
      last = step.location
    }
    return timestamp
  }
}
