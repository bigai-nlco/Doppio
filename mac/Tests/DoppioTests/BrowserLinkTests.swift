import AppKit
import CryptoKit
import XCTest

@testable import Doppio

/// Geometry and identity fixtures only. No AX queries, mouse posting or page loads.
final class BrowserLinkTests: XCTestCase {
  private let surface = Surface(
    app: Chrome.bundle, pid: 12, id: 31, bounds: CGRect(x: 0, y: 0, width: 801, height: 501))
  private let bounds = CGRect(x: 100, y: 120, width: 500, height: 100)
  private let heading = CGRect(x: 106, y: 124, width: 212, height: 20)
  private let result = "https://www.example.org/guide"
  private let search = "https://www.google.com/search?q=a+guide"

  private func identity(
    labels: [String] = ["A guide"], rect: CGRect? = nil, destination: String? = nil,
    page: String? = nil, root: CFHashCode = 44, element: CFHashCode = 78
  ) -> BrowserLink.Identity? {
    BrowserLink.Identity(
      surface: surface, labels: labels, bounds: rect ?? bounds,
      url: URL(string: destination ?? result)!,
      page: URL(string: page ?? search)!, root: root, element: element)
  }

  func testNavigationArrivalRequiresExactChangedDestinationAndOriginalWindow() throws {
    let source = URL(string: search)
    let next = search + "&page=2"
    let url = URL(string: next)
    XCTAssertTrue(Chrome.sameListing(page: source, link: url))
    XCTAssertFalse(Chrome.sameListing(page: source, link: source))
    XCTAssertFalse(Chrome.sameListing(page: source, link: URL(string: result)))
    XCTAssertFalse(
      Chrome.sameListing(page: source, link: URL(string: "http://www.google.com/search?q=2")))
    let proof = try XCTUnwrap(identity(destination: next))
    XCTAssertTrue(proof.arrived(at: url, on: surface))
    XCTAssertFalse(proof.arrived(at: source, on: surface))
    XCTAssertFalse(proof.arrived(at: nil, on: surface))
    let other = Surface(app: surface.app, pid: surface.pid, id: 32, bounds: surface.bounds)
    XCTAssertFalse(proof.arrived(at: url, on: other))
    XCTAssertFalse(try XCTUnwrap(identity(destination: search)).arrived(at: source, on: surface))
  }

  @MainActor func testWrappedHeadingResolvesOnceAndPostsOnlyAtProvenPoint() throws {
    let original = CGPoint(x: bounds.midX, y: bounds.midY)
    XCTAssertFalse(heading.contains(original))
    var probes: [CGPoint] = []
    let point = try XCTUnwrap(
      BrowserLink.hitPoint(
        bounds: bounds, window: surface.bounds,
        children: [("AXGroup", bounds), ("AXButton", bounds), ("AXHeading", heading)]
      ) {
        probes.append($0)
        return self.heading.contains($0)
      })
    XCTAssertEqual(point, CGPoint(x: heading.midX, y: heading.midY))
    XCTAssertEqual(probes, [point])
    let link = try XCTUnwrap(identity())
    XCTAssertTrue(link.accepts(["op": "press", "id": link.id], point: point, on: surface))
    var events: [CGEvent] = []
    _ = try AgentPointer.deliver(
      AgentPointer.events(for: .click, at: point, on: surface),
      permitted: { self.heading.contains(point) },
      post: { events.append($0) })
    XCTAssertEqual(events.map(\.type), [.mouseMoved, .leftMouseDown, .leftMouseUp])
    XCTAssertTrue(events.allSatisfy { $0.location == point && $0.flags.isEmpty })
  }

