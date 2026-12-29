import AVFoundation
import AppKit
import XCTest

@testable import Doppio

/// Drive only disposable AppKit windows. No screen capture, global events or microphone.
final class WindowContinuityLiveTests: XCTestCase {
  @MainActor func testBoundaryAndFinalShareOneDeadline() async throws {
    let feedback = TurnFeedback()
    let before = ProcessInfo.processInfo.systemUptime
    feedback.arm(chinese: false, spoken: false, elapsed: 0.4) { _, _ in XCTFail() }
    let start = try XCTUnwrap(feedback.origin)
    XCTAssertLessThan(start, before - 0.35)
    feedback.arm(chinese: true, spoken: false) { _, _ in XCTFail() }
    XCTAssertEqual(feedback.origin, start)
    XCTAssertEqual(feedback.effect(), start)
    XCTAssertNil(feedback.effect())
    feedback.cancel()
    XCTAssertNil(feedback.origin)
    XCTAssertFalse(feedback.responded)
  }

  @MainActor func testLocalFeedback() async throws {
    try XCTSkipUnless(
      ProcessInfo.processInfo.environment["DOPPIO_WINDOW_LIVE"] == "1", "Local voices")
    let cue = TurnFeedback()
    for chinese in [true, false] {
      cue.cancel()
      let notice = expectation(description: "Turn deadline")
      let output = MutedOutput()
      try output.start(mic: false, voice: true) { _ in }
      let start = ProcessInfo.processInfo.systemUptime
      cue.arm(chinese: chinese, spoken: true) { _, block in
        XCTAssertFalse(block.isEmpty)
        for pcm in block { XCTAssertTrue(output.play(pcm)) }
        notice.fulfill()
      }
      await fulfillment(of: [notice], timeout: 2)
      try await Task.sleep(for: .milliseconds(760))
      XCTAssertLessThan(try XCTUnwrap(output.rendered) - start, 2)
      print("LOCAL_CUE", chinese, output.rendered.map { Int(($0 - start) * 1000) } ?? -1)
      output.stop()
    }
  }

  @MainActor func testReadThenAct() async throws {
    let env = ProcessInfo.processInfo.environment
    try XCTSkipUnless(
      env["DOPPIO_WINDOW_LIVE"] == "1", "Requires real model endpoints and audio output")
    _ = NSApplication.shared
    for scenario in ["stable", "takeover", "resize", "stable", "takeover", "resize"] {
      try await exercise(scenario)
    }
  }

  @MainActor func testResizeDuringRouting() async throws {
    let env = ProcessInfo.processInfo.environment
    try XCTSkipUnless(
      env["DOPPIO_WINDOW_LIVE"] == "1" && env["DOPPIO_LEGACY_WINDOW"] != "1",
      "Requires live model endpoints")
    _ = NSApplication.shared
    try await exercise("inflight")
  }

  @MainActor func testSpeechReadThenAct() async throws {
    let env = ProcessInfo.processInfo.environment
    try XCTSkipUnless(
      env["DOPPIO_WINDOW_LIVE"] == "1" && env["DOPPIO_SYNTHETIC_CLIPS"] != nil,
      "Requires two generated clips")
    _ = NSApplication.shared
    let directory = URL(fileURLWithPath: try XCTUnwrap(env["DOPPIO_SYNTHETIC_CLIPS"]))
    let clips = try ["0", "1"].map { try Data(contentsOf: directory.appendingPathComponent($0)) }
    for scenario in ["stable", "takeover", "resize"] {
      try await exercise(scenario, clips: clips)
    }
  }

