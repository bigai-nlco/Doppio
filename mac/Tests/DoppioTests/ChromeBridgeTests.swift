import AppKit
import Darwin
import XCTest

@testable import Doppio

final class ChromeBridgeTests: XCTestCase {
  let window = CGRect(x: -1400, y: 50, width: 1200, height: 850)
  let viewport = CGRect(x: -1400, y: 160, width: 1200, height: 740)
  let page = URL(string: "https://example.org/")!

  func testWindowIsNotTheViewport() throws {
    let point = CGPoint(x: viewport.midX, y: viewport.midY)
    let request = try XCTUnwrap(
      ChromeBridge.Request("press", page: page, window: window, viewport: viewport, point: point))
    XCTAssertEqual(request.x, 0.5)
    XCTAssertEqual(request.y, 0.5)
    XCTAssertEqual(request.window, [-1400, 50, 1200, 850])
    for y in [window.minY, viewport.maxY] {
      XCTAssertNil(
        ChromeBridge.Request(
          "click", page: page, window: window, viewport: viewport, point: CGPoint(x: point.x, y: y))
      )
    }
    for value in [
      "chrome://extensions/", "file:///tmp/a", "https://user@site.test/", "data:text/html,test",
    ] {
      XCTAssertFalse(ChromeBridge.webDocument(URL(string: value)!))
    }
    XCTAssertTrue(ChromeBridge.webDocument(URL(string: "http://localhost:8080")!))
  }

  func testReceiptDoesNotElevateAnUnverifiedDelivery() {
    var receipt = InputReceipt(
      id: "x", result: "ok", info: "", postedAtNS: 55, browserEffect: .navigation)
    XCTAssertEqual(receipt.message(epoch: 1)["browser_effect"] as? String, "navigation")
    receipt = .refused("x", .interrupted, .started)
    XCTAssertNil(receipt.message(epoch: 1)["browser_effect"])
    XCTAssertNil(receipt.message(epoch: 1)["posted_at_ns"])
  }

  /// Local transport only. No desktop input, Chrome or user configuration.
  @MainActor func testAuthorityCheckedAfterPrepareAndNoReplayAfterDisconnect() async throws {
    for mode in ["abort", "commit", "lost"] {
      let dir = URL(fileURLWithPath: "/private/tmp").appendingPathComponent(UUID().uuidString)
      try FileManager.default.createDirectory(
        at: dir, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
      defer { try? FileManager.default.removeItem(at: dir) }
      let path = dir.appendingPathComponent("bridge.sock").path
      let listener = socket(AF_UNIX, SOCK_STREAM, 0)
      defer { Darwin.close(listener) }
      var address = sockaddr_un()
      address.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
      address.sun_family = sa_family_t(AF_UNIX)
      withUnsafeMutableBytes(of: &address.sun_path) {
        $0.copyBytes(from: path.utf8CString.map { UInt8(bitPattern: $0) })
      }
      let result = withUnsafePointer(to: &address) { p in
        p.withMemoryRebound(to: sockaddr.self, capacity: 1) {
          Darwin.bind(listener, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
        }
      }
      XCTAssertEqual(result, 0)
      XCTAssertEqual(listen(listener, 1), 0)
      let server = Task.detached { () -> String in
        let client = accept(listener, nil, nil)
        guard client >= 0 else { return "accept failed" }
        defer { Darwin.close(client) }
        func receive() -> Message {
          var b = [UInt8](repeating: 0, count: 4096)
          let n = recv(client, &b, 4096, 0)
          guard n > 0 else { return [:] }
          return ((try? JSONSerialization.jsonObject(with: Data(b.prefix(n)))) as? Message) ?? [:]
        }
        func reply(_ message: Message) {
          guard var data = try? JSONSerialization.data(withJSONObject: message) else { return }
          data.append(10)
          _ = data.withUnsafeBytes { Darwin.send(client, $0.baseAddress, $0.count, 0) }
        }
        guard receive()["phase"] as? String == "prepare" else { return "no prepare" }
        let ticket = UUID().uuidString
        reply(["status": "ready", "ticket": ticket])
        let frame = receive()
        guard frame["ticket"] as? String == ticket else { return "bad ticket" }
        if mode == "commit" { reply(["status": "verified", "effect": "scroll"]) }
        return frame["phase"] as? String ?? "missing"
      }
      let request = try XCTUnwrap(
        ChromeBridge.Request(
          "scroll", page: page, window: window, viewport: viewport,
          point: CGPoint(x: viewport.midX, y: viewport.midY)))
      var started = 0
      do {
        let reply = try await ChromeBridge.execute(
          request, path: path, authorize: { mode != "abort" }, starting: { started += 1 })
        XCTAssertEqual(mode, "commit")
        XCTAssertEqual(reply.effect, .scroll)
      } catch {
        XCTAssertNotEqual(mode, "commit")
      }
      let sent = await server.value
      XCTAssertEqual(sent, mode == "abort" ? "abort" : "commit")
      XCTAssertEqual(started, mode == "abort" ? 0 : 1)
    }
  }
}
