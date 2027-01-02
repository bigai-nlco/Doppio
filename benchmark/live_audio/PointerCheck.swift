import AppKit

/// A disposable AppKit receiver for the Live benchmark. Its child sends events
/// exclusively to this process and window. No service, capture or microphone.
@MainActor final class PointerCheck: NSView {
  private static let title = "Doppio · Pointer Check"
  private static let size = CGSize(width: 700, height: 310)
  private static let gestures: [AgentPointer.Gesture] = [
    .hover, .click, .doubleClick, .rightClick, .optionClick, .scroll(-2), .drag,
  ]
  private static let names = ["悬停", "单击", "双击", "右击", "⌥ 单击", "滚动", "拖拽"]
  private let status = NSTextField(labelWithString: "点击开始后，请保持系统指针静止。")
  private let start = NSButton(title: "开始验收", target: nil, action: nil)
  private var received = [Set<NSEvent.EventType>](repeating: [], count: 7)
  private var clicks = [Int]()
  private var valid = true
  private var writer: Process?
  private var firstTag: Int64?
  private var report: URL!
  private var interactive = false
  private var baseline: CGPoint?
  private var stationary = true
  private var monitor: Any?
  private var counts = [String: Int]()

  override var isFlipped: Bool { true }
  override var acceptsFirstResponder: Bool { true }
  override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

  static func run(_ report: URL, interactive: Bool) -> Never {
    NSApp.setActivationPolicy(.accessory)
    let panel = SessionPanel(
      contentRect: CGRect(origin: CGPoint(x: 80, y: 90), size: size),
      styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
    let view = PointerCheck(frame: CGRect(origin: .zero, size: size))
    view.report = report
    view.interactive = interactive
    panel.appearance = NSAppearance(named: .aqua)
    panel.title = title
    if interactive { panel.center() }
    panel.acceptsMouseMovedEvents = true
    panel.contentView = view
    panel.level = .floating
    view.start.target = view
    view.start.action = #selector(begin)
    view.start.frame = CGRect(x: 25, y: 247, width: 118, height: 35)
    view.addSubview(view.start)
    view.status.frame = CGRect(x: 154, y: 254, width: 485, height: 24)
    view.status.textColor = .black
    view.addSubview(view.status)
    let close = NSButton(title: "关闭", target: view, action: #selector(finish))
    close.frame = CGRect(x: 608, y: 247, width: 75, height: 35)
    view.addSubview(close)
    view.addTrackingArea(
      NSTrackingArea(
        rect: .zero, options: [.mouseEnteredAndExited, .mouseMoved, .activeAlways, .inVisibleRect],
        owner: view))
    panel.orderFrontRegardless()
    DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
      if !interactive { view.begin() }
    }
    DispatchQueue.main.asyncAfter(deadline: .now() + (interactive ? 180 : 12)) { view.finish() }
    withExtendedLifetime(panel) { NSApp.run() }
    exit(0)
  }

  @objc private func finish() {
    if let writer, writer.isRunning { writer.terminate() }
    exit(0)
  }

  private var passed: [Bool] {
    let left: Set<NSEvent.EventType> = [.leftMouseDown, .leftMouseUp]
    return [
      received[0] == [.mouseMoved], received[1].isSuperset(of: left),
      received[2].isSuperset(of: left) && clicks == [1, 2],
      received[3].isSuperset(of: [.rightMouseDown, .rightMouseUp]),
      received[4].isSuperset(of: left), received[5] == [.scrollWheel],
      received[6].isSuperset(of: [.leftMouseDown, .leftMouseDragged, .leftMouseUp]),
    ]
  }

  override func draw(_ dirtyRect: NSRect) {
    NSColor(white: 0.975, alpha: 1).setFill()
    bounds.fill()
    func text(_ string: String, _ p: CGPoint, _ font: NSFont, color: NSColor = .black) {
      (string as NSString).draw(at: p, withAttributes: [.font: font, .foregroundColor: color])
    }
    text(Self.title, CGPoint(x: 30, y: 25), .systemFont(ofSize: 23, weight: .bold))
    text(
      "目标窗口实收事件    /    系统指针位置对照", CGPoint(x: 30, y: 62), .systemFont(ofSize: 13), color: .darkGray)
    for (index, name) in Self.names.enumerated() {
      let x = CGFloat(30 + index * 92)
      let ok = passed[index]
      let tint = ok ? NSColor(srgbRed: 0, green: 0.41, blue: 0.31, alpha: 1) : NSColor.systemIndigo
      let rect = CGRect(x: x, y: 103, width: 84, height: 110)
      tint.withAlphaComponent(0.1).setFill()
      NSBezierPath(roundedRect: rect, xRadius: 14, yRadius: 14).fill()
      text(name, CGPoint(x: x + 16, y: 119), .systemFont(ofSize: 14, weight: .medium))
      text(
        ok ? "✓" : "○", CGPoint(x: x + 31, y: 153), .systemFont(ofSize: 24, weight: .bold),
        color: tint)
    }
  }

  @objc private func begin() {
    guard writer == nil, start.isEnabled else { return }
    received = Array(repeating: [], count: Self.gestures.count)
    clicks.removeAll()
    counts.removeAll()
    firstTag = nil
    valid = true
    stationary = true
    needsDisplay = true
    start.isEnabled = false
    status.stringValue = "等待启动点击结束…"
    DispatchQueue.main.asyncAfter(deadline: .now() + (interactive ? 1.5 : 0)) { self.launch() }
  }

  private func launch() {
    guard let window, let url = Bundle.main.executableURL else { return }
    let process = Process()
    process.executableURL = url
    process.arguments = [
      "--pointer-writer", String(window.windowNumber), interactive ? "slow" : "fast",
    ]
    process.terminationHandler = { [weak self] process in
      DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) {
        self?.result(process.terminationStatus)
      }
    }
    window.makeKeyAndOrderFront(nil)
    window.makeFirstResponder(self)
    writer = process
    status.stringValue = "正在核对目标控件收到的事件…"
    baseline = NSEvent.mouseLocation
    monitor = NSEvent.addLocalMonitorForEvents(matching: [
      .mouseMoved, .leftMouseDown, .leftMouseUp, .rightMouseDown, .rightMouseUp, .leftMouseDragged,
      .scrollWheel,
    ]) { [weak self] event in
      self?.counts["receivedInProcess", default: 0] += 1
      if event.window === self?.window { self?.counts["routed", default: 0] += 1 }
      guard let self, let cg = event.cgEvent, event.window === self.window,
        cg.getIntegerValueField(.eventSourceUnixProcessID) == Int64(process.processIdentifier)
      else { return event }
      self.counts["matchesSource", default: 0] += 1
      if abs(event.locationInWindow.y - 145) < 1 { self.counts["localY", default: 0] += 1 }
      if let window = self.window, let screen = NSScreen.screens.first,
        abs(cg.location.y - (screen.frame.maxY - window.frame.maxY + 165)) < 1
      {
        self.counts["globalY", default: 0] += 1
      }
      self.stationary = self.stationary && NSEvent.mouseLocation == self.baseline
      return event
    }
    do { try process.run() } catch { result(1) }
  }

