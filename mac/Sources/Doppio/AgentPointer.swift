import AppKit
import Carbon

/// Quartz desktop points, local to this session. A feedback sample is produced
/// only by dispatch, never by planning or by the animation.
struct PointerFeedback: Equatable {
  enum Gesture: Equatable {
    case hover, click, doubleClick, rightClick, optionClick
    case scroll(Int)
    case drag
  }
  let surface: Surface
  let origin: CGPoint
  let point: CGPoint
  let gesture: Gesture
}

/// The gate owns one pointer. Never warp, sample, restore, or detach the HID cursor.
@MainActor final class AgentPointer {
  typealias Gesture = PointerFeedback.Gesture
  private(set) var last: PointerFeedback?
  var draw: (PointerFeedback?) -> Void = { _ in }
  private let send: (CGEvent, pid_t) -> Void
  private(set) var dragging = false

  private let secureInput: () -> Bool
  private let dragInputAvailable: () -> Bool
  init(
    secureInput: @escaping () -> Bool = { IsSecureEventInputEnabled() },
    dragInputAvailable: @escaping () -> Bool = {
      !IsSecureEventInputEnabled() && !InputEvidence.held
        && !CGEventSource.buttonState(.hidSystemState, button: .left)
        && !CGEventSource.buttonState(.hidSystemState, button: .right)
        && !CGEventSource.flagsState(.combinedSessionState).contains(.maskSecondaryFn)
    },
    send: @escaping (CGEvent, pid_t) -> Void = { $0.postToPid($1) }
  ) {
    self.secureInput = secureInput
    self.dragInputAvailable = dragInputAvailable
    self.send = send
  }

  func reset() {
    guard last != nil else { return }
    last = nil
    draw(nil)
  }

  func observe(_ surface: Surface?) {
    if last?.surface != surface { reset() }
  }

  private func show(_ gesture: Gesture, at point: CGPoint, on target: Surface, from: CGPoint? = nil)
  {
    let prior = last?.surface == target ? last?.point : nil
    last = PointerFeedback(
      surface: target, origin: from ?? prior ?? point, point: point, gesture: gesture)
    draw(last)
  }

  private func post(_ event: CGEvent, to target: Surface) {
    event.timestamp = HostClock.nowNS
    send(event, target.pid)
  }

  nonisolated static func point(_ data: Message, on target: Surface) -> CGPoint? {
    guard target.id != kCGNullWindowID, !target.bounds.isEmpty,
      ["x", "y"].allSatisfy({ key in
        guard let number = data[key] as? NSNumber else { return false }
        return CFGetTypeID(number) != CFBooleanGetTypeID() && number.doubleValue.isFinite
      })
    else { return nil }
    return target.point(data)
  }

  nonisolated static func path(_ data: Message, on target: Surface) -> [CGPoint]? {
    guard data.count == 4, data["op"] as? String == "drag",
      let end = data["end"] as? Message, end.count == 2,
      let a = point(data, on: target), let b = point(end, on: target)
    else { return nil }
    let dx = b.x - a.x
    let dy = b.y - a.y
    let length = hypot(dx, dy)
    guard (6...1920).contains(length) else { return nil }
    // Ownership and dispatch must sample the same path, including its midpoint.
    let count = max(4, 2 * Int(ceil(length / 40)))
    return [a]
      + (1..<count).map { i in
        let t = CGFloat(i) / CGFloat(count)
        return CGPoint(x: a.x + t * dx, y: a.y + t * dy)
      } + [b]
  }

