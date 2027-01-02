import AppKit
import XCTest

@testable import Doppio

final class NativeScopeTests: XCTestCase {
  func testWindowRemovalNeedsCompleteEvidenceIncludingInvisibleWindows() {
    let target = Surface(app: "example", pid: 3, id: 15, bounds: .zero)
    let hidden: Message = [
      kCGWindowNumber as String: CGWindowID(15), kCGWindowIsOnscreen as String: false,
    ]
    let other: Message = [kCGWindowNumber as String: CGWindowID(14)]
    for rows: [Message]? in [nil, [], [[:]], [other, hidden]] {
      XCTAssertFalse(WindowClose.absent(target, rows: rows))
    }
    XCTAssertTrue(WindowClose.absent(target, rows: [other]))
  }

  func testCatalogMatchesLiteralNamesAndOmitsPaths() {
    let item = InstalledApplication(
      name: "Design Plus", bundle: "org.example.design", url: URL(fileURLWithPath: "/example"),
      key: "app_1234567812345678")
    XCTAssertTrue(item.matches("打开Design Plus。"))
    XCTAssertTrue(item.matches("Launch DESIGN PLUS"))
    XCTAssertFalse(item.matches("Redesign Plus"))
    XCTAssertFalse(item.matches("Design PlusTwo"))
    XCTAssertEqual(Set(item.descriptor.keys), ["key", "bundle", "name"])
  }

  func testNativeLinkRefusalDoesNotExposeLabels() {
    for category: LinkRefusal in [.document, .identity, .hit, .unavailable] {
      let r = InputReceipt.refused("test", .target, link: category).message(epoch: 1)
      XCTAssertEqual(r["delivery"] as? String, "none")
      XCTAssertEqual(r["info"] as? String, category.rawValue)
    }
  }

  @MainActor func testOptionalInstalledTargetDiscoveryWithoutLaunching() throws {
    guard let id = ProcessInfo.processInfo.environment["DOPPIO_CHECK_INSTALLED_BUNDLE"] else {
      throw XCTSkip("Optional installed application inventory")
    }
    let entry = try XCTUnwrap(
      Adapters.refreshApplications().first { $0["bundle"] as? String == id })
    let url = try XCTUnwrap(NSWorkspace.shared.urlForApplication(withBundleIdentifier: id))
    let key = try XCTUnwrap(InstalledApplication.read(url)?.key)
    XCTAssertEqual(entry["key"] as? String, key)
    XCTAssertEqual(Adapters.standaloneLaunch(["op": "open", "target": key]), key)
  }
}