  private func result(_ code: Int32) {
    if let monitor { NSEvent.removeMonitor(monitor) }
    monitor = nil
    writer = nil
    stationary = stationary && baseline == NSEvent.mouseLocation
    let samples = counts["matchesSource", default: 0]
    let coordinates = samples > 0 && counts["localY"] == samples && counts["globalY"] == samples
    let ok = code == 0 && coordinates && valid && stationary && passed.allSatisfy { $0 }
    let count = passed.filter { $0 }.count
    status.stringValue =
      "\(count) / 7   ·   " + (stationary ? "系统指针保持原位" : "系统指针有移动") + "   ·   "
      + ((11...14).contains(code) ? "未检测到光标   ·   " : "")
      + (ok ? "全部通过" : "请检查")
    let data: [String: Int] = [
      "key": window?.isKeyWindow == true ? 1 : 0, "passed": ok ? 1 : 0, "writer": Int(code),
      "valid": valid ? 1 : 0,
      "overlay": code == 0 ? 1 : 0,
      "stationary": stationary ? 1 : 0, "received": count,
      "mask": passed.enumerated().reduce(0) { $0 | ($1.element ? 1 << $1.offset : 0) },
    ]
    try? JSONEncoder().encode(data.merging(counts) { a, _ in a }).write(
      to: report, options: .atomic)
    if !interactive { exit(ok ? 0 : 1) }
    start.title = "再看一次"
    start.isEnabled = true
  }

  override func mouseMoved(with event: NSEvent) { record(event) }
  override func mouseDown(with event: NSEvent) { record(event) }
  override func mouseUp(with event: NSEvent) { record(event) }
  override func rightMouseDown(with event: NSEvent) { record(event) }
  override func rightMouseUp(with event: NSEvent) { record(event) }
  override func mouseDragged(with event: NSEvent) { record(event) }
  override func scrollWheel(with event: NSEvent) { record(event) }

