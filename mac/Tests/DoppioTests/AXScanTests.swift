import AppKit
import XCTest

@testable import Doppio

final class AXScanTests: XCTestCase {
  // Local opaque handles only. The fixture never sends a request to a process.
  private let root = AXUIElementCreateApplication(90001)
  private let target = Surface(
    app: "example.editor", pid: 42, id: 2,
    bounds: CGRect(x: 0, y: 0, width: 700, height: 480))
  private var attributes = [CFHashCode: [String: AnyObject]]()
  private var tree = [CFHashCode: [AXUIElement]]()
  private var requests = [(CFHashCode, [String])]()
  private var childReads = 0
  private var childRequest = 33
  private var now = 0.0
  private var interrupt: (() -> Void)?
  private var failed: AXUIElement?

  override func setUp() {
    attributes[CFHash(root)] = [kAXRoleAttribute: "AXWindow" as NSString]
  }

  @discardableResult private func add(
    _ role: String = "AXButton", title: String = "Next",
    to parent: AXUIElement? = nil
  ) -> AXUIElement {
    let node = AXUIElementCreateApplication(pid_t(90001 + attributes.count))
    var position = CGPoint(x: 10, y: 20)
    var size = CGSize(width: 80, height: 30)
    attributes[CFHash(node)] = [
      kAXRoleAttribute: role as NSString, kAXTitleAttribute: title as NSString,
      kAXPositionAttribute: AXValueCreate(.cgPoint, &position)!,
      kAXSizeAttribute: AXValueCreate(.cgSize, &size)!,
      kAXEnabledAttribute: true as NSNumber,
    ]
    tree[CFHash(parent ?? root), default: []].append(node)
    return node
  }

  private var reader: AXReader {
    AXReader(
      deadline: 1, now: { self.now },
      attributes: { node, keys in
        let id = CFHash(node)
        self.requests.append((id, keys))
        let values = try XCTUnwrap(self.attributes[id])
        self.interrupt?()
        return values.filter { keys.contains($0.key) }
      },
      children: { node, count in
        self.childReads += 1
        XCTAssertEqual(count, self.childRequest)
        if let failed = self.failed, CFEqual(failed, node) { throw AXScanFailure.readFailed }
        return Array(self.tree[CFHash(node), default: []].prefix(count))
      })
  }

  private func scan() -> AXScan {
    Accessibility.scanTree(target, root: root, reader: reader)
  }

  func testOnlyNativeWindowButtonSubrolesNominateWindowOperations() throws {
    let button = add(title: "Close")
    let original = try XCTUnwrap(scan().controls.first)
    XCTAssertNil(original.json["window_action"])
    for (role, name) in [
      (kAXCloseButtonSubrole, "close"), (kAXZoomButtonSubrole, "zoom"),
      (kAXMinimizeButtonSubrole, "minimize"),
    ] {
      attributes[CFHash(button)]?[kAXSubroleAttribute] = role as NSString
      let control = try XCTUnwrap(scan().controls.first)
      XCTAssertEqual(control.json["window_action"] as? String, name)
      XCTAssertNotEqual(control.id, original.id)
    }
    attributes[CFHash(button)]?[kAXRoleAttribute] = "AXCheckBox" as NSString
    XCTAssertNil(try XCTUnwrap(scan().controls.first).json["window_action"])
  }

  func testWindowPressRequiresExactEnabledOSControlAndNoDialog() throws {
    let node = add(title: "")
    attributes[CFHash(node)]?[kAXSubroleAttribute] = kAXCloseButtonSubrole as NSString
    let control = try XCTUnwrap(scan().controls.first)
    let action: Message = ["op": "press", "id": control.id]
    func accepts(_ candidate: Control, _ key: String = kAXCloseButtonAttribute) -> Bool {
      RoutineInput.allowsWindowButton(action, control: candidate, on: target) { $0 == key }
    }
    XCTAssertTrue(accepts(control))
    XCTAssertFalse(accepts(control, kAXZoomButtonAttribute))
    XCTAssertFalse(
      RoutineInput.allowsWindowButton(["op": "press", "id": "other"], control: control, on: target)
      { _ in true })
    var copy = control
    copy.windowAction = nil
    XCTAssertFalse(accepts(copy))
    copy = control
    copy.dialog = 1
    XCTAssertFalse(accepts(copy))
    copy = control
    copy.enabled = false
    XCTAssertFalse(accepts(copy))
  }

