import AppKit
import XCTest

@testable import Doppio

final class AXScanLiveTests: XCTestCase {
  private var deliveries = 0
  @objc private func changed(_ sender: NSButton) { deliveries += 1 }

  /// Read the native AppKit accessibility tree in this process. Handles
  /// index local nodes only. No AX server or cross-app rights are involved.
  @MainActor final class LocalTree {
    let target: Surface
    let root = AXUIElementCreateApplication(91000)
    var nodes: [CFHashCode: any NSAccessibilityProtocol] = [:]

    init(_ window: NSWindow, group: any NSAccessibilityProtocol) {
      target = Surface(
        app: "org.doppio.tests.AXFixture", pid: getpid(), id: 1, bounds: window.frame)
      nodes[CFHash(root)] = group
    }
    func scan() -> AXScan {
      var next = 91001
      let reader = AXReader(
        deadline: ProcessInfo.processInfo.systemUptime + 0.25,
        attributes: { handle, keys in
          let item = try XCTUnwrap(self.nodes[CFHash(handle)])
          if keys.contains(kAXRoleAttribute) {
            var attrs = [String: AnyObject]()
            attrs[kAXRoleAttribute] = item.accessibilityRole()?.rawValue as NSString?
            attrs[kAXSubroleAttribute] = item.accessibilitySubrole()?.rawValue as NSString?
            return attrs
          }
          XCTAssertFalse(item is NSSecureTextFieldCell)
          var frame = item.accessibilityFrame()
          return [
            kAXTitleAttribute: (item.accessibilityTitle() ?? "") as NSString,
            kAXDescriptionAttribute: (item.accessibilityLabel() ?? "") as NSString,
            kAXEnabledAttribute: item.isAccessibilityEnabled() as NSNumber,
            kAXPositionAttribute: AXValueCreate(.cgPoint, &frame.origin)!,
            kAXSizeAttribute: AXValueCreate(.cgSize, &frame.size)!,
          ]
        },
        children: { handle, count in
          let item = try XCTUnwrap(self.nodes[CFHash(handle)])
          // AppKit also exposes private proxy children without NSAccessibilityProtocol.
          // For a window root exercise its native title bar, independently of document content.
          let children: [Any]
          if let window = item as? NSWindow {
            children = [NSWindow.ButtonType.closeButton, .miniaturizeButton, .zoomButton]
              .compactMap { window.standardWindowButton($0) }.compactMap {
                NSAccessibility.unignoredDescendant(of: $0)
              }
          } else {
            children = item.accessibilityChildren() ?? []
          }
          return try children.prefix(count).map { child in
            let token = AXUIElementCreateApplication(pid_t(next))
            next += 1
            self.nodes[CFHash(token)] = try XCTUnwrap(child as? any NSAccessibilityProtocol)
            return token
          }
        })
      return Accessibility.scanTree(target, root: root, reader: reader)
    }

  }