  private func record(_ event: NSEvent) {
    guard let writer, let cg = event.cgEvent,
      cg.getIntegerValueField(.eventSourceUnixProcessID) == Int64(writer.processIdentifier)
    else { return }
    let tag = cg.getIntegerValueField(.eventSourceUserData)
    if firstTag == nil { firstTag = tag }
    let p = convert(event.locationInWindow, from: nil)
    let i = Int((p.x - 30) / 92)
    guard received.indices.contains(i), abs(p.y - 165) <= 1,
      abs(p.x - CGFloat(72 + i * 92)) <= (i == 6 ? 31 : 1),
      tag != 0, tag == firstTag, !Input.isOwn(cg)
    else {
      valid = false
      return
    }
    if i == 2 && event.type == .leftMouseDown { clicks.append(event.clickCount) }
    if i == 4 && event.type != .mouseMoved && !event.modifierFlags.contains(.option) {
      valid = false
    }
    if i == 5 && event.type == .scrollWheel && event.scrollingDeltaY >= 0 { valid = false }
    received[i].insert(event.type)
    needsDisplay = true
  }

  /// Verify the displayed glyph separately from event delivery. Inspect window
  /// order and the test process's own views without reading any screen pixels.
  private static func verifyOverlay(
    _ gesture: AgentPointer.Gesture, at point: CGPoint, above id: CGWindowID
  ) {
    guard let screen = NSScreen.screens.first,
      let panel = NSApp.windows.first(where: { $0.contentView is PointerGlyph }),
      let glyph = panel.contentView as? PointerGlyph, glyph.gesture == gesture,
      panel.ignoresMouseEvents, !panel.isKeyWindow, panel.alphaValue > 0.9
    else { exit(11) }
    guard let entries = CGWindowListCopyWindowInfo(.optionOnScreenAboveWindow, id) as? [Message],
      entries.contains(where: { $0[kCGWindowNumber as String] as? Int == panel.windowNumber })
    else { exit(12) }
    guard panel.occlusionState.contains(.visible) else { exit(13) }
    let tip = panel.convertPoint(toScreen: glyph.convert(glyph.tip, to: nil))
    guard glyph.bounds.contains(glyph.tip), abs(tip.x - point.x) <= 1,
      abs(screen.frame.maxY - tip.y - point.y) <= 1
    else { exit(14) }
  }

  /// No externally selectable recipient or input. The only target is a just-created
  /// test panel of the parent running the very same executable.
  static func send(to id: CGWindowID, slow: Bool) -> Never {
    let parent = getppid()
    guard parent > 1, let exe = Bundle.main.executableURL,
      NSRunningApplication(processIdentifier: parent)?.executableURL == exe,
      CGPreflightPostEventAccess()
    else { exit(2) }
    func target() -> Surface? {
      guard parent == getppid(),
        let rows = CGWindowListCopyWindowInfo(.optionIncludingWindow, id) as? [Message],
        let item = rows.first, item[kCGWindowOwnerPID as String] as? pid_t == parent,
        item[kCGWindowName as String] as? String == title,
        item[kCGWindowIsOnscreen as String] as? Bool == true,
        let dict = item[kCGWindowBounds as String] as? [String: Double],
        let rect = CGRect(dictionaryRepresentation: dict as CFDictionary), rect.size == size
      else { return nil }
      return Surface(app: Bundle.main.bundleIdentifier ?? "", pid: parent, id: id, bounds: rect)
    }
    NSApp.setActivationPolicy(.accessory)
    Task { @MainActor in
      guard let surface = target() else { exit(3) }
      let pointer = AgentPointer()
      let overlay = PointerOverlay()
      pointer.draw = { overlay.present($0, chinese: true) }
      do {
        for (i, gesture) in gestures.enumerated() {
          try await Task.sleep(for: .milliseconds(slow ? 1100 : 50))
          let point = CGPoint(
            x: surface.bounds.minX + CGFloat(72 + i * 92), y: surface.bounds.minY + 165)
          if gesture == .drag {
            let path = (-3...3).map { CGPoint(x: point.x + CGFloat($0) * 10, y: point.y) }
            _ = try await pointer.drag(path, on: surface, valid: { target() == surface }) {
              Input.hitTest($0, surface)
            }
          } else {
            _ = try pointer.perform(gesture, at: point, on: surface, valid: { target() == surface })
            { Input.hitTest(point, surface) }
          }
          try await Task.sleep(for: .milliseconds(180))
          let tip = CGPoint(x: point.x + (gesture == .drag ? 30 : 0), y: point.y)
          verifyOverlay(gesture, at: tip, above: id)
        }
        try await Task.sleep(for: .milliseconds(slow ? 650 : 130))
        pointer.reset()
        exit(0)
      } catch let failure as Failure {
        switch failure.message {
        case "Input held": exit(5)
        case "View changed before dispatch": exit(target() == surface ? 6 : 7)
        case "Drag interrupted": exit(8)
        case "Control obscured": exit(10)
        default: exit(9)
        }
      } catch { exit(4) }
    }
    NSApp.run()
    exit(1)
  }
}
