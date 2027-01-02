import AppKit
import XCTest

@testable import Doppio

final class WindowSearchTests: XCTestCase {
  private let target = Surface(app: Chrome.bundle, pid: 777, id: 7, bounds: .zero)
  private let action: Message = ["op": "search_window", "query": "Science + 地图 & 42"]

  @MainActor func testOnlyHostBuildsTheQueryAndChecksTheExactResult() throws {
    let page = try WindowSearch.destination(action, on: target)
    XCTAssertEqual(page.host, "www.google.com")
    XCTAssertEqual(page.path, "/search")
    XCTAssertTrue(Chrome.matches(page, actual: page))
    XCTAssertFalse(
      Chrome.matches(page, actual: try Chrome.search(["op": "search", "query": "Science"])))
    XCTAssertThrowsError(try Chrome.search(action))
    XCTAssertFalse(Adapters.allowsDesktopLaunch(action))
  }

  @MainActor func testScopeCannotBeDroppedOrReplacedByModelData() {
    for replacement in [
      ["op": "search"], ["query": " "], ["url": "https://example.org"],
      ["target": "other"], ["query": "first\nsecond"],
    ] {
      let altered = action.merging(replacement) { _, new in new }
      XCTAssertThrowsError(try WindowSearch.destination(altered, on: target))
    }
    let other = Surface(app: "example.other", pid: 777, id: 7, bounds: .zero)
    XCTAssertThrowsError(try WindowSearch.destination(action, on: other))
  }

  @MainActor func testWebDocumentsCannotImpersonateTheNewTab() throws {
    XCTAssertTrue(WindowSearch.newTab(try XCTUnwrap(URL(string: "chrome://newtab/"))))
    for text in [
      "https://example.org/chrome://newtab/", "chrome://settings/", "chrome://newtab/?x",
      "chrome-extension://anything/newtab.html",
    ] {
      XCTAssertFalse(WindowSearch.newTab(try XCTUnwrap(URL(string: text))))
    }
  }

  @MainActor func testRevokedBeforeFirstEvent() async {
    do {
      _ = try await WindowSearch.run(action, on: target, valid: { false }) { _ in XCTFail() }
      XCTFail("Revoked search accepted")
    } catch let failure as Failure {
      XCTAssertEqual(failure.message, "Review authority changed")
    } catch { XCTFail("Unexpected error") }
  }
}
