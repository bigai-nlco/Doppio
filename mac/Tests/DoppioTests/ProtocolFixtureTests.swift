import AppKit
import XCTest

@testable import Doppio

/// Shared-example decoding adapted from Freefall ProtocolSpecTests.swift.
/// See mac/Resources/Freefall-LICENSE.txt. No service launch, model, device or OS input.
final class ProtocolFixtureTests: XCTestCase {
  private let root = (0..<4).reduce(URL(fileURLWithPath: #filePath)) { url, _ in
    url.deletingLastPathComponent()
  }
  private let screen = Surface(
    app: "test", pid: 1, id: 7, bounds: CGRect(x: 0, y: 0, width: 640, height: 400))

  private func fixtures(_ name: String) throws -> Message {
    let url = root.appendingPathComponent("protocol/fixtures/\(name).json")
    return try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? Message)
  }

  private func clientRecords() throws -> [Message] {
    let key = WindowDirectory.key(screen)
    func frame(_ seq: Int) -> Snapshot {
      Snapshot(
        surface: screen, digest: Data(), time: 1, seq: seq, capturedAtNS: 9_007_199_254_740_993,
        foreground: false, windows: [WindowCandidate(key: key, name: "Test", front: false)])
    }
    var extended = frame(4)
    extended.foreground = true
    extended.windows =
      (0..<16).map {
        WindowCandidate(key: String(format: "%016x", $0), name: "Example", front: false)
      } + [WindowCandidate(key: key, name: "Example", front: true)]
    let extendedMessage = extended.message(epoch: 1, image: Data([120]))
    XCTAssertEqual(
      (extendedMessage["additional_windows"] as? [Message])?.first?["key"] as? String, key)
    let pixels = frame(1).message(epoch: 1, image: Data([120]))
    let heartbeat = frame(2).message(epoch: 1, image: Data())
    var transition = frame(3)
    transition.foreground = true
    transition.windows = [
      WindowCandidate(key: key, name: "Test", front: true, reference: "3333333333333333")
    ]
    transition.transition = ("1111111111111111", 1)
    for record in [pixels, heartbeat] {
      XCTAssertEqual(record["window"] as? String, screen.identity)
      XCTAssertEqual(record["target"] as? String, key)
      XCTAssertEqual((record["windows"] as? [Message])?.first?["key"] as? String, key)
    }
    let button = Control(
      id: "0123456789abcdef", role: "AXButton", title: "Next", point: .zero,
      element: AXUIElementCreateApplication(0))
    let close = Control(
      id: "ffffffffffffffff", role: "AXButton", title: "Close", point: .zero,
      element: AXUIElementCreateApplication(0), enabled: true, windowAction: "close")
    return [
      ClientMessage.start(
        epoch: 1, mic: false, voice: false, control: true, proactive: false, assisted: false,
        pace: "normal", effort: "default", instructions: "", apps: ["notes"]),
      ClientMessage.end(epoch: 2, stop: false),
      ClientMessage.end(epoch: 3, stop: true),
      pixels, heartbeat,
      transition.message(epoch: 1, image: Data([121])),
      ClientMessage.controls(
        epoch: 1, window: "A", seq: 1, items: [button.json],
        page: URL(string: "https://mail.google.com/mail/?view=cm")),
      ClientMessage.controls(
        epoch: 1, window: "A", seq: 2,
        items: [
          ["id": "0123456789abcdef", "role": "AXLink", "label": "More", "listing_peer": true]
        ],
        page: URL(string: "https://example.org/")),
      ClientMessage.controls(
        epoch: 1, window: "A", seq: 3, items: [], page: URL(string: "https://excalidraw.com/")),
      ClientMessage.controls(
        epoch: 1, window: "A", seq: 4,
        items: [button.json.merging(["modal": true, "enabled": true]) { _, new in new }]),
      ClientMessage.controls(epoch: 1, window: "A", seq: 5, items: [], shortcutScope: "timeline"),
      ClientMessage.controls(
        epoch: 1, window: "A", seq: 6, items: [], incomplete: true,
        documentFocus: "0123456789abcdef"),
      ClientMessage.controls(
        epoch: 1, window: "A", seq: 6,
        items: [["id": "aaaaaaaaaaaaaaaa", "role": "AXFocusedField", "label": "Body"]],
        documentFocus: "0123456789abcdef"),
      ClientMessage.controls(
        epoch: 1, window: "A", seq: 7,
        items: [
          ["id": "0123456789abcdef", "role": "AXEmptyField", "label": "City", "tab_origin": true]
        ]),
      ClientMessage.controls(
        epoch: 1, window: "A", seq: 8,
        items: [
          ["id": "bbbbbbbbbbbbbbbb", "role": "AXInsertField", "label": "Notes", "tab_origin": true]
        ], page: URL(string: "https://example.org/form")),
      ClientMessage.controls(epoch: 1, window: "A", seq: 9, items: [close.json]),
      ClientMessage.audio(epoch: 1, pcm: Data([0, 0])),
      ClientMessage.say(epoch: 1, text: "α\nβ", submission: 7),
      ClientMessage.cancel(epoch: 1),
      ClientMessage.takeover(epoch: 1, serial: 1),
      ClientMessage.viewChanged(epoch: 1),
      ClientMessage.confirmation(
        epoch: 1, turn: 1, id: "r1", phase: .ask("Should I change the draft?")),
      ClientMessage.confirmation(epoch: 1, turn: 1, id: "r1", phase: .close),
      ClientMessage.confirmation(epoch: 1, turn: 1, id: "r2", phase: .redirect),
      InputReceipt(id: "r1", result: "ok", info: "dispatched", postedAtNS: 9_007_199_254_740_993)
        .message(epoch: 1),
      InputReceipt(id: "r2", result: "Declined or expired", info: "", postedAtNS: nil)
        .message(epoch: 1),
      InputReceipt.refused("r3", .foreground).message(epoch: 1),
      InputReceipt.refused("r4", .interrupted, .unknown).message(epoch: 1),
      InputReceipt.refused("r5", .interrupted, .started, completedFields: 1).message(epoch: 1),
      ClientMessage.timing(epoch: 1, turn: 2, name: "review_clarify_ms", ms: 11.25),
      ClientMessage.timing(epoch: 1, turn: 2, name: "first_audible_ms", ms: 150.5),
      ClientMessage.timing(epoch: 1, turn: 2, name: "first_applied_ms", ms: 215.25),
      ClientMessage.timing(epoch: 1, turn: 2, name: "link_arrived_ms", ms: 410.75),
      ClientMessage.timing(epoch: 1, turn: 2, name: "visible_ms", ms: 25.5),
      extendedMessage,
      InputReceipt(
        id: "r6", result: "ok", info: "", postedAtNS: 42, focusVerified: true,
        nextInput: .type
      ).message(epoch: 1),
    ]
  }

