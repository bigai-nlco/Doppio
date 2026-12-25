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
        XCTAssertEqual(count, 33)
        if let failed = self.failed, CFEqual(failed, node) { throw AXScanFailure.readFailed }
        return Array(self.tree[CFHash(node), default: []].prefix(count))
      })
  }

  private func scan() -> AXScan {
    Accessibility.scanTree(target, root: root, reader: reader)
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
      reader.walk([root], in: target, limit: 24) { node, role, _ in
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
