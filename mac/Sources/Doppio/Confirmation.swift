import Foundation

/// All authorization stays with the native writer. A model, a screen label or a
/// previous response can never supply an answer for the next request.
struct Confirmation {
  enum Answer { case proceed, cancel, clarify, redirect }

  let question: String
  let actionLabel: String
  let hint: String
  private let phrases: Set<String>

  static func chinese(_ text: String) -> Bool {
    text.range(of: #"\p{Han}"#, options: .regularExpression) != nil
  }

  init(_ approval: ActionApproval, chinese: Bool) {
    // Neither the spoken question nor the accepted answers can contain any
    // provider-controlled labels, account information or document contents.
    let english: String
    let mandarin: String
    switch approval {
    case .purchase:
      question = chinese ? "要完成当前显示的购买或付款吗？" : "Complete the purchase or payment shown here?"
      english = "Approve purchase"
      mandarin = "确认购买"
    case .admin:
      question =
        chinese ? "要执行当前显示的系统管理更改吗？" : "Make the administrator-level system change shown here?"
      english = "Approve system change"
      mandarin = "确认系统更改"
    }
    actionLabel = chinese ? mandarin : english
    phrases = [Self.normalized(english), Self.normalized(mandarin)]
    hint =
      chinese
      ? "请核对详情。点击下方按钮，或回复“\(actionLabel)”或“取消”。"
      : "Check the details. Use the buttons or reply “\(actionLabel)” or “Cancel”."
  }

  private static func normalized(_ text: String) -> String {
    text.lowercased().trimmingCharacters(
      in: .whitespacesAndNewlines.union(CharacterSet(charactersIn: ".!。！"))
    )
    .split(whereSeparator: \.isWhitespace).joined(separator: " ")
  }

  func spokenAnswer(_ text: String) -> Answer {
    // An acoustic echo is neither approval nor a fresh instruction.
    let punctuation = CharacterSet.punctuationCharacters.union(.whitespacesAndNewlines)
    if Self.normalized(text).trimmingCharacters(in: punctuation)
      == Self.normalized(question).trimmingCharacters(in: punctuation)
    {
      return .clarify
    }
    return answer(text)
  }

  func answer(_ text: String) -> Answer {
    let value = Self.normalized(text)
    if phrases.contains(value) { return .proceed }
    switch value {
    case "no", "no thanks", "stop", "cancel", "never mind", "don't", "不要", "不", "取消", "算了", "停止",
      "停一下":
      return .cancel
    case "yes", "ok", "okay", "sure", "go ahead", "好的", "可以", "好", "确认", "是", "是的":
      return .clarify
    default: return .redirect
    }
  }

  /// Material terms stay on this Mac. Labels and values are displayed literally,
  /// never interpreted as Markdown, spoken instructions, or accepted answers.
  static func details(_ data: Message, target: Surface, binding: String) -> String {
    func value(_ name: String) -> String { data[name] as? String ?? "" }
    func point(_ data: Message) -> String {
      guard let p = target.point(data) else { return "" }
      return "(\(Int(p.x)), \(Int(p.y)))"
    }
    let op = value("op")
    guard ActionApproval.operations.contains(op) else { return "" }
    var lines = [target.app, binding]
    switch op {
    case "press": break  // The local binding is the visible control title.
    case "fill": lines += (data["fields"] as? [Message] ?? []).compactMap { $0["text"] as? String }
    case "type", "insert": lines.append(value("text"))
    case "key":
      lines.append(
        ((data["modifiers"] as? [String] ?? []) + [value("key")]).joined(separator: " + "))
    case "click": lines.append(value("button") + " · " + point(data))
    case "drag": lines.append(point(data) + " → " + point(data["end"] as? Message ?? [:]))
    default: break
    }
    return lines.filter { !$0.isEmpty }.joined(separator: "\n")
  }
}