  /// A malformed scroll, hover or drag must never degrade into a left click.
  nonisolated static func gesture(_ data: Message) -> Gesture? {
    switch data["op"] as? String {
    case "hover" where data.count == 3: return .hover
    case "scroll" where data.count == 4:
      guard let number = data["lines"] as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID(),
        let lines = number as? Int, (-25...25).contains(lines), lines != 0
      else { return nil }
      return .scroll(lines)
    case "click" where data.count == 4:
      switch data["button"] as? String {
      case "left": return .click
      case "right": return .rightClick
      case "option": return .optionClick
      // Double clicks require a bound word or item. Only their resolvers can issue one.
      default: return nil
      }
    case "photo" where data.count == 4: return .optionClick
    case "hit" where data.count == 3, "send_visible" where data.count == 5: return .click
    default: return nil
    }
  }

  func perform(_ data: Message, on target: Surface, valid: () -> Bool) throws -> UInt64 {
    guard let point = Self.point(data, on: target), let gesture = Self.gesture(data)
    else { throw Failure("Invalid pointer action") }
    return try perform(gesture, at: point, on: target, valid: valid) {
      Input.hitTest(point, target)
    }
  }

  func perform(
    _ gesture: Gesture, at point: CGPoint, on target: Surface,
    valid: () -> Bool, ownsPoint: () -> Bool
  ) throws -> UInt64 {
    guard !dragging, target.pid > 0, target.id != kCGNullWindowID, target.bounds.contains(point),
      !Task.isCancelled, !secureInput(), valid()
    else { throw Failure("View changed before dispatch") }
    guard !InputEvidence.held else { throw Failure("Input held") }
    let events = try Self.events(for: gesture, at: point, on: target)
    guard ownsPoint() else { throw Failure("Control obscured") }
    let posted = try Self.deliver(
      events,
      permitted: {
        valid() && !InputEvidence.held && !secureInput()
      }, post: { self.post($0, to: target) })
    show(gesture, at: point, on: target)
    return posted
  }

  /// postToPid bypasses the window server's hit test. AppKit needs the actual
  /// window number and Quartz needs both desktop and window-relative points.
  /// This exported CoreGraphics function is absent from the public headers.
  /// If unavailable, fail before down. Never fall back to a session-wide tap.
  private typealias SetWindowLocation = @convention(c) (CGEvent, CGPoint) -> Void
  private static let setWindowLocation: SetWindowLocation? = {
    guard let symbol = dlsym(UnsafeMutableRawPointer(bitPattern: -2), "CGEventSetWindowLocation")
    else { return nil }
    return unsafeBitCast(symbol, to: SetWindowLocation.self)
  }()

  private static func mouse(
    _ type: NSEvent.EventType, at point: CGPoint, on target: Surface, number: Int, count: Int = 1
  ) throws -> CGEvent {
    guard let setWindowLocation else { throw Failure("Window pointer unavailable") }
    let local = CGPoint(x: point.x - target.bounds.minX, y: point.y - target.bounds.minY)
    let pressed = type == .leftMouseDown || type == .rightMouseDown || type == .leftMouseDragged
    let window = Int(target.id)
    guard
      let event = NSEvent.mouseEvent(
        with: type, location: local, modifierFlags: [],
        timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window, context: nil,
        eventNumber: number, clickCount: type == .mouseMoved ? 0 : count, pressure: pressed ? 1 : 0)?
        .cgEvent
    else { throw Failure("Input unavailable") }
    event.location = point
    setWindowLocation(event, local)
    event.flags = []
    event.setIntegerValueField(
      .mouseEventButtonNumber,
      value: type == .rightMouseDown || type == .rightMouseUp ? 1 : 0)
    event.setIntegerValueField(.mouseEventWindowUnderMousePointer, value: Int64(window))
    event.setIntegerValueField(
      .mouseEventWindowUnderMousePointerThatCanHandleThisEvent, value: Int64(window))
    event.setIntegerValueField(.eventSourceUserData, value: Input.tag)
    return event
  }