  func testChildGeometryIsNeverAuthorityOverAnotherLinkOrAnObstruction() {
    let label = heading.offsetBy(dx: 10, dy: 44)
    let point = BrowserLink.hitPoint(
      bounds: bounds, window: surface.bounds,
      children: [("AXHeading", heading), ("AXStaticText", label)]
    ) { point in
      // First location is covered by another link.
      label.contains(point)
    }
    XCTAssertEqual(point, CGPoint(x: label.midX, y: label.midY))
    let partial = CGRect(x: 180, y: 126, width: 290, height: 60)
    var checks = [CGPoint]()
    let children = (0..<100).map { ("AXStaticText", heading.offsetBy(dx: CGFloat($0), dy: 0)) }
    XCTAssertNil(
      BrowserLink.hitPoint(bounds: bounds, window: partial, children: children) {
        checks.append($0)
        return false
      })
    XCTAssertFalse(checks.isEmpty)
    XCTAssertLessThanOrEqual(checks.count, 12)
    XCTAssertTrue(checks.allSatisfy { partial.contains($0) && self.bounds.contains($0) })
    XCTAssertNil(
      BrowserLink.hitPoint(bounds: bounds, window: .zero, children: []) { _ in
        XCTFail("No visible link")
        return true
      })
  }

  func testStableNativeIDRequiresTheSameElementDocumentURLAndFrame() throws {
    let link = try XCTUnwrap(identity())
    let center = CGPoint(x: bounds.midX, y: bounds.midY)
    let raw = "\(surface.identity)|AXLink|A guide|\(center)|\(result)|\(search)|44|78"
    let expected = SHA256.hash(data: Data(raw.utf8)).prefix(8)
      .map { String(format: "%02x", $0) }.joined()
    XCTAssertEqual(link.id, expected)
    XCTAssertEqual(link.role, "AXSearchResult")
    XCTAssertEqual(link.label, "www.example.org · A guide")
    XCTAssertEqual(identity(page: "https://example.org/index")?.role, "AXLink")
    for changed in [
      identity(root: 45), identity(element: 79), identity(labels: ["Another guide"]),
      identity(rect: bounds.offsetBy(dx: 1, dy: 0)), identity(rect: bounds.insetBy(dx: 2, dy: 1)),
      identity(page: search + "&page=2"), identity(destination: result + "/other"),
    ] {
      XCTAssertNotEqual(try XCTUnwrap(changed), link)
    }
    let another = Surface(app: Chrome.bundle, pid: 13, id: 31, bounds: surface.bounds)
    XCTAssertFalse(link.accepts(["op": "press", "id": link.id], point: center, on: another))
  }

  func testNoSensitiveOrUnidentifiedLinkCanObtainAHitBinding() {
    for bad in [
      "http://www.example.org/guide", "https://example.org/file.pkg",
      "https://example.org/?action=%64elete", "https://example.org/password",
      "https://account@example.org/path", "https://127.0.0.1/", "file:///tmp/guide",
    ] {
      XCTAssertNil(identity(destination: bad))
      XCTAssertNil(identity(page: bad))
    }
    for labels in [[], [""], ["A guide", "Send"], ["删除"], ["Install now"]] {
      XCTAssertNil(identity(labels: labels))
    }
    XCTAssertNil(identity(rect: .zero))
    XCTAssertNil(identity(rect: bounds.offsetBy(dx: 1200, dy: 0)))
    XCTAssertFalse(BrowserLink.isLink("AXButton"))
    XCTAssertTrue(BrowserLink.isLink("AXSearchResult"))
    XCTAssertTrue(BrowserLink.isLink("AXLink"))
  }

  func testModelPointIsNeverAdjustedAndModifiersCannotBeSmuggled() throws {
    let link = try XCTUnwrap(identity())
    let click: Message = ["op": "click", "button": "left", "x": 0.25, "y": 0.3]
    let point = try XCTUnwrap(surface.point(click))
    XCTAssertTrue(link.accepts(click, point: point, on: surface))
    XCTAssertFalse(link.accepts(click, point: CGPoint(x: 212, y: 134), on: surface))
    let invalid: [Message] = [
      ["op": "press", "id": link.id, "modifiers": ["cmd"]],
      ["op": "press", "id": "0000000000000000"],
      ["op": "click", "button": "option", "x": 0.25, "y": 0.3],
      ["op": "click", "button": "double", "x": 0.25, "y": 0.3],
      ["op": "click", "button": "left", "x": 0.25, "y": 0.3, "modifiers": ["shift"]],
      ["op": "drag", "button": "left", "x": 0.25, "y": 0.3],
    ]
    for action in invalid { XCTAssertFalse(link.accepts(action, point: point, on: surface)) }
    XCTAssertFalse(link.accepts(["op": "press", "id": link.id], point: .zero, on: surface))
  }
}
