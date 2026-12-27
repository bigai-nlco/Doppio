import Foundation

/// JSON lines on the two inherited pipes. No file access or session state.
enum PipeRecord {
  static func encode(_ message: Message) throws -> Data {
    var data = try JSONSerialization.data(withJSONObject: message)
    data.append(10)
    return data
  }

  static func decode(_ data: Data) throws -> Message? {
    try JSONSerialization.jsonObject(with: data) as? Message
  }
}

/// Byte offsets into the locally committed submission. The service supplies no literal.
struct TaskSpan {
  let turn: Int
  let id: Int
  let start: Int
  let end: Int

  init?(_ value: Any?) {
    guard let span = value as? Message, span.count == 4,
      ServiceEvent.counter(span["turn"]), let turn = span["turn"] as? Int,
      ServiceEvent.counter(span["id"]), let id = span["id"] as? Int, id > 0,
      ServiceEvent.counter(span["start"]), let start = span["start"] as? Int,
      ServiceEvent.counter(span["end"]), let end = span["end"] as? Int,
      start < end, end <= 20_000
    else { return nil }
    self.turn = turn
    self.id = id
    self.start = start
    self.end = end
  }

  func text(in submission: String) -> String? {
    let bytes = submission.utf8
    guard end <= bytes.count else { return nil }
    return String(bytes: bytes.dropFirst(start).prefix(end - start), encoding: .utf8)
  }
}

struct TaskRow: Identifiable, Equatable {
  enum Status: String {
    case running, waiting, paused, watching, finished, cancelled, failed, review
  }

  enum Receipt: String {
    case none, pending, acknowledged, unconfirmed
  }

  let id: Int
  let title: String
  let status: Status
  let steps: Int
  let proposals: Int
  let receipt: Receipt
  let parent: Int?
  let bookmark: String?
  let handoff: Bool
  let resumable: Bool
  let progress: [String]

  var liveRequest: Bool {
    bookmark == nil && [.running, .paused, .waiting, .review].contains(status)
  }

  private static func milestones(_ value: Any?) -> [String]? {
    guard let value else { return [] }
    guard let items = value as? [Message], items.count <= 12 else { return nil }
    var result: [String] = []
    for item in items {
      guard item.count == 3, ServiceEvent.counter(item["step"]), let step = item["step"] as? Int,
        let op = item["operation"] as? String, (1...32).contains(op.utf8.count),
        op.utf8.allSatisfy({ (97...122).contains($0) || $0 == 95 }),
        let outcome = item["outcome"] as? String,
        ["pending", "unconfirmed", "acknowledged", "observed"].contains(outcome)
      else { return nil }
      result.append("Step \(step) · \(op) · \(outcome)")
    }
    return result
  }

  static func decode(_ record: Message) -> [TaskRow]? {
    guard let items = record["items"] as? [Message], items.count <= 16 else { return nil }
    var rows: [TaskRow] = []
    for item in items {
      let keys: Set<String> = [
        "id", "title", "status", "steps", "proposals", "receipt", "parent", "bookmark",
        "handoff", "resumable", "progress",
      ]
      if let parent = item["parent"], !(parent is NSNull) {
        guard ServiceEvent.counter(parent), parent as? Int != 0 else { return nil }
      }
      if let key = item["bookmark"], !(key is NSNull) {
        guard let key = key as? String, key.utf8.count == 32,
          key.utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) })
        else { return nil }
      }
      guard keys.isSuperset(of: item.keys), ServiceEvent.counter(item["id"]),
        let progress = milestones(item["progress"]),
        item["handoff"] == nil || ServiceEvent.flag(item["handoff"]),
        item["resumable"] == nil || ServiceEvent.flag(item["resumable"]),
        let id = item["id"] as? Int, id > 0, !rows.contains(where: { $0.id == id }),
        let title = item["title"] as? String, title.unicodeScalars.count <= 72,
        let status = Status(rawValue: item["status"] as? String ?? ""),
        ServiceEvent.counter(item["steps"]), let steps = item["steps"] as? Int,
        ServiceEvent.counter(item["proposals"]), let proposals = item["proposals"] as? Int,
        let receipt = Receipt(rawValue: item["receipt"] as? String ?? "")
      else { return nil }
      rows.append(
        TaskRow(
          id: id, title: title, status: status, steps: steps, proposals: proposals, receipt: receipt,
          parent: item["parent"] as? Int, bookmark: item["bookmark"] as? String,
          handoff: item["handoff"] as? Bool ?? false,
          resumable: item["resumable"] as? Bool ?? (status == .paused && proposals == 0),
          progress: progress))
    }
    return rows
  }
}

