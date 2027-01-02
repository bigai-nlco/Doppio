import AppKit
import CryptoKit
import XCTest

@testable import Doppio

/// Real bridge, configured providers and an in-process AppKit editor. No host event or capture.
final class EditingLiveTests: XCTestCase {
  @MainActor func testEditsAndMissingDetail() async throws {
    try XCTSkipUnless(
      ProcessInfo.processInfo.environment["DOPPIO_EDIT_TEST"] == "1",
      "Requires live model services")
    _ = NSApplication.shared
    let field = NSTextView(frame: NSRect(x: 0, y: 0, width: 940, height: 360))
    field.isRichText = false
    field.isAutomaticTextReplacementEnabled = false
    field.isAutomaticSpellingCorrectionEnabled = false
    let bridge = Bridge()
    let app = "dev.doppio.testeditor"
    let window = "test-editor"
    var incoming = [Message]()
    var waits = 0
    var images = [Int: Data]()
    var last: Data?
    bridge.onMessage = { message in
      if message["name"] as? String == "typing_view_wait_ms" { waits += 1 }
      guard let name = message["event"] as? String,
        ["ready", "idle", "error", "fatal", "question", "action"].contains(name)
      else { return }
      if name == "action", let command = message["action"] as? Message,
        let op = command["op"] as? String,
        ["type", "click", "press", "key", "scroll", "drag"].contains(op)
      {
        print(
          "Editor proposal \(op), routine \(message["routine"] as? Bool == true), same view \(images[message["seq"] as? Int ?? -1] == last)"
        )
      } else if name == "question" {
        print("Editor question")
      }
      incoming.append(message)
    }
    try bridge.launch()
    defer { bridge.stop(waitForCleanup: true) }
    var seq = 0
    var views = [Bool: Data]()
    func frame(caret: Bool) throws {
      if views[caret] == nil {
        views[caret] = try render(field.string, caret: caret)
      }
      let image = try XCTUnwrap(views[caret])
      seq += 1
      images[seq] = image
      images.removeValue(forKey: seq - 140)
      bridge.send([
        "event": "frame", "epoch": 1, "seq": seq, "app": app, "window": window,
        "image": image == last ? "" : image.base64EncodedString(),
      ])
      last = image
    }
    func nextEvent(rendering: Bool = false) async throws -> Message {
      let start = ProcessInfo.processInfo.systemUptime
      var previous = 0
      while incoming.isEmpty {
        let elapsed = ProcessInfo.processInfo.systemUptime - start
        if elapsed > 40 { throw Failure("Live editor timed out") }
        let tick = Int(elapsed * 10)
        if rendering && tick > previous {
          try frame(caret: (tick / 5).isMultiple(of: 2))
          previous = tick
        }
        try await Task.sleep(for: .milliseconds(10))
      }
      let result = incoming.removeFirst()
      if ["error", "fatal"].contains(result["event"] as? String ?? "") {
        let code = SHA256.hash(data: Data((result["message"] as? String ?? "").utf8))
          .prefix(5).map { String(format: "%02x", $0) }.joined()
        print("Editor stopped with code \(code)")
        throw Failure("Live controller stopped. No step was retried.")
      }
      return result
    }
    let ready = try await nextEvent()
    XCTAssertEqual(ready["event"] as? String, "ready")
    bridge.send([
      "event": "control", "epoch": 1, "mode": "start", "control": true, "continuous": true,
      "pace": "fast", "effort": "none", "apps": [],
    ])
    let initial = try await nextEvent()
    XCTAssertEqual(initial["event"] as? String, "idle")
    let requests: [(String, String?)] = [
      ("Type only the word Espresso in the focused document at the caret.", "Espresso"),
      ("Append a space and the word test at the caret.", " test"),
      ("Append the date I have in mind to this document.", nil),
      ("April 8, 2030, with a space before it.", " April 8, 2030"),
    ]
    for (index, request) in requests.enumerated() {
      let before = field.string
      try frame(caret: true)
      let start = ProcessInfo.processInfo.systemUptime
      bridge.send(["event": "say", "epoch": 1, "text": request.0])
      let event = try await nextEvent(rendering: true)
      let ms = Int((ProcessInfo.processInfo.systemUptime - start) * 1000)
      if let expected = request.1 {
        let target = RoutineInput.Target(
          role: "AXTextArea", label: "Document", editable: field.isEditable,
          emptySelection: field.selectedRange().length == 0)
        guard event["event"] as? String == "action", event["routine"] as? Bool == true,
          event["window"] as? String == window, let number = event["seq"] as? Int,
          let reviewed = images[number], reviewed == last, let id = event["id"] as? String,
          let data = event["action"] as? Message, data["op"] as? String == "type",
          let text = data["text"] as? String, text == expected,
          RoutineInput.allows(data, app: app, target: target)
        else {
          throw Failure("Expected one fresh, precise, routine insertion on turn \(index + 1)")
        }
        field.insertText(text, replacementRange: field.selectedRange())
        views.removeAll()
        bridge.send([
          "event": "receipt", "epoch": 1, "id": id, "result": "ok", "info": "Input dispatched",
        ])
        try frame(caret: true)
      } else {
        guard event["event"] as? String == "question" else {
          XCTFail("Missing clarification")
          return
        }
      }
      guard field.string == before + (request.1 ?? "") else {
        throw Failure("Editor readback mismatch")
      }
      print("Editor turn \(index + 1) matched at \(ms) ms, cumulative view waits \(waits)")
      let outcome = try await nextEvent(rendering: true)
      guard outcome["event"] as? String == "idle" else {
        throw Failure("Unexpected additional step")
      }
    }
    XCTAssertTrue(field.string == "Espresso test April 8, 2030")
  }

  /// Draw the field readback at a legible size with a controllable insertion point.
  @MainActor private func render(_ text: String, caret: Bool) throws -> Data {
    let canvas = NSImage(size: NSSize(width: 960, height: 460))
    canvas.lockFocus()
    NSColor.white.setFill()
    NSRect(origin: .zero, size: canvas.size).fill()
    NSColor(white: 0.93, alpha: 1).setFill()
    NSRect(x: 0, y: 402, width: 960, height: 58).fill()
    let attributes: [NSAttributedString.Key: Any] = [
      .font: NSFont.systemFont(ofSize: 25), .foregroundColor: NSColor.black,
    ]
    ("Untitled — Text Editor" as NSString).draw(
      at: NSPoint(x: 340, y: 416), withAttributes: attributes)
    (text as NSString).draw(at: NSPoint(x: 26, y: 340), withAttributes: attributes)
    if caret {
      NSColor.systemBlue.setFill()
      let offset = (text as NSString).size(withAttributes: attributes).width
      NSRect(x: 26 + offset, y: 340, width: 2, height: 30).fill()
    }
    canvas.unlockFocus()
    let image = try XCTUnwrap(NSBitmapImageRep(data: try XCTUnwrap(canvas.tiffRepresentation)))
    return try XCTUnwrap(image.representation(using: .jpeg, properties: [.compressionFactor: 0.9]))
  }
}
