import AppKit
import XCTest

@testable import Doppio

final class FieldContinuationTests: XCTestCase {
  private let target = Surface(
    app: "editor", pid: 42, id: 1, bounds: CGRect(x: 0, y: 0, width: 480, height: 300))
  private let type: Message = ["op": "type", "text": "a🙂"]
  private let tab: Message = ["op": "key", "key": "tab", "modifiers": [String]()]

  func testProofBindsOnlyOneTurnWindowAndRoutineEffect() {
    let binding = FieldContinuation.Binding(
      receipt: "r", turn: 2, target: target, expires: 10, next: .type)
    let msg: Message = [
      "id": "s", "turn": 2, "routine": true, "continue_from": "r", "action": type,
    ]
    XCTAssertTrue(binding.accepts(msg, on: target, now: 9))
    XCTAssertFalse(binding.accepts(msg, on: target, now: 10))
    let other = Surface(app: target.app, pid: target.pid, id: 2, bounds: target.bounds)
    XCTAssertFalse(binding.accepts(msg, on: other, now: 9))
    let bad: [Message] = [
      ["routine": false], ["id": "r"], ["turn": 3], ["continue_from": "s"],
      ["action": tab], ["document_focus": "abc"], ["approval": "admin"],
    ]
    for change in bad {
      XCTAssertFalse(binding.accepts(msg.merging(change) { _, n in n }, on: target, now: 9))
    }
  }

  func testTabRequiresPlainKeyAndDifferentEmptyControlInSameDocument() {
    let page = AXUIElementCreateApplication(71)
    let first = AXUIElementCreateApplication(72)
    let second = AXUIElementCreateApplication(73)
    let origin = FieldContinuation.Field(element: first, document: page, caret: 3, length: 3)
    let after = FieldContinuation.Field(element: second, document: page, caret: 0, length: 0)
    XCTAssertEqual(origin.following(tab, after: after), .type)
    XCTAssertNil(origin.following(tab, after: origin))
    XCTAssertNil(
      origin.following(tab, after: .init(element: second, document: page, caret: 0, length: 1)))
    XCTAssertNil(
      origin.following(tab, after: .init(element: second, document: first, caret: 0, length: 0)))
    XCTAssertNil(
      origin.following(["op": "key", "key": "tab", "modifiers": ["shift"]], after: after))
    XCTAssertNil(
      origin.following(["op": "key", "key": "enter", "modifiers": [String]()], after: after))
  }

  func testOnlySameFieldWithExactUTF16DeltaCanNavigate() {
    let node = AXUIElementCreateApplication(91)
    let page = AXUIElementCreateApplication(92)
    let origin = FieldContinuation.Field(element: node, document: page, caret: 0, length: 0)
    let after = FieldContinuation.Field(element: node, document: page, caret: 3, length: 3)
    XCTAssertEqual(origin.following(type, after: after), .tab)
    XCTAssertFalse(origin.same(as: after))
    XCTAssertNil(
      origin.following(type, after: .init(element: node, document: page, caret: 2, length: 3)))
    XCTAssertNil(
      origin.following(type, after: .init(element: node, document: page, caret: 3, length: 4)))
    XCTAssertNil(
      origin.following(type, after: .init(element: page, document: page, caret: 3, length: 3)))
  }
}