enum ServiceEvent: String, CaseIterable {
  case ready, fatal, idle, release, listening, question, status, pause, error
  case reply, partial, utterance, invalidate, overlay, pcm, metric, action, tasks
  case frameAck = "frame_ack"
  case micError = "mic_error"
  case pcmEnd = "pcm_end"
  case targetWindow = "target_window"
  case confirmationText = "confirmation_text"
  case confirmationOnset = "confirmation_onset"

  // JSONSerialization bridges both booleans and numbers to NSNumber. A plain
  // Swift cast can accept true as serial 1 or a numeric 1 as a permission flag.
  fileprivate static func counter(_ value: Any?) -> Bool {
    guard let number = value as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID(),
      !CFNumberIsFloatType(number), let count = number as? Int
    else { return false }
    return count >= 0
  }

  fileprivate static func flag(_ value: Any?) -> Bool {
    guard let number = value as? NSNumber else { return false }
    return CFGetTypeID(number) == CFBooleanGetTypeID()
  }

  init?(record: Message) {
    guard let name = record["event"] as? String else { return nil }
    self.init(rawValue: name)
    if self == .ready || self == .fatal { return }
    guard Self.counter(record["epoch"]), Self.counter(record["turn"]) else { return nil }
    switch self {
    case .confirmationOnset, .confirmationText:
      guard let id = record["id"] as? String, (1...128).contains(id.utf8.count) else { return nil }
      if self == .confirmationText {
        guard let text = record["text"] as? String, (1...5000).contains(text.unicodeScalars.count)
        else { return nil }
      }
    case .invalidate:
      if let aside = record["aside"], !Self.flag(aside) { return nil }
      if let serial = record["takeover"], !(serial is NSNull) {
        guard Self.counter(serial), (serial as? Int) != 0 else { return nil }
      }
    case .tasks:
      guard record["automatic"] == nil || Self.flag(record["automatic"]),
        let rows = TaskRow.decode(record)
      else { return nil }
      guard let turn = record["turn"] as? Int else { return nil }
      if let flag = record["clarifying"] {
        guard Self.flag(flag) else { return nil }
        if flag as? Bool == true,
          ["revised", "queued", "resumed", "started"].contains(where: {
            record[$0] != nil && !(record[$0] is NSNull)
          })
        { return nil }
      }
      if let value = record["amendment"], !(value is NSNull) {
        guard let span = TaskSpan(value), span.turn <= turn, span.id == record["revised"] as? Int
        else { return nil }
      }
      if let value = record["started"], !(value is NSNull) {
        guard let span = TaskSpan(value), span.turn <= turn,
          record["revised"] == nil || record["revised"] is NSNull,
          record["resumed"] == nil || record["resumed"] is NSNull,
          record["queued"] == nil || record["queued"] is NSNull,
          rows.filter({ $0.id == span.id }).count == 1,
          rows.filter({ $0.status == .running }).count == 1,
          rows.contains(where: { $0.id == span.id && $0.liveRequest && $0.status == .running })
        else { return nil }
      }
      if let value = record["queued"], !(value is NSNull) {
        guard let span = TaskSpan(value), span.turn <= turn,
          record["revised"] == nil || record["revised"] is NSNull,
          record["resumed"] == nil || record["resumed"] is NSNull,
          rows.filter({ $0.id == span.id }).count == 1,
          let row = rows.first(where: { $0.id == span.id }),
          row.liveRequest, row.status == .paused, row.parent == nil, !row.handoff,
          row.steps == 0, row.proposals == 0, row.receipt == .none, row.progress.isEmpty
        else { return nil }
      }
      if let revised = record["revised"], !(revised is NSNull) {
        guard Self.counter(revised), let id = revised as? Int,
          rows.contains(where: { $0.id == id && $0.liveRequest })
        else { return nil }
      }
      if let resumed = record["resumed"], !(resumed is NSNull) {
        guard Self.counter(resumed), let id = resumed as? Int,
          record["revised"] == nil || record["revised"] is NSNull,
          rows.filter({ $0.status == .running }).count == 1,
          rows.contains(where: { $0.id == id && $0.liveRequest && $0.status == .running })
        else { return nil }
      }
    case .frameAck:
      guard Self.counter(record["seq"]) else { return nil }
    case .action, .targetWindow:
      guard Self.counter(record["seq"]), record["window"] is String, record["id"] is String
      else { return nil }
      if let task = record["literal_task"], !(task is NSNull) {
        guard self == .action, Self.counter(task), task as? Int != 0,
          let action = record["action"] as? Message, action["op"] as? String == "select_text"
        else { return nil }
      }
      if self == .targetWindow {
        guard Self.flag(record["present"]) else { return nil }
      } else if let routine = record["routine"], !Self.flag(routine) {
        return nil
      }
      if let raw = record["approval"], !(raw is NSNull) {
        guard self == .action, let value = raw as? String, ActionApproval(rawValue: value) != nil,
          record["routine"] as? Bool != true,
          let action = record["action"] as? Message, let op = action["op"] as? String,
          ActionApproval.operations.contains(op)
        else { return nil }
      }
    default: break
    }
  }
}