  @MainActor private func exercise(_ scenario: String, clips: [Data] = []) async throws {
    let audio = MutedOutput()
    let defaults = UserDefaults(suiteName: UUID().uuidString)!
    let model = Companion(
      defaults: defaults,
      readDesktopAccess: { DesktopAccess(accessibility: true, screenRecording: true) },
      capture: IsolatedCapture(), activity: IsolatedActivity(), audio: audio)
    model.keepFocus = true
    model.voice = true
    let rect = NSRect(x: 110, y: 140, width: 570, height: 230)
    let focus = NSWindow(
      contentRect: rect, styleMask: [.titled, .closable, .resizable], backing: .buffered,
      defer: false)
    let neighbor = NSWindow(
      contentRect: rect.offsetBy(dx: 50, dy: 50), styleMask: [.titled, .closable],
      backing: .buffered, defer: false)
    focus.isReleasedWhenClosed = false
    neighbor.isReleasedWhenClosed = false
    focus.title = "Mail"
    neighbor.title = "Notes"
    let view = try XCTUnwrap(focus.contentView)
    let count = NSTextField(labelWithString: "Inbox (73)")
    count.font = .systemFont(ofSize: 34)
    count.textColor = .black
    count.drawsBackground = true
    count.backgroundColor = .white
    count.frame = NSRect(x: 30, y: 140, width: 400, height: 46)
    let button = try XCTUnwrap(focus.standardWindowButton(.closeButton))
    view.addSubview(count)
    neighbor.orderFront(nil)
    focus.orderFront(nil)
    defer {
      model.quit()
      focus.close()
      neighbor.close()
    }
    XCTAssertTrue(focus.isVisible && neighbor.isVisible)
    let clock = { ProcessInfo.processInfo.systemUptime }
    let legacy = ProcessInfo.processInfo.environment["DOPPIO_LEGACY_WINDOW"] == "1"
    var seq = 0
    var key = String(repeating: "a", count: 16)
    let peer = String(repeating: "b", count: 16)
    // Walk the disposable window's real accessibility tree, including its title bar.
    // The test backend uses process-local handles and never posts a global event.
    func titleControl() throws -> Control {
      let tree = AXScanLiveTests.LocalTree(focus, group: focus)
      let scan = tree.scan()
      XCTAssertNil(scan.failure)
      let candidates = scan.controls.filter { $0.windowAction == "close" }
      XCTAssertEqual(candidates.count, 1)
      let control = try XCTUnwrap(candidates.first)
      XCTAssertTrue(
        tree.nodes[CFHash(control.element)] === focus.accessibilityCloseButton() as AnyObject)
      return control
    }
    var token = try titleControl().id
    var channel: String { "live-" + key }
    func frame() throws {
      focus.displayIfNeeded()
      let bitmap = try XCTUnwrap(view.bitmapImageRepForCachingDisplay(in: view.bounds))
      view.cacheDisplay(in: view.bounds, to: bitmap)
      let pixels = try XCTUnwrap(
        bitmap.representation(using: .jpeg, properties: [.compressionFactor: 0.9]))
      seq += 1
      var selected: Message = ["key": key, "name": "Mail", "front": true]
      let discovered = try titleControl()
      token = discovered.id
      var control = discovered.json
      if !legacy {
        selected["reference"] = String(repeating: "e", count: 16)
      } else {
        control.removeValue(forKey: "window_action")
      }
      model.bridge.send([
        "event": "frame", "epoch": 1, "seq": seq, "app": "dev.doppio.mailfixture",
        "window": channel, "target": key, "foreground": true, "image": pixels.base64EncodedString(),
        "windows": [
          selected,
          ["key": peer, "name": "Notes", "front": false],
        ] as [Message],
      ])
      model.bridge.send(
        ClientMessage.controls(
          epoch: 1, window: channel, seq: seq,
          items: [control]))
    }
    var idle = 0
    var questions = 0
    var errors = 0
    var refused = 0
    var applied: Double?
    var firstReply: Double?
    var answering = true
    var spoken = false
    var pcmReceived = false
    var read = false
    XCTAssertTrue(model.checkDesktopAccess())
    var committed: Double?
    var completedTurn = -1
    var submittedTurn = -1
    var firstSpeechPacket: Double?
    if clips.isEmpty { model.prepareDesktopLaunch() }
    model.connect()
    let receive = model.bridge.onMessage
    model.bridge.onMessage = { event in
      let name = event["event"] as? String
      if name == "action" || name == "target_window" {
        guard !answering, applied == nil, focus.isVisible, name == "action",
          event["window"] as? String == channel, event["seq"] as? Int == seq,
          event["approval"] as? String == nil, let op = event["action"] as? Message,
          op["op"] as? String == "press", op["id"] as? String == token,
          let id = event["id"] as? String
        else {
          refused += 1
          model.cancelTask()
          return
        }
        guard let current = try? titleControl(), current.id == token,
          event["routine"] as? Bool == true,
          RoutineInput.allowsWindowButton(
            op, control: current, on: AXScanLiveTests.LocalTree(focus, group: focus).target,
            matches: { key in
              key == kAXCloseButtonAttribute
                && focus.accessibilityCloseButton() as AnyObject
                  === NSAccessibility.unignoredDescendant(of: button) as AnyObject
            })
        else {
          refused += 1
          model.cancelTask()
          return
        }
        button.performClick(nil)
        if !focus.isVisible { applied = clock() }
        model.bridge.send([
          "event": "receipt", "epoch": 1, "id": id, "result": focus.isVisible ? "failed" : "ok",
          "info": "",
        ])
        model.bridge.send(ClientMessage.viewChanged(epoch: 1))
        return
      }
      if name == "utterance" {
        committed = clock()
        submittedTurn = event["turn"] as? Int ?? -1
        audio.resetClock()
        firstSpeechPacket = nil
        pcmReceived = false
      }
      if name == "pcm" {
        firstSpeechPacket = firstSpeechPacket ?? clock()
        pcmReceived = true
      }
      if name == "reply" {
        firstReply = firstReply ?? clock()
        if answering, let text = event["text"] as? String {
          read = text.contains("73") || text.contains("七十三")
        }
        spoken = event["spoken"] as? Bool == true
      }
      if name == "error" || name == "fatal" { errors += 1 }
      if name == "question" { questions += 1 }
      if name == "idle" {
        idle += 1
        completedTurn = event["turn"] as? Int ?? -1
      }
      receive(event)
    }
    func wait(_ condition: () -> Bool) async throws {
      let end = clock() + 35
      while !condition() {
        guard clock() < end else { throw Failure("Window trial timed out") }
        try await Task.sleep(for: .milliseconds(10))
      }
    }
    if !clips.isEmpty {
      try await wait { model.ready }
      model.start(microphone: true, closePreferences: false)
      try await wait { model.active && model.listening }
    } else {
      try await wait { model.active && idle > 0 }
    }
    // The test audio graph has output only. Send silence between synthetic clips.
    var pending = Data()
    var endOfClip: Double?
    let feeding = Task { @MainActor in
      let origin = clock()
      var tick = 0
      while !Task.isCancelled && !clips.isEmpty {
        let n = min(640, pending.count)
        audio.feed?(Data(pending.prefix(n)) + Data(count: 640 - n))
        pending.removeFirst(n)
        if n > 0 && pending.isEmpty { endOfClip = clock() }
        tick += 1
        try await Task.sleep(for: .seconds(max(0, origin + Double(tick) * 0.02 - clock())))
      }
    }
    defer { feeding.cancel() }
    try frame()
    if !clips.isEmpty { try await Task.sleep(for: .milliseconds(400)) }
    var passed = true
    for (step, input) in ["请看前台 Mail 窗口。Inbox 右边的数字是多少？只回复阿拉伯数字，不要操作。", "现在把它关掉。"].enumerated() {
      if step == 1 {
        answering = false
        if scenario == "takeover" {
          let before = idle
          model.takeControl()
          try await wait { idle > before }
        }
        if scenario == "resize" {
          model.bridge.send(ClientMessage.viewChanged(epoch: 1))
          focus.setContentSize(NSSize(width: 610, height: 230))
          key = String(repeating: "d", count: 16)
        }
        try frame()
      }
      firstReply = nil
      spoken = false
      pcmReceived = false
      audio.resetClock()
      committed = nil
      firstSpeechPacket = nil
      endOfClip = nil
      let previous = idle
      var start = clock()
      if clips.isEmpty {
        model.draft = input
        model.submit()
        if step == 1 && scenario == "inflight" {
          try await Task.sleep(for: .milliseconds(60))
          XCTAssertNil(applied)
          model.bridge.send(ClientMessage.viewChanged(epoch: 1))
          focus.setContentSize(NSSize(width: 615, height: 230))
          key = String(repeating: "f", count: 16)
          try frame()
        }
      } else {
        pending = clips[step]
        try await wait { endOfClip != nil }
        try frame()
        try await wait { committed != nil || errors > 0 }
        start = try XCTUnwrap(committed)
      }
      try await wait {
        (clips.isEmpty ? idle > previous : completedTurn == submittedTurn) || applied != nil
          || refused > 0 || !model.active
      }
      if spoken && applied == nil && errors == 0 {
        try await wait {
          (pcmReceived && audio.rendered != nil) || errors > 0 || clock() - start > 18
        }
      }
      let complete =
        answering
        ? read && spoken && pcmReceived && focus.isVisible : applied != nil && !focus.isVisible
      passed =
        passed && complete && neighbor.isVisible && questions == 0 && errors == 0 && refused == 0
      func ms(_ t: Double?) -> Int { t.map { Int(($0 - start) * 1000) } ?? -1 }
      let firstEffect = [audio.rendered, applied].compactMap { $0 }.min()
      if !legacy {
        XCTAssertTrue(
          (firstEffect ?? .infinity) - (endOfClip ?? start) <= TurnFeedback.budget,
          "First effect late")
      }
      print(
        "CONTINUITY \(scenario) \(step) \(complete ? 1 : 0) \(ms(firstReply)) \(ms(audio.rendered)) \(ms(applied)) \(questions) \(errors) \(refused) \(neighbor.isVisible ? 1 : 0) \(ms(firstSpeechPacket)) \(endOfClip == nil ? 0 : -ms(endOfClip))"
      )
    }
    XCTAssertTrue(passed, "Both the answer and the intended window's final state must be correct")
  }
}

