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
    let pixels = frame(1).message(epoch: 1, image: Data([120]))
    let heartbeat = frame(2).message(epoch: 1, image: Data())
    var transition = frame(3)
    transition.foreground = true
    transition.windows = [WindowCandidate(key: key, name: "Test", front: true)]
    transition.transition = ("1111111111111111", 1)
    for record in [pixels, heartbeat] {
      XCTAssertEqual(record["window"] as? String, screen.identity)
      XCTAssertEqual(record["target"] as? String, key)
      XCTAssertEqual((record["windows"] as? [Message])?.first?["key"] as? String, key)
    }
    let button = Control(
      id: "0123456789abcdef", role: "AXButton", title: "Next", point: .zero,
      element: AXUIElementCreateApplication(0))
    return [
      ClientMessage.start(
        epoch: 1, mic: false, voice: false, control: true, proactive: false, assisted: false,
        pace: "normal", effort: "default", instructions: "", apps: ["notes"],
        saved: [[
          "key": String(repeating: "a", count: 32), "goal": "Check totals", "steps": 2,
          "proposals": 1, "constraints": "Read only", "remaining": "Check the last row",
          "priority": "high",
        ]]),
      ClientMessage.end(epoch: 2, stop: false),
      ClientMessage.end(epoch: 3, stop: true),
      pixels, heartbeat,
      transition.message(epoch: 1, image: Data([121])),
      ClientMessage.controls(
        epoch: 1, window: "A", seq: 1, items: [button.json],
        page: URL(string: "https://mail.google.com/mail/?view=cm")),
      ClientMessage.controls(
        epoch: 1, window: "A", seq: 2, items: [], page: URL(string: "https://example.org/")),
      ClientMessage.controls(
        epoch: 1, window: "A", seq: 3, items: [], page: URL(string: "https://excalidraw.com/")),
      ClientMessage.controls(
        epoch: 1, window: "A", seq: 4,
        items: [button.json.merging(["modal": true, "enabled": true]) { _, new in new }]),
      ClientMessage.controls(epoch: 1, window: "A", seq: 5, items: [], shortcutScope: "timeline"),
      ClientMessage.controls(epoch: 1, window: "A", seq: 6, items: [], incomplete: true),
      ClientMessage.controls(epoch: 1, window: "A", seq: 7, items: [button.json], partial: true),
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
      ClientMessage.audio(epoch: 1, pcm: Data([0, 0])),
      ClientMessage.say(epoch: 1, text: "α\nβ"),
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
      ClientMessage.timing(epoch: 1, turn: 2, name: "visible_ms", ms: 25.5),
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
    try deliver(.tasks)
    let row = try XCTUnwrap(model.taskRows.first)
    XCTAssertEqual(row.status, .review)
    XCTAssertEqual(row.receipt, .unconfirmed)
    XCTAssertEqual(row.progress, ["Step 2 · press · unconfirmed"])
    XCTAssertTrue(row.handoff)
    XCTAssertFalse(row.resumable)
    model.receive(try XCTUnwrap(fixtures("scenarios")["stale_tasks"] as? Message))
    XCTAssertEqual(model.taskRows, [row])
    model.manage(row, .resume)
    XCTAssertTrue(model.draft.isEmpty)
    XCTAssertFalse(model.busy)
    model.draft = "Existing draft"
    model.manage(row, .cancel)
    XCTAssertEqual(model.draft, "Existing draft")
    model.draft = ""
    model.receive(try XCTUnwrap(fixtures("scenarios")["restored_tasks"] as? Message))
    XCTAssertTrue(model.automaticReturn)
    XCTAssertEqual(model.taskRows.first?.parent, 1)
    XCTAssertEqual(model.taskRows.first?.resumable, true)
    try deliver(.listening)
    try deliver(.utterance)
    XCTAssertEqual(model.recentUtterances, ["Test"])
    try deliver(.status)
    XCTAssertEqual(model.status, "Thinking…")
    try deliver(.reply)
    XCTAssertEqual(model.reply, "α\nβ")
    try deliver(.metric)
    XCTAssertEqual(model.latency, "First response 25 ms")
    try deliver(.idle)
    XCTAssertFalse(model.busy)
    try deliver(.pause)
    XCTAssertFalse(model.active)
    XCTAssertTrue(model.taskRows.isEmpty)
    XCTAssertFalse(model.automaticReturn)
  }

  @MainActor func testSavedNotesAreExplicitBoundedAndIndependentOfTaskTitles() throws {
    let suite = UUID().uuidString
    let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
    defer { defaults.removePersistentDomain(forName: suite) }
    let examples = try XCTUnwrap(fixtures("messages")["service"] as? [Message])
    let snapshot = try XCTUnwrap(examples.first { ServiceEvent(record: $0) == .tasks })
    let row = try XCTUnwrap(TaskRow.decode(snapshot)?.first)
    let notes = TaskNotes(defaults: defaults)
    XCTAssertTrue(notes.items.isEmpty)
    XCTAssertFalse(notes.save("  ", for: row))
    XCTAssertFalse(notes.save(String(repeating: "x", count: 241), for: row))
    XCTAssertFalse(notes.save("Draft", for: row, remaining: String(repeating: "x", count: 161)))
    XCTAssertFalse(notes.save("Draft", for: row, priority: "unknown"))
    XCTAssertTrue(
      notes.save(
        "Check the current version", for: row, constraints: "Read only", remaining: "Last row",
        priority: "high"))
    let restored = TaskNotes(defaults: defaults)
    let note = try XCTUnwrap(restored.items.first)
    XCTAssertEqual(note.text, "Check the current version")
    XCTAssertEqual(note.steps, 2)
    XCTAssertEqual(note.proposals, 1)
    let bytes = try XCTUnwrap(defaults.data(forKey: "taskNotes.v1"))
    XCTAssertNil(bytes.range(of: Data(row.title.utf8)))
    XCTAssertTrue(restored.saved.isEmpty)
    restored.restore(note.id, enabled: true)
    let reloaded = TaskNotes(defaults: defaults)
    XCTAssertEqual(reloaded.saved.first?["goal"] as? String, note.text)
    XCTAssertEqual(reloaded.saved.first?["constraints"] as? String, "Read only")
    XCTAssertEqual(reloaded.saved.first?["remaining"] as? String, "Last row")
    XCTAssertEqual(reloaded.saved.first?["priority"] as? String, "high")
    var done = try XCTUnwrap(snapshot["items"] as? [Message])
    done[0]["bookmark"] = note.key
    done[0]["status"] = "finished"
    done[0]["steps"] = 4
    reloaded.update(try XCTUnwrap(TaskRow.decode(["items": done])))
    XCTAssertTrue(TaskNotes(defaults: defaults).saved.isEmpty)
    XCTAssertEqual(reloaded.items.first?.steps, 4)
    reloaded.forget(note.id)
    XCTAssertTrue(TaskNotes(defaults: defaults).items.isEmpty)
    for i in 1...16 { XCTAssertTrue(reloaded.save("Note \(i)", for: row)) }
    XCTAssertFalse(reloaded.save("One too many", for: row))
    defaults.set(Data([0]), forKey: "taskNotes.v1")
    XCTAssertFalse(TaskNotes(defaults: defaults).save("Overwrite", for: row))
    XCTAssertEqual(defaults.data(forKey: "taskNotes.v1"), Data([0]))
  }

  func testClarifiedStartBindsOnlyTheRetainedClause() throws {
    let cases = try fixtures("scenarios")
    let message = try XCTUnwrap(cases["started_task"] as? Message)
    let active = try XCTUnwrap(TaskRow.decode(message))
    let span = try XCTUnwrap(TaskSpan(message["started"]))
    XCTAssertEqual(ServiceEvent(record: message), .tasks)
    var invalid = message
    invalid["resumed"] = 1
    XCTAssertNil(ServiceEvent(record: invalid))
    for retain in [true, false] {
      var requests = TaskRequests()
      requests.update([], previous: [], turn: 2, submitted: "Underline Summary too", clarifying: retain)
      requests.update(active, previous: [], turn: 3, submitted: "#1", started: span)
      XCTAssertEqual(requests.resolve("#1", turn: 3), retain ? "Underline Summary" : "")
    }
  }

  func testClarificationSelectsTheOriginalLocalCorrection() throws {
    let cases = try fixtures("scenarios")
    let message = try XCTUnwrap(cases["clarified_task"] as? Message)
    let paused = try XCTUnwrap(TaskRow.decode(message))
    let active = try XCTUnwrap(TaskRow.decode(try XCTUnwrap(cases["resumed_task"] as? Message)))
    let span = try XCTUnwrap(TaskSpan(message["amendment"]))
    XCTAssertEqual(ServiceEvent(record: message), .tasks)
    for retain in [true, false] {
      var requests = TaskRequests()
      requests.update(active, previous: [], turn: 1, submitted: "Use East")
      requests.update(
        paused, previous: active, turn: 2, submitted: "Use Title", clarifying: retain)
      requests.update(
        paused, previous: paused, turn: 3, submitted: "#1", revised: 1, amendment: span)
      requests.update(active, previous: paused, turn: 4, submitted: "/resume 1", resumedID: 1)
      XCTAssertEqual(requests.resolve("/resume 1", turn: 4), retain ? "Use Title" : "")
    }
  }

  func testQueueBindsOnlyTheCommittedClause() throws {
    let cases = try fixtures("scenarios")
    let message = try XCTUnwrap(cases["queued_task"] as? Message)
    let paused = try XCTUnwrap(TaskRow.decode(message))
    let active = try XCTUnwrap(TaskRow.decode(try XCTUnwrap(cases["resumed_task"] as? Message)))
    XCTAssertEqual(ServiceEvent(record: message), .tasks)
    let span = try XCTUnwrap(TaskSpan(message["queued"]))
    XCTAssertNil(span.text(in: "too short"))
    XCTAssertNil(span.text(in: "先，" + String(repeating: "字", count: 8)))
    var requests = TaskRequests()
    requests.update(
      paused, previous: [], turn: 2, submitted: "先，Underline Summary", queuedSpan: span)
    requests.update(
      paused, previous: paused, turn: 2, submitted: "先，Underline another", queuedSpan: span)
    requests.update(active, previous: paused, turn: 3, submitted: "/resume 1", resumedID: 1)
    XCTAssertEqual(requests.resolve("/resume 1", turn: 3), "Underline Summary")
    for invalid in [false, 0, 6, 20_001] as [Any] {
      var bad = message
      bad["queued"] = ["id": 1, "turn": 2, "start": 6, "end": invalid] as Message
      XCTAssertNil(ServiceEvent(record: bad))
    }
  }

  func testResumeBindsTheServiceSelectedTaskToOnlyThisSubmission() throws {
    let message = try XCTUnwrap(fixtures("scenarios")["resumed_task"] as? Message)
    XCTAssertEqual(ServiceEvent(record: message), .tasks)
    let active = try XCTUnwrap(TaskRow.decode(message))
    let pause = try XCTUnwrap(fixtures("scenarios")["revised_task"] as? Message)
    let paused = try XCTUnwrap(TaskRow.decode(pause))
    for submission in ["/resume", "Resume task one", "继续第一个任务"] {
      var requests = TaskRequests()
      requests.update(active, previous: [], turn: 1, submitted: "Underline Orbit")
      requests.update(paused, previous: active, turn: 2, submitted: nil)
      requests.update(
        active, previous: paused, turn: 3, submitted: submission, resumedID: message["resumed"] as? Int)
      requests.update(active, previous: active, turn: 3, submitted: submission)
      XCTAssertEqual(requests.resolve(submission, turn: 3), "Underline Orbit")
      XCTAssertNotEqual(requests.resolve("Something else", turn: 3), "Underline Orbit")
      XCTAssertNotEqual(requests.resolve(submission, turn: 4), "Underline Orbit")
      requests.update(active, previous: paused, turn: 4, submitted: "/resume 2", resumedID: 1)
      XCTAssertEqual(requests.resolve("/resume 2", turn: 4), "")
      requests.update(active, previous: paused, turn: 5, submitted: "/resume", resumedID: 2)
      XCTAssertEqual(requests.resolve("/resume", turn: 5), "")
    }
    for invalid in [false, 0, 2, "1"] as [Any] {
      var bad = message
      bad["resumed"] = invalid
      XCTAssertNil(ServiceEvent(record: bad))
    }
    var bad = message
    bad["revised"] = 1
    XCTAssertNil(ServiceEvent(record: bad))
  }

  func testEarlierLiteralReferenceIsScopedToSelectText() throws {
    var message = try XCTUnwrap(fixtures("scenarios")["retained_literal"] as? Message)
    XCTAssertEqual(ServiceEvent(record: message), .action)
    message["literal_task"] = true
    XCTAssertNil(ServiceEvent(record: message))
    message["literal_task"] = 1
    message["action"] = ["op": "key", "key": "a"]
    XCTAssertNil(ServiceEvent(record: message))
  }

  func testRevisionBindsOnlyTheCommittedInstructionToItsLiveTask() throws {
    let message = try XCTUnwrap(fixtures("scenarios")["revised_task"] as? Message)
    XCTAssertEqual(ServiceEvent(record: message), .tasks)
    let paused = try XCTUnwrap(TaskRow.decode(message))
    var rows = try XCTUnwrap(message["items"] as? [Message])
    rows[0]["status"] = "running"
    let active = try XCTUnwrap(TaskRow.decode(["items": rows]))
    var requests = TaskRequests()
    requests.update(active, previous: [], turn: 1, submitted: "Underline Heading")
    requests.update(paused, previous: active, turn: 2, submitted: nil)
    requests.update(
      paused, previous: paused, turn: 3, submitted: "/revise Underline Summary",
      revised: message["revised"] as? Int)
    requests.update(paused, previous: paused, turn: 4, submitted: "/detail Heading")
    requests.update(active, previous: paused, turn: 5, submitted: "/resume 1")
    XCTAssertEqual(requests.resolve("/resume 1", turn: 5), "Underline Summary")
    XCTAssertEqual(requests.resolve("/resume 2", turn: 5), "")
    XCTAssertEqual(requests.resolve("/resume 1", turn: 6), "")
    requests.update(paused, previous: active, turn: 6, submitted: nil, revised: 1)
    requests.update(active, previous: paused, turn: 7, submitted: "/resume 1")
    XCTAssertEqual(requests.resolve("/resume 1", turn: 7), "")
    for invalid in [false, 0, 2, "1"] as [Any] {
      var bad = message
      bad["revised"] = invalid
      XCTAssertNil(ServiceEvent(record: bad))
    }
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

  @MainActor func testAsidePreservesOriginalScopeAndRejectsStaleReply() throws {
    let model = try client()
    defer { model.stop() }
    model.ready = true
    model.start()
    model.receive(["event": "invalidate", "epoch": 1, "turn": 1])
    let packets = try XCTUnwrap(fixtures("scenarios")["aside"] as? [Message])
    for packet in packets {
      model.receive(packet)
      XCTAssertEqual(model.committedText, "Write a report")
      XCTAssertNotEqual(model.reply, "stale")
    }
    XCTAssertEqual(model.reply, "Two steps")
    model.receive(["event": "invalidate", "epoch": 1, "turn": 3])
    XCTAssertTrue(model.committedText.isEmpty)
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
