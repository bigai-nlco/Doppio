import XCTest

@testable import Doppio

final class ControlScanTests: XCTestCase {
  private func frame(
    _ seq: Int, _ second: Double, _ image: UInt8, window: UInt32 = 7,
    app: String = Chrome.bundle, foreground: Bool = true
  ) -> Snapshot {
    Snapshot(
      surface: Surface(app: app, pid: 10, id: window, bounds: .zero),
      digest: Data([image]), time: second, seq: seq, foreground: foreground)
  }

  private func sample(_ path: String = "https://example.org/guide") -> ControlScan {
    let roles = ["AXButton", "AXSearchResult", "AXInsertField", "AXLink", "AXFocusedField"]
    return ControlScan(items: roles.map { ["role": $0] }, page: URL(string: path))
  }

  func testIncompleteScanRetiresOnlyCurrentBindingsWithoutRouteOrShortcut() throws {
    let start = frame(3, 10, 1)
    let scan = ControlScan(items: [], page: nil, incomplete: true)
    let msg = try XCTUnwrap(scan.message(epoch: 1, from: start, through: frame(4, 10.1, 1)))
    XCTAssertEqual(msg["seq"] as? Int, 4)
    XCTAssertEqual(msg["incomplete"] as? Bool, true)
    XCTAssertEqual((msg["items"] as? [Message])?.count, 0)
    XCTAssertNil(msg["shortcut_scope"])
    XCTAssertNil(msg["service"])
    XCTAssertNil(scan.message(epoch: 1, from: start, through: frame(4, 10.1, 2)))
    XCTAssertNil(scan.message(epoch: 1, from: start, through: frame(4, 10.1, 1, window: 8)))
    XCTAssertNil(scan.message(epoch: 1, from: start, through: frame(4, 10.1, 1, foreground: false)))
  }

  @MainActor func testInvalidationRetiresLocalTimelineOnUnchangedPixels() {
    let snap = frame(1, 10, 1, app: "com.adobe.PremierePro.27")
    let gate = Gate(IsolatedCapture())
    let workspace = PremiereWorkspace(
      surface: snap.surface, project: URL(fileURLWithPath: "/tmp/test.prproj"),
      linkedSelection: true)
    gate.recordTimeline(workspace, frame: snap)
    XCTAssertEqual(gate.timeline(for: snap), workspace)
    let partial = ControlScan(items: [], page: nil, incomplete: true)
    gate.recordTimeline(partial.timeline, frame: snap)
    XCTAssertNil(gate.timeline(for: snap))
  }

  func testAnimatedPageOnlyExposesNavigationIdsFromSameDocument() throws {
    let start = frame(3, 10, 1)
    let scan = sample()
    let stable = try XCTUnwrap(scan.message(epoch: 1, from: start, through: frame(5, 10.1, 1)))
    XCTAssertEqual(stable["service"] as? String, "other")
    XCTAssertEqual((stable["items"] as? [Message])?.count, 5)
    let next = try XCTUnwrap(scan.message(epoch: 1, from: start, through: frame(7, 10.2, 2)))
    XCTAssertEqual(next["seq"] as? Int, 7)
    XCTAssertNil(next["service"])
    XCTAssertNil(next["editor"])
    let items = try XCTUnwrap(next["items"] as? [Message])
    XCTAssertEqual(items.compactMap { $0["role"] as? String }, ["AXButton", "AXSearchResult"])
  }

  func testNoReuseAcrossWindowsBackgroundSensitiveServicesOrTimeout() {
    let start = frame(3, 10, 1)
    for other in [
      frame(6, 10.2, 2, window: 8), frame(4, 10.3, 2, foreground: false),
      frame(2, 10.1, 1), frame(6, 10.6, 2), frame(6, 10.1, 1, app: "unrelated"),
    ] {
      XCTAssertNil(sample().message(epoch: 1, from: start, through: other))
    }
    for page in [
      "https://mail.google.com/mail/", "https://example.org/checkout",
      "https://excalidraw.com/", "http://example.org", "chrome://settings",
    ] {
      XCTAssertNil(sample(page).message(epoch: 1, from: start, through: frame(4, 10.2, 2)))
    }
    let empty = ControlScan(items: [], page: URL(string: "https://example.org"))
    XCTAssertNil(empty.message(epoch: 1, from: start, through: frame(5, 10.1, 2)))
  }