/// The two larger records have their own encoders on Snapshot and InputReceipt.
enum ClientMessage {
  static func start(
    epoch: Int, mic: Bool, voice: Bool, control: Bool, proactive: Bool, assisted: Bool,
    pace: String, effort: String, instructions: String, apps: [String], saved: [Message] = []
  ) -> Message {
    var data: Message = [
      "event": "control", "mode": "start", "epoch": epoch, "mic": mic,
      "pace": control && pace == "normal" ? "fast" : pace,
      "effort": control && effort == "default" ? "none" : effort,
      "instructions": instructions, "apps": apps,
      "continuous": control, "voice": voice, "control": control, "proactive": proactive,
      "assisted": assisted,
    ]
    if control { data["revision"] = true }
    if !saved.isEmpty { data["saved"] = saved }
    return data
  }

  static func end(epoch: Int, stop: Bool) -> Message {
    ["event": "control", "epoch": epoch, "mode": stop ? "stop" : "pause"]
  }

  static func controls(
    epoch: Int, window: String, seq: Int, items: [Message], page: URL? = nil,
    incomplete: Bool = false, partial: Bool = false, shortcutScope: String? = nil
  )
    -> Message
  {
    var data: Message = [
      "event": "controls", "epoch": epoch, "window": window, "seq": seq, "items": items,
    ]
    if incomplete {
      data["items"] = [Message]()
      data["incomplete"] = true
      return data
    }
    if partial { data["partial"] = true }
    if let shortcutScope { data["shortcut_scope"] = shortcutScope }
    guard let page else { return data }
    if let service = Chrome.service(page) {
      data["service"] = service
      data["editor"] = Chrome.hasEditor(page)
    } else if ["http", "https"].contains(page.scheme) {
      data["service"] = "other"
    }
    return data
  }

  static func audio(epoch: Int, pcm: Data) -> Message {
    ["event": "audio", "epoch": epoch, "pcm": pcm.base64EncodedString()]
  }

  static func say(epoch: Int, text: String) -> Message {
    ["event": "say", "epoch": epoch, "text": text]
  }

  enum QuestionPhase {
    case ask(String), close, redirect
  }

  static func confirmation(epoch: Int, turn: Int, id: String, phase: QuestionPhase) -> Message {
    var data: Message = ["event": "confirmation", "epoch": epoch, "turn": turn, "id": id]
    switch phase {
    case .ask(let question):
      data["phase"] = "ask"
      data["question"] = question
    case .close: data["phase"] = "close"
    case .redirect: data["phase"] = "redirect"
    }
    return data
  }

  static func cancel(epoch: Int) -> Message { ["event": "cancel", "epoch": epoch] }

  static func takeover(epoch: Int, serial: Int) -> Message {
    ["event": "takeover", "epoch": epoch, "serial": serial]
  }

  static func viewChanged(epoch: Int) -> Message { ["event": "view_changed", "epoch": epoch] }

  static func timing(epoch: Int, turn: Int, name: String, ms: Double) -> Message {
    ["event": "timing", "epoch": epoch, "turn": turn, "name": name, "ms": max(0, ms)]
  }
}
