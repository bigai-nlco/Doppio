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

  func testActiveFieldRepaintCanStartAScanImmediatelyAfterHeartbeat() {
    var schedule = ControlScan.Schedule()
    let initial = frame(1, 1, 1)
    XCTAssertTrue(schedule.start(initial, changed: true))
    schedule.editor = initial.surface
    XCTAssertTrue(schedule.start(frame(2, 1.4, 1), changed: false))
    XCTAssertFalse(schedule.start(frame(3, 1.43, 2, window: 8), changed: true))
    XCTAssertFalse(schedule.start(frame(4, 1.45, 2, foreground: false), changed: true))
    XCTAssertFalse(schedule.start(frame(5, 1.47, 1), changed: false))
    XCTAssertTrue(schedule.start(frame(6, 1.5, 2), changed: true))
    XCTAssertFalse(schedule.start(frame(7, 1.55, 3), changed: true))
    XCTAssertTrue(schedule.start(frame(8, 1.9, 4), changed: true))
  }

  func testHeartbeatInterruptedByEditorPaintCanScanOnlyTheNewForegroundView() {
    let start = frame(3, 1.4, 1)
    let end = frame(4, 1.44, 2)
    var observation = sample()
    XCTAssertFalse(observation.interruptedEditor(from: start, through: end))
    observation.tabOrigin = "0123456789abcdef"
    XCTAssertTrue(observation.interruptedEditor(from: start, through: end))
    for other in [
      frame(5, 1.5, 1), frame(5, 1.5, 2, window: 9), frame(3, 1.5, 2),
      frame(5, 1.5, 2, foreground: false), frame(5, 2.1, 2),
    ] {
      XCTAssertFalse(observation.interruptedEditor(from: start, through: other))
    }
    observation.incomplete = true
    XCTAssertFalse(observation.interruptedEditor(from: start, through: end))
  }

  func testNavigationRequiresStableForegroundScanAndOneBoundGesture() throws {
    let id = "0123456789abcdef"
    let item: Message = ["id": id, "label": "City", "role": "AXEmptyField"]
    var scan = ControlScan(items: [item], page: nil, tabOrigin: id)
    func origin(_ foreground: Bool, _ digest: UInt8) -> Bool? {
      let start = frame(1, 1, 1, app: "test", foreground: foreground)
      let end = frame(2, 1.1, digest, app: "test", foreground: foreground)
      let msg = scan.message(epoch: 1, from: start, through: end)
      return (msg?["items"] as? [Message])?.first?["tab_origin"] as? Bool
    }
    XCTAssertEqual(origin(true, 1), true)
    XCTAssertNil(origin(true, 2))
    XCTAssertNil(origin(false, 1))
    scan.drawing = true
    XCTAssertNil(origin(true, 1))
    scan.drawing = false
    scan.incomplete = true
    XCTAssertNil(origin(true, 1))
    var key: Message = ["key": "tab", "modifiers": ["shift"], "origin": id]
    XCTAssertEqual(try FieldWriter.navigationOrigin(key), id)
    key["modifiers"] = ["cmd"]
    XCTAssertThrowsError(try FieldWriter.navigationOrigin(key))
    key["modifiers"] = [String]()
    key["key"] = "enter"
    XCTAssertThrowsError(try FieldWriter.navigationOrigin(key))
    key["key"] = "tab"
    key["origin"] = "short"
    XCTAssertThrowsError(try FieldWriter.navigationOrigin(key))
    key.removeValue(forKey: "origin")
    XCTAssertNil(try FieldWriter.navigationOrigin(key))
  }

  func testTextAreaNavigationRequiresAnOccupiedOrdinaryWebLeaf() {
    let plain: [String: AnyObject] = [
      kAXFocusedAttribute: true as NSNumber, kAXRoleAttribute: "AXTextArea" as NSString,
      kAXNumberOfCharactersAttribute: 5 as NSNumber,
    ]
    func accepts(
      _ changes: [String: AnyObject] = [:], browser: Bool = true, leaf: Bool = true,
      role: String = "AXInsertField"
    ) -> Bool {
      FieldWriter.navigationField(
        role: role, attributes: plain.merging(changes) { _, new in new },
        browser: browser, leaf: { leaf })
    }
    XCTAssertTrue(accepts())
    let closed: [String: AnyObject] = [
      kAXExpandedAttribute: false as NSNumber, "AXHasPopup": false as NSNumber,
      "AXPopupValue": "false" as NSString, "AXSelectedChildren": [] as NSArray,
    ]
    XCTAssertTrue(accepts(closed))
    XCTAssertTrue(
      accepts(
        closed.merging([kAXRoleAttribute: "AXTextField" as NSString]) { _, new in new },
        role: "AXFocusedField"))
    for value in [
      "listbox" as NSString, "menu" as NSString, "true" as NSString, "" as NSString, 0 as NSNumber,
    ] as [AnyObject] {
      XCTAssertFalse(accepts(["AXPopupValue": value]))
    }
    XCTAssertFalse(accepts(["AXSelectedChildren": [NSNull()] as NSArray]))
    XCTAssertFalse(accepts(["AXSelectedChildren": "" as NSString]))
    XCTAssertFalse(accepts(browser: false))
    XCTAssertFalse(accepts(leaf: false))
    XCTAssertFalse(accepts(role: "AXFocusedField"))
    XCTAssertFalse(accepts([kAXNumberOfCharactersAttribute: 0 as NSNumber]))
    XCTAssertFalse(accepts([kAXFocusedAttribute: false as NSNumber]))
    XCTAssertFalse(accepts([kAXSubroleAttribute: "AXSecureTextField" as NSString]))
    XCTAssertFalse(accepts([kAXRoleAttribute: "AXComboBox" as NSString]))
    XCTAssertFalse(accepts([kAXRoleAttribute: "AXTextField" as NSString]))
    XCTAssertTrue(
      accepts(
        [kAXRoleAttribute: "AXTextField" as NSString], browser: false, leaf: false,
        role: "AXFocusedField"))
    for key in [
      kAXExpandedAttribute, "AXHasPopup", "AXPopupValue", "AXAutocomplete",
      "AXMarkedTextRange", "AXSelectedChildren",
    ] {
      XCTAssertFalse(accepts([key: true as NSNumber]))
    }
  }

  func testIncompleteScanRetiresOnlyCurrentBindingsWithoutRouteOrShortcut() throws {
    let start = frame(3, 10, 1)
    let scan = ControlScan(items: [], page: nil, incomplete: true)
    let msg = try XCTUnwrap(scan.message(epoch: 1, from: start, through: frame(4, 10.1, 1)))
    XCTAssertEqual(msg["seq"] as? Int, 4)
    XCTAssertEqual(msg["incomplete"] as? Bool, true)
    XCTAssertNil(msg["partial"])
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

  func testNativeNamesAcrossRepaintArePartialInForegroundAndBackground() throws {
    let scan = ControlScan(
      items: [["role": "AXButton", "label": "Next", "id": "0123456789abcdef"]], page: nil)
    for front in [true, false] {
      let start = frame(1, 1, 1, app: "test", foreground: front)
      let end = frame(2, 1.1, 2, app: "test", foreground: front)
      let message = try XCTUnwrap(scan.message(epoch: 1, from: start, through: end))
      XCTAssertEqual(message["partial"] as? Bool, true)
      XCTAssertNil(message["incomplete"])
      XCTAssertNil(message["shortcut_scope"])
      XCTAssertEqual((message["items"] as? [Message])?.count, 1)
    }
  }

  func testAnimatedPageOnlyExposesNavigationIdsFromSameDocument() throws {
    let start = frame(3, 10, 1)
    let scan = sample()
    let stable = try XCTUnwrap(scan.message(epoch: 1, from: start, through: frame(5, 10.1, 1)))
    XCTAssertNil(stable["partial"])
    XCTAssertEqual(stable["service"] as? String, "other")
    XCTAssertEqual((stable["items"] as? [Message])?.count, 5)
    let next = try XCTUnwrap(scan.message(epoch: 1, from: start, through: frame(7, 10.2, 2)))
    XCTAssertEqual(next["partial"] as? Bool, true)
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
    XCTAssertEqual(message["partial"] as? Bool, true)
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
    XCTAssertEqual(observation["partial"] as? Bool, true)
    XCTAssertEqual(observation["editor"] as? Bool, true)
    XCTAssertEqual(observation["service"] as? String, "gmail")
    XCTAssertEqual((observation["items"] as? [Message])?.count, 0)
    XCTAssertNil(resample(changed, frame(4, 1.6, 2)))
    XCTAssertNil(resample(changed, frame(4, 1.2, 2, window: 8)))
    XCTAssertNil(resample(changed, frame(4, 1.2, 2, foreground: false)))
  }
}