  static func events(for gesture: Gesture, at point: CGPoint, on target: Surface) throws
    -> [CGEvent]
  {
    let number = Int.random(in: 1...32765)
    let move = try mouse(.mouseMoved, at: point, on: target, number: number)
    switch gesture {
    case .hover: return [move]
    case .scroll(let lines):
      guard (-25...25).contains(lines), lines != 0,
        let wheel = CGEvent(
          scrollWheelEvent2Source: nil, units: .line, wheelCount: 1,
          wheel1: Int32(lines), wheel2: 0, wheel3: 0)
      else { throw Failure("Input unavailable") }
      // Retain the window binding while adopting Quartz's line and pixel deltas.
      move.type = .scrollWheel
      for field: CGEventField in [
        .scrollWheelEventDeltaAxis1, .scrollWheelEventPointDeltaAxis1,
        .scrollWheelEventFixedPtDeltaAxis1,
      ] {
        move.setDoubleValueField(field, value: wheel.getDoubleValueField(field))
      }
      return [move]
    case .drag: throw Failure("Drag requires a path")
    case .click, .doubleClick, .rightClick, .optionClick:
      let right = gesture == .rightClick
      var result = [move]
      for count in 1...(gesture == .doubleClick ? 2 : 1) {
        for kind: NSEvent.EventType in [
          right ? .rightMouseDown : .leftMouseDown, right ? .rightMouseUp : .leftMouseUp,
        ] {
          let event = try mouse(kind, at: point, on: target, number: number + count, count: count)
          if gesture == .optionClick { event.flags = .maskAlternate }
          result.append(event)
        }
      }
      return result
    }
  }

  nonisolated static func deliver(
    _ events: [CGEvent], permitted: () -> Bool, post: (CGEvent) -> Void
  ) throws -> UInt64 {
    // Check authority after pointer motion and before each new down. Once
    // down has been posted its matching release must be delivered even on cancellation.
    var held: CGEventType?
    for event in events {
      if held == event.type {
        held = nil
        post(event)
        continue
      }
      guard !Task.isCancelled, permitted() else { throw Failure("View changed before dispatch") }
      if event.type == .leftMouseDown { held = .leftMouseUp }
      if event.type == .rightMouseDown { held = .rightMouseUp }
      post(event)
    }
    return HostClock.nowNS
  }

  func drag(_ path: [CGPoint], on target: Surface, valid: () -> Bool, owns: (CGPoint) -> Bool)
    async throws -> UInt64
  {
    guard !dragging, target.pid > 0, target.id != kCGNullWindowID,
      (5...97).contains(path.count), let start = path.first,
      path.allSatisfy({ target.bounds.contains($0) })
    else { throw Failure("Invalid drag") }
    let number = Int.random(in: 1...32765)
    let move = try Self.mouse(.mouseMoved, at: start, on: target, number: number)
    let down = try Self.mouse(.leftMouseDown, at: start, on: target, number: number)
    let steps = try path.dropFirst().map {
      try Self.mouse(.leftMouseDragged, at: $0, on: target, number: number)
    }
    let releases = try path.map { try Self.mouse(.leftMouseUp, at: $0, on: target, number: number) }
    let deadline = ContinuousClock.now.advanced(by: .milliseconds(800))
    func check(_ point: CGPoint) throws {
      guard !Task.isCancelled, ContinuousClock.now < deadline, owns(point), valid(),
        ContinuousClock.now < deadline, dragInputAvailable()
      else { throw Failure("Drag interrupted") }
    }
    try check(start)
    post(move, to: target)
    try check(start)
    dragging = true
    post(down, to: target)
    var approved = 0
    // Yield to Stop and the takeover monitor, but always balance a posted
    // down with exactly one up to the original process at its last safe point.
    do {
      defer {
        post(releases[approved], to: target)
        dragging = false
      }
      show(.drag, at: start, on: target, from: start)
      for index in path.indices.dropFirst() {
        try await Task.sleep(for: .milliseconds(3))
        try check(path[index])
        post(steps[index - 1], to: target)
        approved = index
        show(.drag, at: path[index], on: target, from: start)
      }
    }
    return HostClock.nowNS
  }
}