  func testExactSiblingLimitBatchesMetadataWithoutReadingValues() {
    for n in 0..<32 { add(title: "Button \(n)") }
    let result = scan()
    XCTAssertNil(result.failure)
    XCTAssertEqual(result.controls.count, 32)
    XCTAssertEqual(requests.count, 65)
    XCTAssertEqual(childReads, 1)
    XCTAssertTrue(
      requests.allSatisfy { !$0.1.contains(kAXValueAttribute) && !$0.1.contains(kAXURLAttribute) })
    XCTAssertEqual(
      requests.filter { $0.1.contains(kAXTitleAttribute) && $0.1.contains(kAXPositionAttribute) }
        .count, 32)
    XCTAssertEqual(result.controls.first?.point, CGPoint(x: 50, y: 35))
    XCTAssertEqual(scan().controls.map(\.id), result.controls.map(\.id))
  }

  func testDuplicateOrSheetBeyondSiblingLimitCannotLeaveAUniqueButton() {
    add()
    for _ in 1..<32 { add("AXStaticText") }
    let last = add()
    XCTAssertEqual(scan().failure, .childLimit)
    XCTAssertTrue(scan().controls.isEmpty)
    attributes[CFHash(last)]?[kAXRoleAttribute] = "AXSheet" as NSString
    XCTAssertEqual(scan().failure, .childLimit)
    XCTAssertTrue(scan().controls.isEmpty)
  }

  func testOutOfRangeChildReadRequiresAnIndependentZeroCount() {
    XCTAssertTrue(AXReader.confirmedLeaf(.success, count: 0))
    for n in [-1, 1, 32, 33] {
      XCTAssertFalse(AXReader.confirmedLeaf(.success, count: n))
    }
    for status in [
      AXError.failure, .illegalArgument, .cannotComplete, .invalidUIElement, .attributeUnsupported,
      .noValue,
    ] {
      XCTAssertFalse(AXReader.confirmedLeaf(status, count: 0))
    }
  }

  func testWebScanCompletesPastNativeLimitsAndRejectsOverflows() throws {
    let web = Surface(app: Chrome.bundle, pid: target.pid, id: target.id, bounds: target.bounds)
    func page() -> AXScan { Accessibility.scanTree(web, root: root, reader: reader) }
    childRequest = 129
    for i in 0..<60 {
      let group = add("AXGroup")
      for _ in 0..<6 { add("AXStaticText", to: group) }
      add(title: "Button \(i)", to: group)
    }
    XCTAssertEqual(page().controls.count, 60)
    XCTAssertNil(ControlScan.webItems(page().controls))
    for _ in 60..<128 { add() }
    XCTAssertEqual(page().controls.count, 128)
    add()
    XCTAssertEqual(page().failure, .childLimit)
    XCTAssertTrue(page().controls.isEmpty)
  }

  func testUntitledNativeDocumentOnlyAdvertisesFocus() throws {
    let doc = add("AXTextArea", title: "")
    attributes[CFHash(doc)]?[kAXNumberOfCharactersAttribute] = 500 as NSNumber
    XCTAssertTrue(scan().controls.isEmpty)
    attributes[CFHash(doc)]?[kAXFocusedAttribute] = true as NSNumber
    var size = CGSize(width: 400, height: 2000)
    attributes[CFHash(doc)]?[kAXSizeAttribute] = AXValueCreate(.cgSize, &size)!
    let control = try XCTUnwrap(scan().controls.first)
    XCTAssertEqual(control.role, "AXFocusedField")
    XCTAssertTrue(target.bounds.contains(control.point))
    attributes[CFHash(doc)]?[kAXNumberOfCharactersAttribute] = 0 as NSNumber
    XCTAssertTrue(scan().controls.isEmpty)
    XCTAssertFalse(requests.contains { $0.1.contains(kAXValueAttribute) })
  }

