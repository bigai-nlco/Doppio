import AppKit
import CryptoKit

/// Only fixed HTTPS destinations. The model provides search text, never a URL.
enum Chrome {
  static let bundle = "com.google.Chrome"
  static let home = URL(string: "https://www.google.com/")!

  static func safeLink(_ url: URL) -> Bool {
    guard url.scheme == "https", let host = url.host?.lowercased(), host.contains("."),
      host.last?.isLetter == true, !host.hasSuffix(".local"), !host.hasSuffix(".localhost"),
      url.port == nil, url.user == nil, url.password == nil,
      !RoutineInput.sensitive(url.absoluteString.removingPercentEncoding ?? url.absoluteString),
      !["dmg", "exe", "pkg", "zip", "app", "sh", "mobileconfig"].contains(
        url.pathExtension.lowercased())
    else { return false }
    return true
  }

  /// A projection hint only. No URL, URL part or action authority leaves the Mac.
  static func sameListing(page: URL?, link: URL?) -> Bool {
    guard let page, let link, safeLink(page), safeLink(link) else { return false }
    return page.host == link.host && page.path == link.path && page.query != link.query
  }

  static func resultHost(page: URL?, link: URL?) -> String? {
    guard let page, page.scheme == "https", page.host == home.host, page.path == "/search",
      page.user == nil, page.password == nil, page.port == nil,
      let link, safeLink(link), let host = link.host?.lowercased(),
      !["google.com", "googleadservices.com", "doubleclick.net", "localhost"].contains(where: {
        host == $0 || host.hasSuffix("." + $0)
      })
    else { return nil }
    return host
  }

  static let mail = URL(string: "https://mail.google.com/mail/")!

  /// Keep the URL and any draft identifiers local. Only the state change is
  /// evidence for the controller. A new-message editor is never a launch URL.
  static func hasEditor(_ page: URL) -> Bool {
    guard isMailbox(page), let parts = URLComponents(url: page, resolvingAgainstBaseURL: false)
    else { return false }
    let query = parts.queryItems ?? []
    let hash = (parts.percentEncodedFragment ?? "").split(separator: "?", maxSplits: 1)
    let route =
      hash.count == 2 ? URLComponents(string: "?" + String(hash[1]))?.queryItems ?? [] : []
    return query.contains { ["view", "tf"].contains($0.name) && $0.value == "cm" }
      || (query + route).contains { $0.name == "compose" && $0.value?.isEmpty == false }
  }

  static func isSend(_ name: String) -> Bool {
    // Gmail wraps shortcut hints in Unicode directional marks.
    let normalized = String(name.unicodeScalars.filter { $0.properties.generalCategory != .format })
      .trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    return ["send", "发送", "傳送", "寄出"].contains { title in
      normalized == title || normalized.hasPrefix(title + " (") || normalized.hasPrefix(title + "（")
    }
  }

  static func isMailbox(_ page: URL) -> Bool {
    page.scheme == "https" && page.host == "mail.google.com" && page.port == nil
      && page.user == nil && page.password == nil
      && (page.path == "/mail" || page.path.hasPrefix("/mail/"))
  }

  static func service(_ page: URL) -> String? {
    if isMailbox(page) { return "gmail" }
    guard page.scheme == "https", page.port == nil, page.user == nil, page.password == nil
    else { return nil }
    return page.host == "excalidraw.com" ? "excalidraw" : nil
  }

  /// Check the actual web area, never the title bar or a model's URL guess.
  /// Redirects may change the account path and Gmail's view query key.
  static func matches(_ requested: URL, actual: URL) -> Bool {
    guard requested.scheme == "https", actual.scheme == "https", actual.port == nil,
      actual.user == nil, actual.password == nil, requested.host == actual.host
    else { return false }
    func parameter(_ page: URL, _ key: String) -> String? {
      URLComponents(url: page, resolvingAgainstBaseURL: false)?.queryItems?
        .first(where: { $0.name == key })?.value
    }
    if isMailbox(requested) { return requested == mail && isMailbox(actual) && !hasEditor(actual) }
    guard requested.path == actual.path else { return false }
    guard requested.host == home.host, requested.path == "/search" else { return true }
    guard let wanted = parameter(requested, "q"),
      let visible = URL(string: actual.absoluteString.replacingOccurrences(of: "+", with: "%20"))
    else { return false }
    return parameter(visible, "q") == wanted
  }