  private func scenarioRecords(_ cases: Message) throws -> [Message] {
    var records: [Message] = []
    for item in try XCTUnwrap(cases["timing"] as? [Message]) {
      let frame = Snapshot(
        surface: screen, digest: Data(), time: 1, seq: 2,
        capturedAtNS: item["captured"] as? UInt64
      ).message(epoch: 1, image: Data([120]))
      let receipt = InputReceipt(
        id: "r", result: "ok", info: "", postedAtNS: item["posted"] as? UInt64
      ).message(epoch: 1)
      let early = try XCTUnwrap(item["before_receipt"] as? Bool)
      records += early ? [frame, receipt] : [receipt, frame]
    }
    for item in try XCTUnwrap(cases["receipts"] as? [Message]) {
      let receipt = InputReceipt(
        id: try XCTUnwrap(item["id"] as? String), result: try XCTUnwrap(item["result"] as? String),
        info: try XCTUnwrap(item["info"] as? String), postedAtNS: nil)
      records.append(receipt.message(epoch: 1))
    }
    return records
  }

  /// Run the development-only Python peer on synthetic JSON lines. Spool the small
  /// corpus so neither side can deadlock when a future corpus exceeds a pipe buffer.
  private func exchange(_ records: [Message]) throws -> [Message] {
    let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: false)
    defer { try? FileManager.default.removeItem(at: dir) }
    let input = dir.appendingPathComponent("client.jsonl")
    let output = dir.appendingPathComponent("service.jsonl")
    var data = Data()
    for record in records { data.append(try PipeRecord.encode(record)) }
    try data.write(to: input)
    try Data().write(to: output)
    let process = Process()
    process.executableURL = root.appendingPathComponent(".venv/bin/python")
    process.arguments = ["-B", "-m", "protocol.exchange"]
    process.currentDirectoryURL = root
    process.environment = ["PATH": "/usr/bin:/bin", "PYTHONUTF8": "1"]
    let source = try FileHandle(forReadingFrom: input)
    let sink = try FileHandle(forWritingTo: output)
    defer {
      try? source.close()
      try? sink.close()
    }
    process.standardInput = source
    process.standardOutput = sink
    let done = DispatchSemaphore(value: 0)
    process.terminationHandler = { _ in done.signal() }
    try process.run()
    guard done.wait(timeout: .now() + 30) == .success else {
      process.terminate()
      throw Failure("Protocol test peer timed out")
    }
    guard process.terminationStatus == 0 else {
      throw Failure("Python rejected the protocol exchange")
    }
    return try Data(contentsOf: output).split(separator: 10).map {
      try XCTUnwrap(PipeRecord.decode($0))
    }
  }

  @MainActor private func client() throws -> Companion {
    let suite = UUID().uuidString
    let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
    addTeardownBlock { UserDefaults(suiteName: suite)?.removePersistentDomain(forName: suite) }
    let model = Companion(
      defaults: defaults,
      readDesktopAccess: { DesktopAccess(accessibility: true, screenRecording: true) },
      capture: IsolatedCapture(), activity: IsolatedActivity(), audio: IsolatedAudio())
    model.voice = false
    return model
  }

  @MainActor func testExchangeEveryEventAndOperation() throws {
    let examples = try fixtures("messages")
    let invalid = try XCTUnwrap(examples["invalid_client"] as? [Message])
    let records = try clientRecords() + invalid + scenarioRecords(fixtures("scenarios"))
    let actual = try exchange(records)
    let expected = try XCTUnwrap(examples["service"] as? [Message])
    XCTAssertEqual(actual.count, expected.count)
    var events: Set<ServiceEvent> = []
    for (record, example) in zip(actual, expected) {
      let name = try XCTUnwrap(record["event"] as? String)
      events.insert(try XCTUnwrap(ServiceEvent(record: record), name))
      XCTAssertEqual(
        try JSONSerialization.data(withJSONObject: record, options: [.sortedKeys]),
        try JSONSerialization.data(withJSONObject: example, options: [.sortedKeys]), name)
    }
    XCTAssertEqual(events, Set(ServiceEvent.allCases))

    // Check that the production receiver still reads the payload keys sent by Python.
    let model = try client()
    defer { model.stop() }
    func deliver(_ event: ServiceEvent) throws {
      model.receive(try XCTUnwrap(actual.first { ServiceEvent(record: $0) == event }))
    }
    try deliver(.ready)
    XCTAssertEqual(model.endpoints["reasoning"], "test")
    model.start(microphone: true)
    try deliver(.invalidate)
    try deliver(.listening)
    try deliver(.utterance)
    XCTAssertEqual(model.recentUtterances, ["Test"])
    try deliver(.status)
    XCTAssertEqual(model.status, "Thinking…")
    try deliver(.reply)
    XCTAssertEqual(model.reply, "α\nβ")
    try deliver(.metric)
    XCTAssertTrue(model.latency.isEmpty, "A service proposal is not a native receipt or playback")
    try deliver(.idle)
    XCTAssertFalse(model.busy)
    try deliver(.pause)
    XCTAssertFalse(model.active)
  }

  @MainActor func testOnlyMatchingTypedHoldCanResumeTheCurrentTurn() throws {
    let model = try client()
    model.bindSession()
    model.ready = true
    model.keepFocus = true
    model.start()
    defer { model.stop() }
    model.receive(["event": "invalidate", "epoch": 1, "turn": 1])
    model.draft = "First"
    model.submit()
    model.draft = "Second"
    model.submit()
    let held: Message = [
      "event": "status", "epoch": 1, "turn": 1, "message": "Held", "playback": "hold",
      "submission": 1,
    ]
    model.receive(held)
    model.receive(["event": "idle", "epoch": 1, "turn": 1])
    XCTAssertTrue(model.busy)
    var current = held
    current["submission"] = 2
    model.receive(current)
    XCTAssertEqual(model.status, "Held")
    model.receive([
      "event": "status", "epoch": 1, "turn": 1, "message": "Thinking…", "playback": "resume",
    ])
    model.receive(["event": "idle", "epoch": 1, "turn": 1])
    XCTAssertFalse(model.busy)
  }

  func testMalformedServiceEnvelopesAreRejected() throws {
    let invalid = try XCTUnwrap(fixtures("messages")["invalid_envelopes"] as? [Message])
    XCTAssertFalse(invalid.isEmpty)
    for (index, packet) in invalid.enumerated() {
      XCTAssertNil(ServiceEvent(record: packet), "Invalid envelope \(index)")
    }
  }

  func testPythonEligibilityCannotOverrideNativePolicy() throws {
    let cases = try fixtures("scenarios")
    let rows = try XCTUnwrap(cases["routine"] as? [Message])
    XCTAssertFalse(rows.isEmpty)
    for row in rows {
      let data = try XCTUnwrap(row["action"] as? Message)
      let target = (row["role"] as? String).map {
        RoutineInput.Target(
          role: $0, label: row["label"] as? String ?? "",
          editable: row["editable"] as? Bool ?? false,
          emptySelection: row["empty"] as? Bool ?? false)
      }
      let app = try XCTUnwrap(row["app"] as? String)
      let native = RoutineInput.allows(data, app: app, target: target)
      XCTAssertEqual(native, try XCTUnwrap(row["native"] as? Bool))
      if native { XCTAssertTrue(try XCTUnwrap(row["eligibility"] as? Bool)) }
    }
  }

  @MainActor func testBarriersAndStaleProposals() throws {
    let cases = try fixtures("scenarios")
    let invalid = try XCTUnwrap(fixtures("messages")["invalid_envelopes"] as? [Message])
    let rows = try XCTUnwrap(cases["barriers"] as? [Message])
    XCTAssertFalse(rows.isEmpty)
    for row in rows {
      let model = try client()
      defer { model.stop() }
      model.ready = true
      model.start()
      model.receive(["event": "invalidate", "epoch": 1, "turn": 2])
      model.receive(try XCTUnwrap(cases["proposal"] as? Message))
      XCTAssertTrue(model.performing)
      let trigger = try XCTUnwrap(row["trigger"] as? Message)
      switch trigger["event"] as? String {
      case "takeover":
        model.takeControl()
        // JSON booleans can bridge to NSNumber(1) and match the first takeover serial.
        for badAck in invalid where badAck["event"] as? String == "invalidate" {
          model.receive(badAck)
          model.receive(try XCTUnwrap(cases["current"] as? Message))
          XCTAssertTrue(model.reply.isEmpty)
        }
      case "cancel": model.cancelTask()
      default: XCTFail("Unknown barrier")
      }
      XCTAssertFalse(model.performing)
      for packet in try XCTUnwrap(row["ignore"] as? [Message]) {
        model.receive(packet)
        XCTAssertTrue(model.reply.isEmpty)
      }
      model.receive(try XCTUnwrap(row["ack"] as? Message))
      for packet in invalid where packet["turn"] as? Int == 3 {
        model.receive(packet)
        XCTAssertTrue(model.reply.isEmpty)
        XCTAssertFalse(model.performing)
      }
      for packet in try XCTUnwrap(cases["late"] as? [Message]) {
        model.receive(packet)
        XCTAssertTrue(model.reply.isEmpty)
        XCTAssertFalse(model.performing)
      }
      let current = try XCTUnwrap(cases["current"] as? Message)
      model.receive(current)
      XCTAssertEqual(model.reply, current["text"] as? String)
    }
  }
}