  func testLargeListingKeepsEveryNamePeerOrNone() throws {
    func link(_ id: Int, _ name: String, _ related: Bool = false) -> Control {
      Control(
        id: String(id), role: "AXLink", title: name, point: .zero, element: root,
        sameListing: related)
    }
    let footer = (0..<53).map { link($0, "Reference \($0)") }
    let peers = [link(60, "Next", true), link(61, " NEXT "), link(62, "3", true)]
    let items = try XCTUnwrap(ControlScan.webItems(footer + peers))
    XCTAssertEqual(items.map(\.id), ["60", "61", "62"])
    let extra = (70..<120).map { link($0, "next") }
    XCTAssertNil(ControlScan.webItems(footer + peers + extra))
    XCTAssertEqual(items.map { $0.json["listing_peer"] as? Bool }, [true, nil, true])
  }

  func testWebProjectionNeverDropsOneDuplicateOrAdvertisesPartialFields() throws {
    let web = Surface(app: Chrome.bundle, pid: target.pid, id: target.id, bounds: target.bounds)
    childRequest = 129
    for _ in 0..<49 { add("AXLink") }
    for _ in 0..<2 { add(title: "New") }
    let field = add("AXTextField", title: "Title")
    attributes[CFHash(field)]?[kAXNumberOfCharactersAttribute] = 0 as NSNumber
    let scan = Accessibility.scanTree(
      web, root: root, reader: reader, pageURL: URL(string: "https://example.org/"))
    XCTAssertNil(scan.failure)
    let items = try XCTUnwrap(ControlScan.webItems(scan.controls))
    XCTAssertEqual(items.map(\.title), ["Title", "New", "New"])
    XCTAssertEqual(Set(items.map(\.id)).count, 3)
    var modal = scan.controls
    modal[0].dialog = 1
    XCTAssertNil(ControlScan.webItems(modal))
    let tooMany = Array(repeating: try XCTUnwrap(items.first), count: 51)
    XCTAssertNil(ControlScan.webItems(tooMany))
    // The fixture injects a failure only on a descendant read. Trigger
    // one after every eligible control has already been visited.
    failed = add("AXGroup")
    let incomplete = Accessibility.scanTree(web, root: root, reader: reader)
    XCTAssertEqual(incomplete.failure, .readFailed)
    XCTAssertTrue(incomplete.controls.isEmpty)
  }

  func testExactNodeLimitAndUnvisitedDescendant() {
    var last = root
    for _ in 1..<360 { last = add("AXGroup", to: last) }
    XCTAssertNil(scan().failure)
    add(to: last)
    XCTAssertEqual(scan().failure, .nodeLimit)
  }

  func testExactControlLimitAndPendingWork() {
    for _ in 0..<2 {
      let group = add("AXGroup")
      for index in 0..<24 { add(title: "Item \(index)", to: group) }
    }
    XCTAssertEqual(scan().controls.count, 48)
    add()
    XCTAssertEqual(scan().failure, .controlLimit)
    XCTAssertTrue(scan().controls.isEmpty)
  }

  func testCoveredBudgetCannotAdvertiseUniqueIDsFromTheFirst24Buttons() {
    func covered() -> AXScan {
      reader.walk([root], in: target, limit: 24) { node, role, _, _ in
        guard role == "AXButton" else { return .descend }
        return .control(
          Control(
            id: String(CFHash(node)), role: role, title: "Next",
            point: .zero, element: node))
      }
    }
    for _ in 0..<24 { add() }
    XCTAssertEqual(covered().controls.count, 24)
    add()
    XCTAssertEqual(covered().failure, .controlLimit)
    XCTAssertTrue(covered().controls.isEmpty)
  }