  /// Resolve a web control through Chrome's visible accessibility tree. Keep
  /// the page address local. Never trust a page title or an image of a URL.
  static func webTarget(_ point: CGPoint, on surface: Surface) -> (page: URL, send: Bool)? {
    guard surface.app == bundle, surface.bounds.contains(point) else { return nil }
    var hit: AXUIElement?
    let root = AXUIElementCreateSystemWide()
    AXUIElementSetMessagingTimeout(root, 0.08)
    guard AXUIElementCopyElementAtPosition(root, Float(point.x), Float(point.y), &hit) == .success,
      var node = hit
    else { return nil }
    var send = false
    for _ in 0..<36 {
      var pid: pid_t = 0
      guard AXUIElementGetPid(node, &pid) == .success, pid == surface.pid else { return nil }
      AXUIElementSetMessagingTimeout(node, 0.04)
      let role = Accessibility.attribute(node, kAXRoleAttribute) as? String
      if role == "AXButton" {
        let title = (Accessibility.attribute(node, kAXTitleAttribute) as? String) ?? ""
        let label = (Accessibility.attribute(node, kAXDescriptionAttribute) as? String) ?? ""
        send = send || isSend(title) || isSend(label)
      }
      if role == "AXWebArea" {
        guard let url = Accessibility.attribute(node, kAXURLAttribute) as? URL else { return nil }
        return (url, send)
      }
      guard let parent = Accessibility.attribute(node, kAXParentAttribute),
        CFGetTypeID(parent) == AXUIElementGetTypeID()
      else { return nil }
      node = parent as! AXUIElement
    }
    return nil
  }

  static func sendBinding(_ data: Message, on surface: Surface) throws -> String {
    guard data.count == 5, data["op"] as? String == "send_visible",
      let recipient = data["recipient"] as? String, (1...254).contains(recipient.count),
      let subject = data["subject"] as? String, subject.count <= 200,
      (recipient + subject).rangeOfCharacter(from: .controlCharacters) == nil,
      let point = surface.point(data), let item = webTarget(point, on: surface),
      item.send, isMailbox(item.page)
    else { throw Failure("Cannot verify Gmail’s Send button. Inspect the draft in Chrome.") }
    return Data(SHA256.hash(data: Data(item.page.absoluteString.utf8))).base64EncodedString()
  }

  static func pageBinding(_ surface: Surface) throws -> String {
    let point = CGPoint(x: surface.bounds.midX, y: surface.bounds.midY)
    guard let item = webTarget(point, on: surface), !isMailbox(item.page),
      ["http", "https"].contains(item.page.scheme)
    else {
      throw Failure("Cannot identify the game page in Chrome")
    }
    return Data(SHA256.hash(data: Data(item.page.absoluteString.utf8))).base64EncodedString()
  }

  static func search(_ data: Message) throws -> URL {
    guard data.count == 2, data["op"] as? String == "search",
      let query = data["query"] as? String, query.unicodeScalars.count <= 384,
      !query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
      query.rangeOfCharacter(from: .controlCharacters) == nil
    else { throw Failure("Invalid search terms") }
    var page = URLComponents(
      url: home.appendingPathComponent("search"), resolvingAgainstBaseURL: false)
    page?.queryItems = [URLQueryItem(name: "q", value: query)]
    // Google uses form-style query decoding. A literal + must remain a plus.
    let queryString = page?.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B")
    page?.percentEncodedQuery = queryString
    guard let url = page?.url else { throw Failure("Invalid search") }
    return url
  }

  @MainActor static func launch(_ page: URL, capture: Capture? = nil) throws {
    guard let target = Adapters.installed("chrome"), target.id == bundle,
      page.scheme == "https", page.host == "www.google.com", page.user == nil,
      page.password == nil, page.port == nil, ["/", "/search"].contains(page.path)
    else { throw Failure("Google Chrome is unavailable") }
    try capture?.expect(target.id, page: page)
    NSWorkspace.shared.open(
      [page], withApplicationAt: target.url, configuration: NSWorkspace.OpenConfiguration())
  }
}
