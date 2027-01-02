import AppKit
import XCTest

@testable import Doppio

// The real service only sees pixels of this test's document. Execute a narrow
// subset in one local AppKit view. No global input, screen or microphone.
@MainActor
final class SessionMemoryLiveTests: XCTestCase {
  func testNavigation() async throws {
    try await run(voice: false)
  }

  func testDictation() async throws {
    try await run(voice: true)
  }

  func testCorrection() async throws {
    try await run(voice: true, correction: true)
  }

  func testBlinkingCaret() async throws {
    try await run(voice: true, blink: true)
  }

  private func run(voice: Bool, correction: Bool = false, blink: Bool = false) async throws {
    let directory = try XCTUnwrapOrSkip(ProcessInfo.processInfo.environment["DOPPIO_MEMORY_LIVE"])
    _ = NSApplication.shared
    let area = NSScrollView(frame: NSRect(x: 0, y: 0, width: 900, height: 410))
    area.verticalLineScroll = 30
    let field = NSTextView(frame: NSRect(x: 0, y: 0, width: 900, height: 410))
    area.documentView = field
    field.isVerticallyResizable = true
    field.maxSize = NSSize(width: 900, height: 10000)
    field.isRichText = false
    field.textColor = .black
    field.backgroundColor = .white
    field.appearance = NSAppearance(named: .aqua)
    field.textContainerInset = NSSize(width: 20, height: 16)
    field.font = NSFont.monospacedSystemFont(ofSize: 25, weight: .regular)
    field.isAutomaticSpellingCorrectionEnabled = false
    field.isAutomaticTextReplacementEnabled = false
    let panel = NSWindow(
      contentRect: area.frame, styleMask: [.titled], backing: .buffered, defer: false)
    panel.isReleasedWhenClosed = false
    defer { panel.close() }
    panel.contentView = area
    panel.makeFirstResponder(field)
    if !voice {
      field.string = (0..<64).map { i in
        i == 2 ? "Order number   ZEBRA" : "Record  \(1000+i)   Project \(i)"
      }.joined(separator: "\n")
      field.layoutManager?.ensureLayout(for: field.textContainer!)
      field.sizeToFit()
      field.scroll(.zero)
    }
    let bridge = Bridge()
    let app = correction ? Chrome.bundle : "com.apple.TextEdit"
    let scenario = correction ? "correct" : blink ? "blink" : voice ? "voice" : "view"
    let win = "test-document"
    var queue = [Message]()
    bridge.onMessage = { message in
      if let event = message["event"] as? String,
        ["utterance", "ready", "idle", "reply", "question", "overlay", "action", "fatal", "error"]
          .contains(event)
      {
        queue.append(message)
      }
    }
    try bridge.launch()
    defer { bridge.stop(waitForCleanup: true) }
    var seq = 0
    var image = ""
    var pending = Data()
    var ended: TimeInterval = 0
    var streaming = false
    func clock() -> TimeInterval { ProcessInfo.processInfo.systemUptime }
    func frame(_ changed: Bool = false) throws {
      seq += 1
      if changed {
        let rect = field.visibleRect
        let bitmap = try XCTUnwrap(field.bitmapImageRepForCachingDisplay(in: rect))
        field.cacheDisplay(in: rect, to: bitmap)
        if voice {
          let paper = NSImage(size: area.frame.size)
          paper.lockFocus()
          bitmap.draw(in: NSRect(x: 0, y: -54, width: 900, height: 410))
          NSColor(white: 0.91, alpha: 1).setFill()
          NSRect(x: 0, y: 355, width: 900, height: 55).fill()
          ((correction ? "Message Body — Draft" : "Untitled — TextEdit") as NSString).draw(
            at: NSPoint(x: 330, y: 369),
            withAttributes: [.font: NSFont.systemFont(ofSize: 22), .foregroundColor: NSColor.black])
          NSColor.systemBlue.setFill()
          if !blink {
            NSRect(x: 25 + CGFloat(field.string.count) * 25, y: 307, width: 2, height: 29).fill()
          }
          paper.unlockFocus()
          let canvas = try XCTUnwrap(
            NSBitmapImageRep(data: try XCTUnwrap(paper.tiffRepresentation)))
          image = try XCTUnwrap(canvas.representation(using: .jpeg, properties: [:]))
            .base64EncodedString()
        } else {
          image = try XCTUnwrap(bitmap.representation(using: .jpeg, properties: [:]))
            .base64EncodedString()
        }
      }
      bridge.send([
        "event": "frame", "epoch": 1, "seq": seq, "app": app, "window": win,
        "target": "bbbbbbbbbbbbbbbb",
        "windows": [
          ["key": "bbbbbbbbbbbbbbbb", "front": true, "name": correction ? "Chrome" : "TextEdit"]
        ], "image": changed ? image : "",
      ])
      if changed {
        var controls = ClientMessage.controls(
          epoch: 1, window: win, seq: seq,
          items: [
            [
              "role": correction ? "AXInsertField" : "AXFocusedField", "id": "aaaaaaaaaaaaaaaa",
              "label": correction ? "Message Body" : "Document",
            ]
          ])
        if correction {
          controls["service"] = "gmail"
          controls["editor"] = true
        }
        bridge.send(controls)
      }
    }
    func next() async throws -> Message {
      let start = clock()
      while queue.isEmpty {
        if clock() - start > 45 { throw Failure("Document session timed out") }
        try await Task.sleep(for: .milliseconds(10))
      }
      let message = queue.removeFirst()
      if message["event"] as? String == "fatal" { throw Failure("Session error") }
      return message
    }
    let ready = try await next()
    guard ready["event"] as? String == "ready" else { throw Failure("Service unavailable") }
    bridge.send([
      "event": "control", "mode": "start", "epoch": 1, "control": true, "continuous": true,
      "pace": "fast", "effort": "none", "mic": voice, "voice": false, "revision": true,
      "apps": correction ? ["gmail", "chrome"] : ["textedit"],
    ])
    let initial = try await next()
    guard initial["event"] as? String == "idle" else { throw Failure("Session unavailable") }
    try frame(true)
    let feed = Task { @MainActor in
      var tick = 0
      let start = clock()
      while !Task.isCancelled {
        if tick % 5 == 0 { try frame() }
        if voice {
          let n = min(640, pending.count)
          bridge.send(
            ClientMessage.audio(epoch: 1, pcm: Data(pending.prefix(n)) + Data(count: 640 - n)))
          pending.removeFirst(n)
          if n > 0 && pending.isEmpty { ended = clock() }
        }
        tick += 1
        try await Task.sleep(for: .seconds(max(0, start + Double(tick) * 0.02 - clock())))
      }
    }
    defer { feed.cancel() }
    try await Task.sleep(for: .milliseconds(400))
    var requests = [
      "只读文档，订单号是什么？只回答英文单词。", "选中刚才那个订单号的文字。", "用方框标注刚才那个订单号，不要编辑。", "向下滚动四行。", "再来一次。", "往反方向滚四行。",
      "向下翻一页。", "再往上翻一页。", "",
    ]
    if voice { requests = Array(repeating: "", count: correction ? 2 : 3) }
    var prior: ExactText.Readback?
    var passed = 0
    for i in requests.indices {
      if voice && i == 2 {
        field.string = ""
        field.setSelectedRange(NSRange(location: 0, length: 0))
        try frame(true)
      }
      let y = field.visibleRect.minY
      let before = field.string
      if !voice && i == 8 {
        let row = Int((y + 160) / field.layoutManager!.defaultLineHeight(for: field.font!))
        requests[i] = "在文档里选中数字 \(1000+row)。"
      }
      var input = requests[i]
      ended = clock()
      streaming = voice
      if voice {
        pending = try Data(
          contentsOf: URL(fileURLWithPath: directory).appendingPathComponent(
            String(correction ? i + 3 : i)))
      } else {
        bridge.send(ClientMessage.say(epoch: 1, text: input))
      }
      var first = -1
      var match = false
      var asked = false
      var actions = [String]()
      var failure = false
      events: while true {
        let item = try await next()
        let name = item["event"] as? String
        if name == "utterance" {
          streaming = false
          input = item["text"] as? String ?? ""
          continue
        }
        if name == "idle" {
          if !streaming { break events }
          continue
        }
        if name == "error" {
          failure = true
          continue
        }
        if name == "question" { asked = true }
        if name == "reply" {
          if let window = item["read_window"] as? String, let text = item["text"] as? String {
            prior = .init(window: window, text: text, expires: clock() + 60)
          }
          if !voice && i == 0 && (item["text"] as? String ?? "").uppercased().contains("ZEBRA") {
            match = true
          }
        }
        if name == "overlay", let marks = item["marks"] as? [Message] {
          for mark in marks where mark["shape"] as? String == "box" {
            if let x = mark["x"] as? Double, let y = mark["y"] as? Double,
              let end = mark["end"] as? Message, let u = end["x"] as? Double,
              let v = end["y"] as? Double
            {
              let rect = NSRect(x: x, y: y, width: u - x, height: v - y).standardized
              match =
                rect.width < 0.45 && rect.height < 0.35 && rect.contains(CGPoint(x: 0.32, y: 0.225))
            }
          }
        }
        if name == "action", let a = item["action"] as? Message, let op = a["op"] as? String,
          let id = item["id"] as? String
        {
          actions.append(op)
          var ok = actions.count == 1 && item["window"] as? String == win
          if ok {
            switch op {
            case "insert" where correction && i == 0:
              ok = item["routine"] as? Bool == true && a["id"] as? String == "aaaaaaaaaaaaaaaa"
              if ok, let text = a["text"] as? String {
                field.insertText(text, replacementRange: field.selectedRange())
              }
            case "revise" where correction && i == 1:
              let edit = try FieldRevision(a)
              ok =
                item["routine"] as? Bool == true && edit.id == "aaaaaaaaaaaaaaaa"
                && edit.before == before && !before.isEmpty
                && field.selectedRange().location == before.utf16.count
              if ok {
                field.insertText(
                  edit.after, replacementRange: NSRange(location: 0, length: before.utf16.count))
              }
            case "type" where voice && !correction:
              let target = RoutineInput.Target(
                role: "AXTextArea", label: "Document", editable: true,
                emptySelection: field.selectedRange().length == 0)
              ok =
                item["routine"] as? Bool == true && RoutineInput.allows(a, app: app, target: target)
              if ok, let text = a["text"] as? String {
                field.insertText(text, replacementRange: field.selectedRange())
              }
            case "scroll" where !voice:
              let lines = a["lines"] as? Int ?? 0
              field.scroll(NSPoint(x: 0, y: max(0, y - CGFloat(lines) * area.verticalLineScroll)))
            case "key" where !voice:
              ok = item["routine"] as? Bool == true && RoutineInput.allows(a, app: app)
              if ok && a["key"] as? String == "pagedown" {
                area.pageDown(nil)
              } else if ok && a["key"] as? String == "pageup" {
                area.pageUp(nil)
              } else {
                ok = false
              }
              if ok {
                // NSScrollView animates page moves across several run-loop
                // iterations. Publish the actual viewport, not a cached pre-move image.
                for _ in 0..<45 {
                  try await Task.sleep(for: .milliseconds(10))
                  if abs(field.visibleRect.minY - y) > 0 && first < 0 {
                    first = Int((clock() - ended) * 1000)
                  }
                  if abs(field.visibleRect.minY - y) >= 390 { break }
                }
              }
            case "select_text" where !voice:
              print(
                "REFERENCE", i, prior?.window == win, prior?.text == a["text"] as? String,
                a["then"] is NSNull, a.count)
              if let literal = try? ExactText.literal(
                a, request: input, readback: prior?.resolve(window: win, now: clock())),
                a["then"] is NSNull,
                let range = try? ExactText.unique(
                  literal, visible: field.string, start: 0, total: (field.string as NSString).length
                )
              {
                field.setSelectedRange(range)
                let selection = (field.string as NSString).substring(with: field.selectedRange())
                match = i == 1 ? selection == "ZEBRA" : i == 8 && input.contains(selection)
              } else {
                ok = false
              }
            default: ok = false
            }
          }
          failure = failure || !ok
          bridge.send([
            "event": "receipt", "epoch": 1, "id": id, "result": ok ? "ok" : "blocked",
            "info": ok
              ? (op == "select_text"
                ? "Exact selection verified."
                : op == "insert"
                  ? "Verified inserted range. Nothing submitted." : "Input dispatched")
              : "Unavailable",
          ])
          try frame(true)
        }
        if first == -1 && (match || !actions.isEmpty) { first = Int((clock() - ended) * 1000) }
      }
      let diff = field.visibleRect.minY - y
      if voice {
        let words = field.string.filter { $0.isLetter || $0.isNumber }
        if correction {
          match = words == (i == 0 ? "今天下午开会" : "明天上午开会")
        } else if i < 2 {
          match = words == (i == 0 ? "今天阳光很好" : "今天阳光很好明天一起去爬山") && field.string.hasPrefix(before)
        } else {
          match =
            (words.contains("周三") || words.contains("星期三"))
            && (words.contains("下午三点") || words.contains("下午3点") || words.contains("1500"))
            && words.contains("青松会议室") && words.count <= 60
        }
      } else if (3...7).contains(i) {
        let distance = (i == 5 || i == 7) ? -diff : diff
        match = i < 6 ? distance > 0 && distance < 300 : distance >= 300 && distance <= 420
      }
      if voice {
        print(
          "RECOGNITION", scenario, i, input.contains(correction ? "开会" : ["阳光", "爬山", "青松"][i]),
          field.string.count, field.string.contains("青松"), field.string.contains("周三"))
      }
      let success =
        match && !failure && !asked && (voice || field.string == before)
        && actions.count == (!voice && (i == 0 || i == 2) ? 0 : 1)
      if success { passed += 1 }
      print(
        "MEMORY", scenario, i, success, first, Int(diff), actions.joined(separator: ","), asked,
        failure)
      fflush(stdout)
    }
    XCTAssertEqual(passed, requests.count)
  }

  private func XCTUnwrapOrSkip(_ directory: String?) throws -> String {
    guard let directory else { throw XCTSkip("Requires generated speech and live model services") }
    return directory
  }
}