  func testOnlyACompleteFocusedTextSheetCanReportAReadOnlyResult() {
    let sheet = add("AXSheet")
    let surface = Surface(
      app: target.app, pid: target.pid, id: target.id,
      bounds: CGRect(x: 10, y: 20, width: 80, height: 30))
    func read() -> AXScan { Accessibility.scanTree(surface, root: sheet, reader: reader) }
    XCTAssertEqual(read().failure, .ambiguousDialog)
    add("AXStaticText", to: sheet)
    guard case .staticSheet = read() else { return XCTFail("Expected a read-only sheet") }
    XCTAssertEqual(scan().failure, .ambiguousDialog)
    XCTAssertEqual(
      Accessibility.scanTree(target, root: sheet, reader: reader).failure, .ambiguousDialog)
    failed = sheet
    XCTAssertEqual(read().failure, .readFailed)
    failed = nil
    let field = add("AXSecureTextField", to: sheet)
    XCTAssertEqual(read().failure, .ambiguousDialog)
    attributes[CFHash(field)]?[kAXRoleAttribute] = "AXButton" as NSString
    attributes[CFHash(field)]?[kAXEnabledAttribute] = false as NSNumber
    XCTAssertEqual(read().failure, .ambiguousDialog)
  }

  func testNoControlsIsCompleteUnlessAnUnrepresentedDialogIsPresent() {
    XCTAssertNil(scan().failure)
    add()
    add("AXSheet")
    XCTAssertEqual(scan().failure, .ambiguousDialog)
    XCTAssertTrue(scan().controls.isEmpty)
  }

  func testMetadataCannotChangeOpaqueIdentityOrLeakFieldValues() {
    let button = add()
    let link = add("AXLink")
    attributes[CFHash(link)]?[kAXURLAttribute] = NSURL(string: "https://example.org")
    let blocked = add("AXTextField", title: "Notes")
    attributes[CFHash(blocked)]?[kAXHelpAttribute] = "Password" as NSString
    attributes[CFHash(blocked)]?[kAXFocusedAttribute] = true as NSNumber
    let result = scan()
    XCTAssertEqual(result.controls.map(\.role), ["AXButton", "AXLink"])
    XCTAssertEqual(requests.filter { $0.1.contains(kAXURLAttribute) }.map { $0.0 }, [CFHash(link)])
    XCTAssertFalse(
      requests.contains { $0.0 == CFHash(blocked) && $0.1.contains(kAXNumberOfCharactersAttribute) }
    )
    let expected = Accessibility.controlID(
      target, role: "AXButton", title: "Next",
      center: CGPoint(x: 50, y: 35), url: nil, pageURL: nil, root: CFHash(root),
      element: CFHash(button))
    XCTAssertEqual(result.controls.first?.id, expected)
    attributes[CFHash(link)]?[kAXURLAttribute] = NSURL(string: "https://example.org/other")
    XCTAssertNotEqual(scan().controls.last?.id, result.controls.last?.id)
  }

  func testReadFailureAfterMatchAndMissingRequiredMetadata() {
    let button = add()
    failed = add("AXGroup")
    XCTAssertEqual(scan().failure, .readFailed)
    XCTAssertTrue(scan().controls.isEmpty)
    failed = nil
    attributes[CFHash(button)]?[kAXSizeAttribute] = nil
    XCTAssertEqual(scan().failure, .readFailed)
    attributes[CFHash(button)]?[kAXRoleAttribute] = nil
    XCTAssertEqual(scan().failure, .readFailed)
  }

  func testSecureAndHiddenNodesNeverRequestLabelsOrFieldMetadata() {
    let secret = add("AXTextField")
    attributes[CFHash(secret)]?[kAXSubroleAttribute] = "AXSecureTextField" as NSString
    let hidden = add("AXGroup")
    attributes[CFHash(hidden)]?[kAXHiddenAttribute] = true as NSNumber
    add(to: hidden)
    let disabled = add()
    attributes[CFHash(disabled)]?[kAXEnabledAttribute] = false as NSNumber
    let field = add("AXTextField", title: "")
    attributes[CFHash(field)]?[kAXPlaceholderValueAttribute] = "主题" as NSString
    attributes[CFHash(field)]?[kAXNumberOfCharactersAttribute] = 0 as NSNumber
    let result = scan()
    XCTAssertNil(result.failure)
    XCTAssertEqual(result.controls.map(\.title), ["主题"])
    XCTAssertEqual(result.controls.map(\.role), ["AXEmptyField"])
    XCTAssertEqual(requests.filter { $0.0 == CFHash(secret) }.count, 1)
    XCTAssertEqual(childReads, 1)
    XCTAssertTrue(
      requests.allSatisfy {
        !$0.1.contains(kAXValueAttribute) && !$0.1.contains(kAXSelectedTextAttribute)
      })
    XCTAssertFalse(requests.first { $0.0 == CFHash(secret) }!.1.contains(kAXTitleAttribute))
  }