  func testDialogAndEditorHintsExpireOnRepaint() throws {
    let start = frame(1, 1, 1)
    let end = frame(2, 1.1, 2)
    let dialog = ControlScan(
      items: [["role": "AXButton", "modal": true]], page: URL(string: "https://example.org"))
    XCTAssertNil(dialog.message(epoch: 1, from: start, through: end))
    let drawing = ControlScan(items: [], page: nil, drawing: true)
    XCTAssertEqual(
      drawing.message(epoch: 1, from: start, through: start)?["shortcut_scope"] as? String,
      "drawing")
    XCTAssertNil(drawing.message(epoch: 1, from: start, through: end))
    let covered = frame(4, 1.2, 1, foreground: false)
    XCTAssertNil(drawing.message(epoch: 1, from: covered, through: covered)?["shortcut_scope"])
  }

  func testButtonCanContainInertDecorationButNoNestedInteraction() throws {
    XCTAssertTrue(Accessibility.passiveChild("AXStaticText", labels: ["Start"]))
    XCTAssertTrue(Accessibility.passiveChild("AXImage", labels: []))
    for role in ["AXLink", "AXButton", "AXTextField", "AXRadioButton", "AXWebArea", "unknown"] {
      XCTAssertFalse(Accessibility.passiveChild(role, labels: []))
    }
    XCTAssertFalse(Accessibility.passiveChild("AXGroup", labels: ["Send now"]))
    let page = try XCTUnwrap(URL(string: "https://puzzle.example/"))
    for label in ["N or R New Game", "Start New Game"] {
      XCTAssertTrue(BrowserChoice.navigation(role: "AXButton", labels: [label], page: page))
      XCTAssertFalse(
        BrowserChoice.navigation(
          role: "AXButton", labels: [label, "Delete saved data"], page: page))
    }
  }

  func testRepaintingInboxRequiresAnIndependentlyVerifiedNavigationButton() throws {
    let items: [Message] = [
      ["role": "AXButton", "label": "New message", "id": "form"],
      ["role": "AXButton", "label": "Search", "id": "unknown"],
      ["role": "AXButton", "label": "Send", "id": "send"],
      ["role": "AXEmptyField", "label": "To", "id": "field"],
    ]
    let inbox = try XCTUnwrap(URL(string: "https://mail.google.com/mail/u/0/#inbox"))
    let start = frame(2, 1, 1)
    func resample(_ scan: ControlScan, _ end: Snapshot? = nil) -> Message? {
      scan.message(epoch: 4, from: start, through: end ?? frame(3, 1.2, 2))
    }
    let verified: Set<String> = ["form", "send", "field"]
    let scan = ControlScan(items: items, page: inbox, inboxNavigation: verified)
    let message = try XCTUnwrap(resample(scan))
    XCTAssertEqual(message["service"] as? String, "gmail")
    XCTAssertEqual(message["editor"] as? Bool, false)
    XCTAssertEqual((message["items"] as? [Message])?.compactMap { $0["id"] as? String }, ["form"])
    XCTAssertNil(resample(ControlScan(items: items, page: inbox)))
    XCTAssertNil(resample(scan, frame(3, 1.7, 2)))
    XCTAssertNil(resample(scan, frame(3, 1.2, 2, window: 8)))
    let editor = try XCTUnwrap(URL(string: "https://mail.google.com/mail/u/0/#inbox?compose=new"))
    XCTAssertNil(resample(ControlScan(items: items, page: editor, inboxNavigation: verified)))
    let changed = ControlScan(items: items, page: editor)
    let observation = try XCTUnwrap(resample(changed))
    XCTAssertEqual(observation["editor"] as? Bool, true)
    XCTAssertEqual(observation["service"] as? String, "gmail")
    XCTAssertEqual((observation["items"] as? [Message])?.count, 0)
    XCTAssertNil(resample(changed, frame(4, 1.6, 2)))
    XCTAssertNil(resample(changed, frame(4, 1.2, 2, window: 8)))
    XCTAssertNil(resample(changed, frame(4, 1.2, 2, foreground: false)))
  }
}
