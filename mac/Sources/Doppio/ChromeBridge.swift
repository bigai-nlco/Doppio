import AppKit
import Carbon
import Darwin

/// The host is a local, two-phase writer. The wire contains no selectors, script
/// or arbitrary debugger commands. Never fall back after preparing a request.
enum ChromeBridge {
  static var endpoint: String {
    FileManager.default.homeDirectoryForCurrentUser
      .appendingPathComponent("Library/Application Support/Doppio/browser/commands.sock").path
  }

  static var available: Bool {
    var info = stat()
    return lstat(endpoint, &info) == 0 && info.st_uid == getuid()
      && (info.st_mode & S_IFMT) == S_IFSOCK && info.st_mode & 0o077 == 0
  }

  enum Effect: String, Codable {
    case navigation, route, popup, focus, checked, expanded, selected, scroll, value
  }

  struct Reply: Decodable {
    let status: String
    let effect: Effect?
    let ticket: String?
    let reason: String?
  }

  // Opening a new destination still uses the existing link policy. An
  // already-visible web document may also be on a LAN or loopback origin.
  static func webDocument(_ url: URL) -> Bool {
    ["http", "https"].contains(url.scheme) && url.host != nil && url.user == nil
      && url.password == nil
  }

  struct Request: Encodable {
    let phase = "prepare"
    let op: String
    let url: String
    let window: [CGFloat]
    let x: CGFloat
    let y: CGFloat
    var href: String?
    var bounds: [CGFloat]?
    var name: String?
    var lines: Int?
    var text: String?
    var key: String?
    var field: Bool?

    init?(_ op: String, page: URL, window: CGRect, viewport: CGRect, point: CGPoint) {
      guard ChromeBridge.webDocument(page), window.contains(point), viewport.contains(point),
        viewport.width > 0, viewport.height > 0
      else { return nil }
      self.op = op
      self.window = [window.minX, window.minY, window.width, window.height]
      self.url = page.absoluteString
      x = (point.x - viewport.minX) / viewport.width
      y = (point.y - viewport.minY) / viewport.height
    }
  }

  struct Binding {
    let document: AXUIElement
    let viewport: CGRect
    let url: URL

    init?(_ surface: Surface) {
      guard surface.app == Chrome.bundle, !IsSecureEventInputEnabled(),
        let page = Accessibility.document(surface),
        let rect = BrowserFields.bounds(of: page),
        let link = Accessibility.attribute(page, kAXURLAttribute) as? URL,
        ChromeBridge.webDocument(link)
      else { return nil }
      document = page
      viewport = rect
      url = link
    }

    func matches(_ surface: Surface) -> Bool {
      guard let other = Binding(surface) else { return false }
      return CFEqual(document, other.document) && url == other.url && viewport == other.viewport
    }
  }

  private final class Channel: @unchecked Sendable {
    let fd: Int32
    init(path: String) throws {
      let descriptor = socket(AF_UNIX, SOCK_STREAM, 0)
      guard descriptor >= 0 else { throw LinkRefusal.unavailable }
      fd = descriptor
      var address = sockaddr_un()
      address.sun_family = sa_family_t(AF_UNIX)
      address.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
      let bytes = path.utf8CString.map { UInt8(bitPattern: $0) }
      guard bytes.count <= MemoryLayout.size(ofValue: address.sun_path) else {
        throw LinkRefusal.unavailable
      }
      withUnsafeMutableBytes(of: &address.sun_path) { $0.copyBytes(from: bytes) }
      var yes: Int32 = 1
      var timeout = timeval(tv_sec: 3, tv_usec: 0)
      let size = socklen_t(MemoryLayout.size(ofValue: timeout))
      guard setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &yes, 4) == 0,
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, size) == 0,
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, size) == 0,
        withUnsafePointer(
          to: &address,
          {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
              Darwin.connect(descriptor, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
          }) == 0
      else { throw LinkRefusal.unavailable }
    }

    deinit { Darwin.close(fd) }

    func send<T: Encodable>(_ value: T) throws {
      var data = try JSONEncoder().encode(value)
      data.append(10)
      guard data.count <= 32768,
        data.withUnsafeBytes({
          Darwin.send(fd, $0.baseAddress, $0.count, MSG_DONTWAIT)
        }) == data.count
      else { throw LinkRefusal.unavailable }
    }

    func receive() throws -> Reply {
      var data = Data()
      var buffer = [UInt8](repeating: 0, count: 1024)
      let limit = ContinuousClock.now.advanced(by: .seconds(3))
      while data.count < 4096, ContinuousClock.now < limit {
        let count = Darwin.recv(fd, &buffer, 1024, 0)
        guard count > 0 else { break }
        data.append(contentsOf: buffer.prefix(count))
        if data.last == 10 { return try JSONDecoder().decode(Reply.self, from: data) }
      }
      throw LinkRefusal.unavailable
    }
  }

  @MainActor static func execute(
    _ request: Request, path: String = endpoint, authorize: () -> Bool, starting: () -> Void
  ) async throws -> Reply {
    try Task.checkCancellation()
    let (channel, ready) = try await Task.detached(priority: .userInitiated) {
      let channel = try Channel(path: path)
      try channel.send(request)
      return (channel, try channel.receive())
    }.value
    guard ready.status == "ready", let ticket = ready.ticket, UUID(uuidString: ticket) != nil
    else { throw ready.reason == "obscured" ? LinkRefusal.hit : LinkRefusal.identity }
    guard !Task.isCancelled, authorize() else {
      try? channel.send(["phase": "abort", "ticket": ticket])
      throw Failure("View changed before dispatch")
    }
    // No suspension point between final authority check and the bounded write.
    starting()
    try channel.send(["phase": "commit", "ticket": ticket])
    return try await Task.detached(priority: .userInitiated) { try channel.receive() }.value
  }
}