  func testDialogOwnsItsNestedButtonAndSuppressesParent() {
    add()
    let sheet = add("AXSheet")
    add(title: "确定", to: add("AXGroup", to: sheet))
    let result = scan()
    XCTAssertEqual(result.controls.map(\.title), ["确定"])
    XCTAssertEqual(result.controls.first?.dialog, CFHash(sheet))
    add("AXDialog")
    XCTAssertTrue(scan().controls.isEmpty)
  }

  func testWebAlertDialogScopesButtonsEvenWithoutModalAttribute() throws {
    let web = Surface(app: Chrome.bundle, pid: target.pid, id: target.id, bounds: target.bounds)
    childRequest = 129
    add("AXButton", title: "Behind")
    let alert = add("AXGroup")
    attributes[CFHash(alert)]?[kAXSubroleAttribute] = "AXApplicationAlertDialog" as NSString
    add("AXButton", title: "Cancel", to: add("AXGroup", to: alert))
    let page = Accessibility.scanTree(
      web, root: root, reader: reader, pageURL: URL(string: "https://example.org/"))
    XCTAssertNil(page.failure)
    XCTAssertEqual(page.controls.map(\.title), ["Cancel"])
    let button = try XCTUnwrap(page.controls.first)
    XCTAssertEqual(button.dialog, CFHash(alert))
    XCTAssertEqual(button.json["modal"] as? Bool, true)
    XCTAssertFalse(AXReader.isPanel("AXGroup", "AXApplicationAlertDialog", modal: false))
  }

  func testModelessWebPanelRetainsScopedNamesAndNoActions() throws {
    let web = Surface(app: Chrome.bundle, pid: target.pid, id: target.id, bounds: target.bounds)
    let url = URL(string: "https://example.org/notes")!
    childRequest = 129
    add("AXButton", title: "Behind")
    let panel = add("AXGroup")
    attributes[CFHash(panel)]?[kAXSubroleAttribute] = "AXApplicationDialog" as NSString
    attributes[CFHash(panel)]?[kAXParentAttribute] = root
    add("AXButton", title: "Share", to: panel)
    let title = add("AXTextField", title: "Title", to: panel)
    let body = add("AXTextArea", title: "Contents", to: panel)
    attributes[CFHash(title)]?[kAXNumberOfCharactersAttribute] = 0 as NSNumber
    for field in [title, body] { attributes[CFHash(field)]?[kAXParentAttribute] = panel }
    func page() -> AXScan {
      Accessibility.scanTree(web, root: root, reader: reader, seeds: [title, body], pageURL: url)
    }
    func probe() -> AXScan {
      Accessibility.scanTree(
        web, root: root, reader: reader, seeds: [title], discovery: .nearbyFields, pageURL: url)
    }
    let items = try XCTUnwrap(ControlScan.webItems(page().controls))
    XCTAssertEqual(items.map(\.role), ["AXEmptyField", "AXInsertField"])
    XCTAssertTrue(
      items.allSatisfy { $0.panelField && $0.dialog == CFHash(panel) && $0.json["modal"] == nil })
    let named = try XCTUnwrap(items.first)
    XCTAssertEqual(probe().controls.first?.id, named.id)
    XCTAssertTrue(requests.allSatisfy { !$0.1.contains(kAXValueAttribute) })
    attributes[CFHash(title)]?[kAXParentAttribute] = root
    XCTAssertNotEqual(probe().controls.first?.id, named.id)
    attributes[CFHash(title)]?[kAXParentAttribute] = panel
    attributes[CFHash(panel)]?[kAXModalAttribute] = true as NSNumber
    XCTAssertEqual(probe().failure, .ambiguousDialog)
    XCTAssertTrue(page().controls.allSatisfy { $0.json["modal"] as? Bool == true })
    attributes[CFHash(panel)]?[kAXModalAttribute] = false as NSNumber
    attributes[CFHash(panel)]?[kAXSubroleAttribute] = "AXAlertDialog" as NSString
    XCTAssertEqual(probe().failure, .ambiguousDialog)
    XCTAssertTrue(page().controls.allSatisfy { !$0.panelField })
    attributes[CFHash(panel)]?[kAXSubroleAttribute] = "AXDialog" as NSString
    add("AXSheet")
    XCTAssertEqual(page().failure, .ambiguousDialog)
    XCTAssertFalse(AXReader.isPanel("AXSheet", "AXDialog", modal: false))
    XCTAssertFalse(AXReader.isPanel("AXGroup", "AXSystemDialog", modal: false))
  }