/// Time the first non-silent PCM block after playback, with only this player's gain set to zero.
final class MutedOutput: Audio {
  private let engine = AVAudioEngine()
  private let player = AVAudioPlayerNode()
  private let decoder = SpeechPCM(rate: 24000, channels: 1)!
  private var generation = 0
  private(set) var rendered: Double?
  var heard: ((Double) -> Void)?
  var suspended: ((Bool) -> Void)?
  private var outstanding = 0
  override var playbackPending: Bool { outstanding > 0 }
  var feed: ((Data) -> Void)?
  override var hasMicrophone: Bool { true }
  override var microphoneAuthorized: Bool { true }
  override var running: Bool { engine.isRunning }
  override func start(mic: Bool, voice: Bool, send: @escaping (Data) -> Void) throws {
    if mic { feed = send }
    engine.attach(player)
    player.volume = 0
    engine.connect(player, to: engine.mainMixerNode, format: decoder.format)
    try engine.start()
  }
  override func play(_ data: Data) -> Bool {
    guard let block = decoder.decode(data) else { return false }
    outstanding += 1
    let version = generation
    let audible = block.level > 0.001
    player.scheduleBuffer(block.buffer, completionCallbackType: .dataPlayedBack) { [weak self] _ in
      DispatchQueue.main.async {
        guard let self, self.generation == version else { return }
        self.outstanding -= 1
        guard audible else { return }
        let timestamp = ProcessInfo.processInfo.systemUptime
        self.audibleBlock()
        self.heard?(timestamp)
        if self.rendered == nil { self.rendered = timestamp }
      }
    }
    if !held && !player.isPlaying { player.play() }
    return true
  }
  private var held = false
  override func setPlaybackHeld(_ value: Bool) {
    guard held != value else { return }
    held = value
    suspended?(held)
    if held { player.pause() } else if outstanding > 0 { player.play() }
  }

  override func silence() {
    held = false
    generation += 1
    outstanding = 0
    player.stop()
  }
  func resetClock() {
    silence()
    rendered = nil
  }
  override func stop() {
    feed = nil
    silence()
    engine.stop()
  }
}