  @MainActor func testAppKitTreeAndReadback() throws {
    try XCTSkipUnless(ProcessInfo.processInfo.environment["DOPPIO_AX_FIXTURE"] != nil)
    _ = NSApplication.shared
    let rect = NSRect(x: 80, y: 100, width: 630, height: 360)
    let window = NSWindow(contentRect: rect, styleMask: [.titled], backing: .buffered, defer: false)
    window.isReleasedWhenClosed = false
    defer { window.close() }
    let group = try XCTUnwrap(window.contentView)
    group.setAccessibilityElement(true)
    group.setAccessibilityRole(.group)
    func add(_ view: NSView, _ i: Int) {
      view.frame = NSRect(x: 12 + 150 * (i % 4), y: 310 - 35 * (i / 4), width: 135, height: 30)
      group.addSubview(view)
    }
    let toggle = NSButton(
      checkboxWithTitle: "Preview", target: self, action: #selector(changed(_:)))
    add(toggle, 0)
    add(NSSecureTextField(), 1)
    for i in 2..<32 { add(NSButton(title: "Item \(i)", target: nil, action: nil), i) }
    window.orderBack(nil)
    let tree = LocalTree(window, group: group)
    var acknowledged = 0
    for cycle in 1...30 {
      let full = tree.scan()
      XCTAssertNil(full.failure)
      XCTAssertEqual(full.controls.count, 31)
      let old = try XCTUnwrap(full.controls.first { $0.title == "Preview" })
      let duplicate = NSButton(checkboxWithTitle: "Preview", target: nil, action: nil)
      add(duplicate, 32)
      let partial = tree.scan()
      XCTAssertEqual(partial.failure, .childLimit)
      XCTAssertTrue(partial.controls.isEmpty)
      duplicate.removeFromSuperview()
      let current = try XCTUnwrap(tree.scan().controls.first { $0.id == old.id })
      let control = try XCTUnwrap(tree.nodes[CFHash(current.element)])
      let before = toggle.state
      // AppKit can return false even after invoking the target. Never
      // retry a press. Check the callback and actual state independently.
      if control.accessibilityPerformPress() { acknowledged += 1 }
      XCTAssertEqual(deliveries, cycle)
      XCTAssertNotEqual(before, toggle.state)
      XCTAssertEqual(duplicate.state, .off)
    }
    toggle.isEnabled = false
    XCTAssertEqual(tree.scan().controls.count, 30)
    print("AX AppKit cycles", deliveries, "acknowledgments", acknowledged)
  }

  /// Live service and provider. The only action receiver is a disposable
  /// AppKit button. The generated bitmap never includes the user's desktop.
  @MainActor func testServiceNominatesFreshButtonAfterOverflow() async throws {
    try XCTSkipUnless(ProcessInfo.processInfo.environment["DOPPIO_LIVE_TEST"] == "1")
    _ = NSApplication.shared
    let window = NSWindow(
      contentRect: NSRect(x: 40, y: 40, width: 460, height: 220),
      styleMask: [.titled], backing: .buffered, defer: false)
    window.isReleasedWhenClosed = false
    defer { window.close() }
    let group = try XCTUnwrap(window.contentView)
    group.setAccessibilityElement(true)
    group.setAccessibilityRole(.group)
    let button = NSButton(title: "Preview", target: self, action: #selector(changed(_:)))
    button.frame = NSRect(x: 120, y: 80, width: 160, height: 40)
    group.addSubview(button)
    window.orderBack(nil)
    let tree = LocalTree(window, group: group)
    func render() throws -> String {
      let bitmap = try XCTUnwrap(group.bitmapImageRepForCachingDisplay(in: group.bounds))
      group.cacheDisplay(in: group.bounds, to: bitmap)
      return try XCTUnwrap(bitmap.representation(using: .jpeg, properties: [:]))
        .base64EncodedString()
    }
    let bridge = Bridge()
    var events = [Message]()
    bridge.onMessage = { message in
      if ["ready", "idle", "action", "error", "fatal", "question"].contains(
        message["event"] as? String ?? "")
      {
        events.append(message)
      }
    }
    func next(_ name: String) async throws -> Message {
      let deadline = ProcessInfo.processInfo.systemUptime + 35
      while events.isEmpty && ProcessInfo.processInfo.systemUptime < deadline {
        try await Task.sleep(for: .milliseconds(10))
      }
      guard let first = events.first, first["event"] as? String == name else {
        throw Failure("Unexpected live scan response")
      }
      return events.removeFirst()
    }
    try bridge.launch()
    defer { bridge.stop(waitForCleanup: true) }
    _ = try await next("ready")
    bridge.send([
      "event": "control", "epoch": 1, "mode": "start", "control": true,
      "continuous": true, "pace": "fast", "effort": "none", "apps": ["notes"],
    ])
    _ = try await next("idle")
    func publish(_ seq: Int, _ scan: AXScan, image: String = "") {
      bridge.send([
        "event": "frame", "epoch": 1, "seq": seq, "app": tree.target.app,
        "window": tree.target.identity, "image": image,
      ])
      bridge.send(
        ClientMessage.controls(
          epoch: 1, window: tree.target.identity, seq: seq,
          items: scan.controls.map(\.json), incomplete: scan.failure != nil))
    }
    let original = try XCTUnwrap(tree.scan().controls.first)
    publish(1, tree.scan(), image: try render())
    let overflow = (0..<32).map { _ in NSButton(title: "Preview", target: nil, action: nil) }
    overflow.forEach { group.addSubview($0) }
    let partial = tree.scan()
    XCTAssertEqual(partial.failure, .childLimit)
    publish(2, partial)
    overflow.forEach { $0.removeFromSuperview() }
    button.frame.origin.x += 10
    let fresh = tree.scan()
    let current = try XCTUnwrap(fresh.controls.first)
    XCTAssertNotEqual(original.id, current.id)
    publish(3, fresh, image: try render())
    bridge.send(ClientMessage.say(epoch: 1, text: "Press the Preview button once and stop."))
    let proposal = try await next("action")
    guard proposal["window"] as? String == tree.target.identity, proposal["seq"] as? Int == 3,
      let action = proposal["action"] as? Message, action["op"] as? String == "press",
      action["id"] as? String == current.id,
      tree.scan().controls.map(\.id) == [current.id],
      let control = tree.nodes[CFHash(current.element)]
    else { return XCTFail("Expected only the current fixture button") }
    _ = control.accessibilityPerformPress()
    XCTAssertEqual(deliveries, 1)
  }

  @MainActor private func requestClosure(
    _ bridge: Bridge, picture: Data, target: Surface,
    controls: [Control], expected: Control
  ) async throws -> (String, TimeInterval) {
    // A generated follow-up traverses the real turn detector and ASR in the
    // signed service. The test host never opens a hardware audio input.
    let spoken = ProcessInfo.processInfo.environment["DOPPIO_AX_SPOKEN"]
    var committed: TimeInterval?
    var inbox = [Message]()
    bridge.onMessage = { event in
      if event["event"] as? String == "utterance" {
        committed = ProcessInfo.processInfo.systemUptime
      }
      if let name = event["event"] as? String,
        ["ready", "idle", "reply", "question", "error", "fatal", "action", "target_window"]
          .contains(name)
      {
        inbox.append(event)
      }
    }
    let sessionStart = ProcessInfo.processInfo.systemUptime
    bridge.onExit = { inbox.append(["event": "closed"]) }
    func next(_ kind: String) async throws -> Message {
      let deadline = ProcessInfo.processInfo.systemUptime + (kind == "ready" ? 55 : 25)
      while inbox.isEmpty && ProcessInfo.processInfo.systemUptime < deadline {
        try await Task.sleep(for: .milliseconds(5))
      }
      guard let event = inbox.first, event["event"] as? String == kind else {
        XCTFail("Expected \(kind), received \(inbox.first?["event"] as? String ?? "timeout")")
        throw Failure("Unexpected fixture event while waiting for " + kind)
      }
      print("AX service", kind, Int((ProcessInfo.processInfo.systemUptime - sessionStart) * 1000))
      return inbox.removeFirst()
    }
    try bridge.launch()
    _ = try await next("ready")
    bridge.send([
      "event": "control", "epoch": 1, "mode": "start", "control": true, "continuous": true,
      "voice": false, "mic": spoken != nil, "apps": ["notes"],
    ])
    _ = try await next("idle")
    let key = WindowDirectory.key(target)
    let entry: Message = [
      "key": key, "name": "Doppio AX Fixture", "front": true,
      "reference": WindowDirectory.reference(target),
    ]
    func observe(_ seq: Int) {
      bridge.send([
        "event": "frame", "epoch": 1, "seq": seq, "app": target.app, "window": target.identity,
        "target": key, "windows": [entry], "image": picture.base64EncodedString(),
      ])
      bridge.send(
        ClientMessage.controls(
          epoch: 1, window: target.identity, seq: seq, items: controls.map(\.json)))
    }
    observe(1)
    bridge.send(ClientMessage.say(epoch: 1, text: "只读当前窗口，左上按钮的英文文字是什么？仅回答该单词。"))
    let answer = try await next("reply")
    guard (answer["text"] as? String)?.lowercased().contains("updated") == true else {
      XCTFail("Model readback mismatch")
      throw Failure("The read did not match the actual button")
    }
    _ = try await next("idle")
    observe(2)
    let start: TimeInterval
    if let spoken {
      let clip = try Data(contentsOf: URL(fileURLWithPath: spoken))
      guard (640...160000).contains(clip.count), clip.count.isMultiple(of: 2) else {
        throw Failure("Expected up to five seconds of synthetic mono PCM")
      }
      var samples = Data(count: 640 * 20) + clip
      let clock = { ProcessInfo.processInfo.systemUptime }
      let origin = clock()
      var ended: TimeInterval?
      for tick in 1...550 {
        let n = min(samples.count, 640)
        bridge.send(
          ClientMessage.audio(epoch: 1, pcm: Data(samples.prefix(n)) + Data(count: 640 - n)))
        samples.removeFirst(n)
        try await Task.sleep(for: .seconds(max(0, origin + Double(tick) * 0.02 - clock())))
        if n > 0 && samples.isEmpty { ended = clock() }
        if committed != nil || !inbox.isEmpty { break }
      }
      guard let ended, let committed else { throw Failure("Spoken follow-up did not commit") }
      start = ended
      print("AX voice commit ms", Int((committed - start) * 1000))
    } else {
      start = ProcessInfo.processInfo.systemUptime
      bridge.send(ClientMessage.say(epoch: 1, text: "把刚才那个窗口关掉。"))
    }
    let action = try await next("action")
    guard let id = action["id"] as? String, action["seq"] as? Int == 2,
      action["window"] as? String == target.identity, action["routine"] as? Bool == true,
      action["approval"] as? String == nil, let op = action["action"] as? Message,
      op["op"] as? String == "press", op["id"] as? String == expected.id
    else {
      XCTFail("Unexpected window proposal")
      throw Failure("Expected one scoped press on the original window")
    }
    return (id, start)
  }

  private func trusted(prompt: Bool) -> Bool {
    #if compiler(>=6.4.4)
      if #available(macOS 27.3, *) {
        let options: [String: Any] = [
          kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: prompt,
          kAXTrustedCheckOptionTargetBundleIdentifier as String: "org.doppio.tests.AXFixture",
        ]
        return AXIsProcessTrustedWithOptions(options as CFDictionary)
      }
    #endif
    return AXIsProcessTrusted()
  }

  @MainActor func testDisposableProcess() async throws {
    let environment = ProcessInfo.processInfo.environment
    guard let path = environment["DOPPIO_AX_FIXTURE"] else { throw XCTSkip("Run make live-ax") }
    let url = URL(fileURLWithPath: path)
    let bundle = "org.doppio.tests.AXFixture"
    guard Bundle(url: url)?.bundleIdentifier == bundle else { return XCTFail("Unexpected fixture") }
    // Give the disposable target its own macOS application identity for
    // per-app Accessibility grants. Never attach to an existing instance.
    let config = NSWorkspace.OpenConfiguration()
    let live = environment["DOPPIO_AX_LIVE"] == "1"
    let token = UUID().uuidString
    let board = live ? NSPasteboard(name: .init("org.doppio.tests." + token)) : nil
    defer { board?.releaseGlobally() }
    if live { config.environment = ["DOPPIO_AX_RENDER": token] }
    config.activates = live
    config.createsNewApplicationInstance = true
    config.addsToRecentItems = false
    let fixture = try await NSWorkspace.shared.openApplication(at: url, configuration: config)
    guard fixture.bundleIdentifier == bundle,
      fixture.bundleURL?.standardizedFileURL == url.standardizedFileURL
    else { return XCTFail("Unexpected target application") }
    defer { if !fixture.isTerminated { fixture.terminate() } }
    try await Task.sleep(for: .seconds(1))
    XCTAssertFalse(fixture.isTerminated)
    let prompt = environment["DOPPIO_AX_PROMPT"] != "0"
    if !trusted(prompt: prompt), prompt {
      for _ in 0..<90 where !trusted(prompt: false) {
        try await Task.sleep(for: .milliseconds(500))
      }
    }
    let pid = fixture.processIdentifier
    let app = AXUIElementCreateApplication(pid)
    let reader = AXReader.native(pid: pid, deadline: ProcessInfo.processInfo.systemUptime + 2)
    var raw: CFTypeRef?
    let status = AXUIElementCopyAttributeValue(app, kAXWindowsAttribute as CFString, &raw)
    if status == .apiDisabled {
      // Exercise the real batched API even when macOS refuses access.
      XCTAssertThrowsError(try reader.attributes(app, [kAXRoleAttribute, kAXWindowsAttribute]))
      throw XCTSkip("AX fixture access unavailable")
    }
    XCTAssertEqual(status, .success)
    XCTAssertTrue(DesktopAccess.canControl(bundle))
    let windows = try XCTUnwrap(raw as? [AXUIElement])
    XCTAssertEqual(windows.count, 3)
    var cases = [String: (Surface, AXUIElement)]()
    for window in windows {
      let info = try reader.attributes(
        window, [kAXTitleAttribute, kAXPositionAttribute, kAXSizeAttribute])
      let title = try XCTUnwrap(info[kAXTitleAttribute] as? String)
      let surface = Surface(
        app: "org.doppio.tests.AXFixture", pid: pid, id: 1,
        bounds: try AXReader.bounds(info))
      let groups = try reader.children(window, 33).filter {
        Accessibility.attribute($0, kAXIdentifierAttribute) as? String == "fixture"
      }
      XCTAssertEqual(groups.count, 1)
      cases[title] = (surface, try XCTUnwrap(groups.first))
    }
    let (full, root) = try XCTUnwrap(cases["Full"])
    let (overflow, wide) = try XCTUnwrap(cases["Overflow"])
    let (fields, form) = try XCTUnwrap(cases["Fields"])

    func scan(_ surface: Surface, _ node: AXUIElement, batched: Bool = true) -> AXScan {
      let deadline = ProcessInfo.processInfo.systemUptime + 0.25
      let native = AXReader.native(pid: pid, deadline: deadline)
      // Control for provider, attribute set, limits and traversal order.
      // Change only the number of attribute names per macOS request.
      let scalar = AXReader(
        deadline: deadline,
        attributes: { item, keys in
          var attrs = [String: AnyObject]()
          for key in keys {
            guard ProcessInfo.processInfo.systemUptime < deadline else {
              throw AXScanFailure.deadline
            }
            var raw: CFTypeRef?
            let status = AXUIElementCopyAttributeValue(item, key as CFString, &raw)
            if status == .noValue || status == .attributeUnsupported { continue }
            guard status == .success, let raw else { throw AXScanFailure.readFailed }
            attrs[key] = raw
          }
          return attrs
        }, children: native.children)
      return Accessibility.scanTree(surface, root: node, reader: batched ? native : scalar)
    }

    for _ in 0..<30 {
      let partial = scan(overflow, wide)
      XCTAssertEqual(partial.failure, .childLimit)
      XCTAssertTrue(partial.controls.isEmpty)
      let mixed = scan(fields, form)
      XCTAssertNil(mixed.failure)
      XCTAssertEqual(Set(mixed.controls.map(\.role)), ["AXEmptyField", "AXButton"])
      XCTAssertEqual(Set(mixed.controls.map(\.title)), ["主题", "Item 0"])
      XCTAssertEqual(mixed.controls.count, 2)
    }
    let baseline = scan(full, root)
    XCTAssertNil(baseline.failure)
    XCTAssertEqual(baseline.controls.count, 32)
    let ids = Set(baseline.controls.map(\.id))
    XCTAssertEqual(ids.count, 32)
    var samples = [true: [Double](), false: [Double]()]
    for pair in 0..<100 {
      for batched in pair.isMultiple(of: 2) ? [false, true] : [true, false] {
        let start = ProcessInfo.processInfo.systemUptime
        let result = scan(full, root, batched: batched)
        let ms = (ProcessInfo.processInfo.systemUptime - start) * 1000
        guard result.failure == nil, Set(result.controls.map(\.id)) == ids else {
          XCTFail("Incomplete or inconsistent fixture scan at pair \(pair), batched \(batched)")
          continue
        }
        samples[batched]?.append(ms)
      }
    }
    for batched in [false, true] {
      let times = try XCTUnwrap(samples[batched]).sorted()
      print("AX batched", batched, "complete", times.count, "attempted", 100)
      if times.count == 100 {
        print("AX warm ms median", (times[49] + times[50]) / 2, "p95", times[94])
      }
    }
    // Operate only the disposable control in our child. A new title and
    // ID prove a real change. No global event and no retry on an error.
    let button = try XCTUnwrap(scan(fields, form).controls.first { $0.role == "AXButton" })
    guard !fixture.isTerminated, fixture.processIdentifier == pid else {
      return XCTFail("Fixture exited")
    }
    XCTAssertTrue(button.pressOnce())
    var changed = false
    for _ in 0..<20 {
      try await Task.sleep(for: .milliseconds(20))
      let after = scan(fields, form)
      if after.controls.contains(where: { $0.title == "Updated" && $0.id != button.id }),
        !after.controls.contains(where: { $0.id == button.id })
      {
        changed = true
        break
      }
    }
    XCTAssertTrue(changed)
    // Exercise the title bar across the process boundary. Resolve the exact
    // window again by AX identity, and recheck the native button before pressing.
    let fieldWindow = try XCTUnwrap(
      windows.first {
        Accessibility.attribute($0, kAXTitleAttribute) as? String == "Fields"
      })
    let controls = scan(fields, fieldWindow)
    XCTAssertNil(controls.failure)
    let matches = controls.controls.filter { $0.windowAction == "close" }
    XCTAssertEqual(matches.count, 1)
    let close = try XCTUnwrap(matches.first)
    let press: Message = ["op": "press", "id": close.id]
    let allowed = RoutineInput.allowsWindowButton(press, control: close, on: fields) { key in
      guard let button = Accessibility.attribute(fieldWindow, key) else { return false }
      return CFEqual(button, close.element)
    }
    var service: Bridge?
    defer { service?.stop(waitForCleanup: true) }
    var receipt: String?
    var start: TimeInterval?
    if let board {
      if !fixture.isActive {
        NSApp.yieldActivation(to: fixture)
        fixture.activate(options: [])
        try await Task.sleep(for: .milliseconds(300))
      }
      let picture = try XCTUnwrap(board.data(forType: .init("public.jpeg")))
      let connection = Bridge()
      service = connection
      let decision = try await requestClosure(
        connection, picture: picture, target: fields, controls: controls.controls, expected: close)
      receipt = decision.0
      start = decision.1
      // A model answer never authorizes a stale control or any other window.
      guard fixture.isActive else { return XCTFail("Fixture inactive") }
      guard DesktopAccess.canControl(bundle),
        let rebound = scan(fields, fieldWindow).controls.first(where: { $0.id == close.id }),
        CFEqual(rebound.element, close.element)
      else { return XCTFail("Fixture control changed") }
      guard Accessibility.ownsWindowButton(rebound, on: fields, attribute: kAXCloseButtonAttribute)
      else { return XCTFail("The original fixture is no longer focused") }
    }
    guard allowed, !fixture.isTerminated, fixture.processIdentifier == pid,
      DesktopAccess.canControl(bundle)
    else { return XCTFail("Fixture window button not bound") }
    // AX can return an error after closing its own window. Inspect without replaying.
    _ = close.pressOnce()
    for _ in 0..<40 {
      try await Task.sleep(for: .milliseconds(25))
      if let remaining = Accessibility.attribute(app, kAXWindowsAttribute) as? [AXUIElement],
        remaining.count == 2, !remaining.contains(where: { CFEqual($0, fieldWindow) }),
        remaining.allSatisfy({ node in windows.contains(where: { CFEqual(node, $0) }) })
      {
        if let receipt, let start {
          let elapsed = ProcessInfo.processInfo.systemUptime - start
          print("AX live closure ms", Int(elapsed * 1000))
          XCTAssertLessThanOrEqual(elapsed, TurnFeedback.budget)
          service?.send([
            "event": "receipt", "epoch": 1, "id": receipt, "result": "ok", "info": "Closed",
          ])
          service?.send(ClientMessage.viewChanged(epoch: 1))
        }
        print("AX readback verified, intended window closed, both peers retained")
        return
      }
    }
    XCTFail("Unexpected disposable window state after a single press")
  }
}