  func testScopedFieldLookupIgnoresUnrelatedOverflow() {
    for _ in 0..<33 { add() }
    let field = add("AXTextArea", title: "Body")
    attributes[CFHash(field)]?[kAXFocusedAttribute] = true as NSNumber
    XCTAssertEqual(scan().failure, .childLimit)
    let scoped = Accessibility.scanTree(
      target, root: root, reader: reader, seeds: [field], discovery: .focusedField)
    XCTAssertNil(scoped.failure)
    XCTAssertEqual(scoped.controls.map(\.role), ["AXFocusedField"])
    XCTAssertEqual(childReads, 1)
  }

  func testDeadlineDuringFinalBatchCannotPublishLateSuccess() {
    add()
    interrupt = { [weak self] in
      if self?.requests.count == 3 { self?.now = 1 }
    }
    XCTAssertEqual(scan().failure, .deadline)
    XCTAssertTrue(scan().controls.isEmpty)
    XCTAssertEqual(requests.count, 3)
  }

  func testCancellationStopsBeforeMoreIPC() async {
    add()
    let result = await Task {
      interrupt = { withUnsafeCurrentTask { $0?.cancel() } }
      return scan()
    }.value
    XCTAssertEqual(result.failure, .cancelled)
    XCTAssertEqual(childReads, 0)
  }

  func testBatchErrorsArePositionalAndOnlyOptionalAbsenceIsTolerated() throws {
    func slot(_ error: AXError) -> AXValue {
      var value = error
      return AXValueCreate(.axError, &value)!
    }
    let keys = [kAXTitleAttribute, kAXDescriptionAttribute, kAXHelpAttribute]
    let attrs = try AXReader.decode(
      keys, [slot(.attributeUnsupported), "Next" as NSString, slot(.noValue)])
    XCTAssertNil(attrs[kAXTitleAttribute])
    XCTAssertNil(attrs[kAXHelpAttribute])
    XCTAssertEqual(attrs[kAXDescriptionAttribute] as? String, "Next")
    XCTAssertThrowsError(try AXReader.decode(keys, []))
    XCTAssertThrowsError(try AXReader.decode([kAXSubroleAttribute], [true as NSNumber]))
    XCTAssertThrowsError(try AXReader.decode([kAXEnabledAttribute], ["yes" as NSString]))
    XCTAssertThrowsError(try AXReader.decode([kAXNumberOfCharactersAttribute], [false as NSNumber]))
    for error: AXError in [.cannotComplete, .invalidUIElement, .apiDisabled, .failure] {
      XCTAssertThrowsError(try AXReader.decode(keys, [NSNull(), slot(error), NSNull()]))
    }
  }

  func testWrongProcessRejectedBeforeReading() throws {
    let native = AXReader.native(pid: getpid(), deadline: ProcessInfo.processInfo.systemUptime + 1)
    XCTAssertThrowsError(try native.attributes(root, [kAXRoleAttribute])) {
      XCTAssertEqual($0 as? AXScanFailure, .wrongOwner)
    }
  }
}
