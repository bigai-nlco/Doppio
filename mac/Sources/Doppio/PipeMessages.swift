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

enum ServiceEvent: String, CaseIterable {
  case ready, fatal, idle, release, listening, question, status, pause, error
  case reply, partial, utterance, invalidate, overlay, pcm, metric, action
  case frameAck = "frame_ack"
  case micError = "mic_error"
  case pcmEnd = "pcm_end"
  case targetWindow = "target_window"
  case confirmationText = "confirmation_text"
  case confirmationOnset = "confirmation_onset"

  // JSONSerialization bridges both booleans and numbers to NSNumber. A plain
  // Swift cast can accept true as serial 1 or a numeric 1 as a permission flag.
  private static func counter(_ value: Any?) -> Bool {
    guard let number = value as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID(),
      !CFNumberIsFloatType(number), let count = number as? Int
    else { return false }
    return count >= 0
  }

  private static func flag(_ value: Any?) -> Bool {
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
    case .status:
      if let elapsed = record["voice_elapsed_ms"], !Self.counter(elapsed) { return nil }
      if let action = record["playback"],
        !["hold", "resume", "discard"].contains(action as? String ?? "")
      {
        return nil
      }
      if let spoken = record["progress_voice"], !Self.flag(spoken) { return nil }
    case .invalidate:
      if let flag = record["voice_commit"], !Self.flag(flag) { return nil }
      if let serial = record["takeover"], !(serial is NSNull) {
        guard Self.counter(serial), (serial as? Int) != 0 else { return nil }
      }
    case .frameAck:
      guard Self.counter(record["seq"]) else { return nil }
    case .action, .targetWindow:
      guard Self.counter(record["seq"]), record["window"] is String, record["id"] is String
      else { return nil }
      if self == .targetWindow {
        guard Self.flag(record["present"]) else { return nil }
      } else if let routine = record["routine"], !Self.flag(routine) {
        return nil
      }
      if let raw = record["document_focus"], !(raw is NSNull) {
        guard self == .action, let id = raw as? String, id.utf8.count == 16,
          id.utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) }),
          record["routine"] as? Bool == true, let action = record["action"] as? Message,
          let op = action["op"] as? String,
          ["scroll", "type", "select_text", "style_text"].contains(op)
            || (op == "key" && ["pageup", "pagedown"].contains(action["key"] as? String ?? ""))
        else { return nil }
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

struct SheetReturn {
  let press: String
  let parent: String
  let turn: Int
}

/// The two larger records have their own encoders on Snapshot and InputReceipt.
enum ClientMessage {
  static func start(
    epoch: Int, mic: Bool, voice: Bool, control: Bool, proactive: Bool, assisted: Bool,
    pace: String, effort: String, instructions: String, apps: [String]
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
    return data
  }

  static func end(epoch: Int, stop: Bool) -> Message {
    ["event": "control", "epoch": epoch, "mode": stop ? "stop" : "pause"]
  }

  static func controls(
    epoch: Int, window: String, seq: Int, items: [Message], page: URL? = nil,
    incomplete: Bool = false, staticSheet: Bool = false, documentFocus: String? = nil,
    shortcutScope: String? = nil
  )
    -> Message
  {
    var data: Message = [
      "event": "controls", "epoch": epoch, "window": window, "seq": seq, "items": items,
    ]
    if staticSheet && !incomplete && items.isEmpty && page == nil && documentFocus == nil
      && shortcutScope == nil
    {
      data["static_sheet"] = true
    }
    if let documentFocus { data["document_focus"] = documentFocus }
    if incomplete {
      data["items"] = [Message]()
      data["incomplete"] = true
      return data
    }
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

  static func viewChanged(epoch: Int, sheet: SheetReturn? = nil) -> Message {
    var value: Message = ["event": "view_changed", "epoch": epoch]
    if let sheet {
      value["sheet_return"] =
        ["press": sheet.press, "parent": sheet.parent, "turn": sheet.turn] as Message
    }
    return value
  }

  static func timing(epoch: Int, turn: Int, name: String, ms: Double) -> Message {
    ["event": "timing", "epoch": epoch, "turn": turn, "name": name, "ms": max(0, ms)]
  }
}
