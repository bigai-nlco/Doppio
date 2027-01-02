import AppKit
import Carbon
import CryptoKit

struct InputReceipt {
  let id: String
  let result: String
  let info: String
  let postedAtNS: UInt64?
  var focusVerified = false
  var nextInput: FieldContinuation.Next?
  var browserEffect: ChromeBridge.Effect?
  var refusal: (reason: InputReason, delivery: InputDelivery)?
  var completedFields = 0
  var foregroundCause: ForegroundCause?

  static func refused(
    _ id: String, _ reason: InputReason, _ delivery: InputDelivery = .none,
    completedFields: Int = 0,
    cause: ForegroundCause? = nil, link: LinkRefusal? = nil
  )
    -> Self
  {
    Self(
      id: id, result: "Input refused", info: link?.rawValue ?? "", postedAtNS: nil,
      refusal: (reason, delivery),
      completedFields: completedFields, foregroundCause: reason == .foreground ? cause : nil)
  }

  func message(epoch: Int) -> Message {
    var value: Message = [
      "event": "receipt", "epoch": epoch, "id": id, "result": result, "info": info,
    ]
    if let refusal {
      value["reason"] = refusal.reason.rawValue
      value["delivery"] = refusal.delivery.rawValue
      if let foregroundCause { value["foreground_cause"] = foregroundCause.rawValue }
      if completedFields > 0 { value["completed_fields"] = completedFields }
    } else if result == "ok", let postedAtNS {
      value["posted_at_ns"] = postedAtNS
      if focusVerified { value["focus_verified"] = true }
      if let nextInput { value["next_input"] = nextInput.rawValue }
      if let browserEffect { value["browser_effect"] = browserEffect.rawValue }
    }
    return value
  }
}

struct Review: Identifiable {
  let id: String
  // Local identity is never accepted from the bridge, even if a wire id is reused.
  let token = UUID()
  let action: Message
  let frame: Snapshot
  let expires: TimeInterval
  let preview: String
  let binding: String
  var approval: ActionApproval? = nil
  var movie: MovieBinding? = nil
  var timeline: PremiereWorkspace? = nil
  enum Validation { case pending, scoped, bound }
  var validation: Validation = .pending
  var resolvedTarget = false
  var revision: FieldRevision.Proof? = nil
  var exact: ExactText? = nil
  var documentFocus: String? = nil
  var documentTurn: Int? = nil
  var link: BrowserLink? = nil
  var canvas: BrowserCanvas? = nil
  var choice: BrowserChoice? = nil
  var doubleClick: DoubleClick? = nil
  var itemOpen: ItemOpen? = nil
  var textGesture: BrowserText? = nil
  var webPressPoint: CGPoint? = nil
  var typingEditor: FocusedEditor? = nil
  var fieldTurn: Int?
  var continuation: FieldContinuation?
  var op: String { action["op"] as? String ?? "" }

  var sceneSensitive: Bool {
    !["video", "scan", "round", "clock", "open", "search", "track", "play", "send", "compose"]
      .contains(op)
  }

  /// Only the pixels may settle. Losing authority, the window or the foreground
  /// at any poll invalidates this answer immediately, even if focus returns.
  @MainActor func revalidate(
    current: () -> Snapshot?, now: () -> TimeInterval, check: () throws -> Void,
    timeout: Duration = .milliseconds(750)
  ) async throws {
    try await ReviewedScene.wait(
      for: frame, compareImage: sceneSensitive, current: current,
      timeout: timeout
    ) {
      guard now() < expires else { throw Failure("Review expired") }
      try check()
    }
  }
}

enum ReviewedScene {
  @MainActor static func wait(
    for frame: Snapshot, compareImage: Bool, current: () -> Snapshot?, timeout: Duration,
    check: () throws -> Void
  ) async throws {
    let deadline = ContinuousClock.now.advanced(by: timeout)
    while true {
      try Task.checkCancellation()
      try check()
      guard let actual = current(), actual.surface == frame.surface, actual.seq >= frame.seq
      else { throw Failure("Review window changed") }
      guard frame.foreground, actual.foreground else { throw Failure("Review foreground changed") }
      if !compareImage || actual.digest == frame.digest { return }
      guard ContinuousClock.now < deadline else { throw Failure("Review image changed") }
      try await Task.sleep(for: .milliseconds(16))
    }
  }
}

struct Lease {
  let kind: String
  let window: Surface
  let until: TimeInterval
  var shutter: CGPoint? = nil
  var winner: String? = nil
  var remaining: Int = 512
  var movie: MovieBinding? = nil
  var interval: ClosedRange<Double>? = nil
  var page: String? = nil
  func permitsSample(_ data: Message, frame: Snapshot, at now: TimeInterval) -> Bool {
    guard allows("sample", frame, at: now), movie != nil,
      data.count == 2, data["op"] as? String == "sample",
      let at = data["seconds"] as? Double, at.isFinite, interval?.contains(at) == true
    else { return false }
    return true
  }
  func allows(_ op: String, _ frame: Snapshot, at now: TimeInterval) -> Bool {
    guard frame.surface == window, until > now, remaining > 0 else { return false }
    if kind == "round" { return op == "photo" && now - frame.time < 1.5 }
    if kind == "scan" { return op == "sample" && now - frame.time < 1.5 }
    guard now - frame.time < 0.65 else { return false }
    return (kind == "play" && op == "move") || (kind == "track" && op == "hit")
  }
}

/// Local writer. All state transitions and CGEvent dispatch happen on the main thread.
@MainActor final class Gate {
  let capture: Capture
  let pointer = AgentPointer()
  var createdFolder: FolderIdentity?
  private let files = FileWorkspace()
  func forgetFiles() { files.reset() }
  private var pending: Review?
  private var lease: Lease?
  private var executing: Task<Void, Never>?
  private var proposal: String?
  private var delivery = InputDelivery.none
  private var completedFields = 0
  private var retired: (window: String, seq: Int)?
  var uncover: ([CGPoint]) -> Void = { _ in }
  var canRebind: Bool {
    pending == nil && lease == nil && timer == nil && (executing == nil || proposal != nil)
  }

  func rebind(from frame: Snapshot) {
    let pendingID = proposal
    let state = delivery
    let count = completedFields
    revoke()
    retired = (frame.surface.identity, frame.seq)
    if let pendingID {
      onReceipt(.refused(pendingID, .foreground, state, completedFields: count, cause: .retired))
    }
  }

  private func refuse(_ id: String, _ error: Error, on frame: Snapshot) {
    let message = (error as? Failure)?.message ?? "Couldn’t verify the action."
    if delivery == .none {
      do { try checkAuthority(frame.surface) } catch let failure as Failure {
        onReceipt(
          .refused(id, InputReason(failure.message) ?? .permission, cause: failure.foregroundCause))
        return
      } catch {
        onReceipt(.refused(id, .permission))
        return
      }
      if now - frame.time >= 12 {
        onReceipt(.refused(id, .expired))
        return
      }
    }
    if completedFields > 0 {
      onReceipt(.refused(id, .interrupted, .started, completedFields: completedFields))
    } else if let link = error as? LinkRefusal {
      onReceipt(
        .refused(
          id, link == .hit || link == .unavailable ? .obscured : .target, delivery, link: link))
    } else if message == "Desktop move unconfirmed" {
      onReceipt(.refused(id, .interrupted, .started))
    } else if let reason = InputReason(message) {
      onReceipt(.refused(id, reason, delivery, cause: (error as? Failure)?.foregroundCause))
    } else {
      receipt(id, message, "")
    }
  }
  private var timer: Timer?
  private var generation = 0
  private var clockBusy = false
  private var submittedViews = Set<Data>()
  private var selectionProof: ExactText?
  private var fieldContinuation: FieldContinuation?
  private var followUp: ExactText.FollowUp?
  private var observedTimeline: (workspace: PremiereWorkspace, frame: Snapshot)?

  func recordTimeline(_ workspace: PremiereWorkspace?, frame: Snapshot) {
    // A later empty or incomplete scan supersedes a workspace even if
    // the pixels have not changed since the previous observation.
    observedTimeline = nil
    guard let workspace, frame.foreground, frame.surface == workspace.surface else { return }
    observedTimeline = (workspace, frame)
  }

  func timeline(for frame: Snapshot) -> PremiereWorkspace? {
    guard let observedTimeline, frame.foreground,
      observedTimeline.frame.surface == frame.surface, observedTimeline.frame.digest == frame.digest
    else { return nil }
    return observedTimeline.workspace
  }
  var readback: ExactText.Readback?
  var committedRequest: () -> String = { "" }
  private var insertionOwnership = FieldRevision.Ownership()
  private let adapters = Adapters()
  var onReview: (Review?) -> Void = { _ in }
  var onReceipt: (InputReceipt) -> Void = { _ in }
  private var pendingLink: (target: BrowserLink.Identity, digest: Data, time: TimeInterval)?

  /// Observe a real document transition on the normal scan path. Never wait
  /// for an extra frame, poll the browser, or authorize input with this result.
  func linkArrivalStart(at page: URL?, frame: Snapshot) -> TimeInterval? {
    guard let expected = pendingLink else { return nil }
    if now - expected.time > 8 {
      pendingLink = nil
      return nil
    }
    guard frame.time > expected.time, frame.digest != expected.digest,
      frame.foreground, expected.target.arrived(at: page, on: frame.surface)
    else { return nil }
    pendingLink = nil
    return expected.time
  }
  var fail: (String) -> Void = { _ in }
  var permitted: () -> Bool = { false }
  var assisted: () -> Bool = { false }
  var automaticScroll: () -> Bool = { false }
  var takeover: Bool { lease != nil || executing != nil || timer != nil }
  private var now: TimeInterval { ProcessInfo.processInfo.systemUptime }
  init(_ capture: Capture) { self.capture = capture }

  private func receipt(_ id: String, _ result: String, _ info: String, _ postedAtNS: UInt64? = nil)
  {
    onReceipt(InputReceipt(id: id, result: result, info: info, postedAtNS: postedAtNS))
  }

  func revoke(keepLease: Bool = false) {
    pointer.reset()
    fieldContinuation = nil
    pendingLink = nil
    selectionProof = nil
    if !keepLease {
      observedTimeline = nil
      readback = nil
    }
    generation += 1
    executing?.cancel()
    executing = nil
    proposal = nil
    retired = nil
    completedFields = 0
    delivery = .none
    pending = nil
    onReview(nil)
    timer?.invalidate()
    timer = nil
    if !keepLease || lease?.kind != "play" { lease = nil }
    if !keepLease { forgetInsertion() }
  }

  func forgetInsertion() {
    followUp = nil
    insertionOwnership.remember(nil)
  }

  /// Idle keyboard or pointer changes can invalidate the last edit without
  /// interrupting a running task. Never regain ownership after a focus loss.
  func observeFocus(_ frame: Snapshot) {
    pointer.observe(frame.foreground ? frame.surface : nil)
    if let proof = fieldContinuation,
      !frame.foreground || frame.surface != proof.binding.target || now >= proof.binding.expires
        || !FieldWriter.ownsFocus(proof.field.element, target: frame.surface)
        || RoutineInput.insertionPoint(proof.field.element) != proof.field.caret
    {
      fieldContinuation = nil
    }
    if let proof = followUp?.selection,
      !frame.foreground || frame.surface != proof.editor.surface || now >= proof.expires
        || proof.editor.selection != proof.span.range || !proof.editor.focused
    {
      followUp = nil
    }
    if let proof = selectionProof,
      !frame.foreground || frame.surface != proof.editor.surface || now >= proof.expires
        || proof.editor.selection != proof.span.range || !proof.editor.focused
    {
      selectionProof = nil
    }
    insertionOwnership.observe(frame, now: now) { prior in
      !IsSecureEventInputEnabled()
        && FieldWriter.ownsFocus(prior.field.element, target: prior.surface)
        && RoutineInput.insertionPoint(prior.field.element) == NSMaxRange(prior.span.range)
    }
  }

  private func checkSession(_ s: Surface) throws {
    guard permitted() else { throw Failure("Review authority changed") }
    guard !IsSecureEventInputEnabled() else { throw Failure("Review protected input") }
    guard s.isDesktop ? AXIsProcessTrusted() : DesktopAccess.canControl(s.app),
      CGPreflightScreenCaptureAccess()
    else { throw Failure("Review permission changed") }
    guard capture.current?.surface == s else { throw Failure("Review window changed") }
    guard capture.current?.foreground == true else {
      throw Failure("Review foreground changed", foregroundCause: .background)
    }
  }

  private func checkAuthority(_ s: Surface) throws {
    try checkSession(s)
    guard Surface.front(allowDesktop: s.isDesktop) == s else {
      throw Failure("Review foreground changed", foregroundCause: .owner)
    }
    if let front = capture.current?.windows.first(where: { $0.front }), front.focused == false {
      let cause = front.focusEvidence.flatMap { ForegroundCause(rawValue: $0.rawValue) }
      throw Failure("Review foreground changed", foregroundCause: cause ?? .conflict)
    }
  }

  /// A registered app launch sends no events to the old window. Retain the
  /// source session and active owner checks, without requiring an AX editor.
  private func launch(_ key: String, id: String, frame: Snapshot, message: Message) {
    let ticket = generation
    lease = nil
    do {
      guard frame.foreground,
        try ActionApproval.resolve(
          message, op: "open", labels: [], requested: !committedRequest().isEmpty) == nil
      else { throw Failure("Review authority changed") }
      let request = committedRequest()
      try adapters.open(key, capture: capture, request: request) {
        guard request == self.committedRequest() else { throw Failure("Review authority changed") }
        let source = frame.surface
        try self.checkSession(source)
        guard self.generation == ticket, !self.committedRequest().isEmpty, !Task.isCancelled
        else { throw Failure("Review authority changed") }
        guard self.now - frame.time < 12 else { throw Failure("Review expired") }
        let owner = NSWorkspace.shared.frontmostApplication
        let sources =
          source.isDesktop ? (self.capture.canSubmit() ? [source] : []) : WindowDirectory.list()
        guard
          WindowDirectory.ownsLaunchSource(
            source, pid: owner?.processIdentifier, app: owner?.bundleIdentifier, windows: sources)
        else { throw Failure("Review foreground changed", foregroundCause: .owner) }
      }
      // Launch Services has accepted a request. Only a new target frame can
      // establish that the application actually reached the foreground.
      receipt(id, "ok", "Application launch requested.", HostClock.nowNS)
    } catch let error as Failure {
      if let reason = InputReason(error.message) {
        onReceipt(.refused(id, reason, cause: error.foregroundCause))
      } else {
        receipt(id, error.message, "")
      }
    } catch {
      onReceipt(.refused(id, .permission))
    }
  }

  private func eligible(_ s: Surface) -> Bool {
    (try? checkAuthority(s)) != nil
  }

  // All entry points must validate the same typed operation against the current
  // utterance. This is only a shape check. Dispatch still revalidates ownership.
  private func isFolderRequest(_ action: Message) -> Bool {
    let request = committedRequest()
    return DesktopFolder(action, request: request) != nil
      || FolderNavigation(action, request: request) != nil
      || FolderTransfer(action, request: request) != nil
  }

  private func allowsDesktopRequest(_ action: Message) -> Bool {
    Adapters.allowsDesktopLaunch(action) || isFolderRequest(action)
      || (try? files.command(action, request: committedRequest())) != nil
  }

  func propose(_ msg: Message) {
    let previousField = fieldContinuation
    fieldContinuation = nil
    guard let id = msg["id"] as? String else { return }
    let continuation: FieldContinuation?
    if msg["continue_from"] != nil {
      guard let previousField, let seq = msg["seq"] as? Int,
        let frame = capture.snapshots[seq], frame.foreground, !frame.surface.isDesktop,
        previousField.binding.accepts(msg, on: frame.surface, now: now)
      else {
        onReceipt(.refused(id, .target))
        return
      }
      continuation = previousField
    } else {
      continuation = nil
    }
    let remembered = followUp
    followUp = nil
    if let retired, let seq = msg["seq"] as? Int, seq <= retired.seq,
      msg["window"] as? String == retired.window
    {
      onReceipt(.refused(id, .foreground, cause: .retired))
      return
    }
    let selected = selectionProof
    selectionProof = nil
    let prior = insertionOwnership.consume()
    if let seq = msg["seq"] as? Int, let snap = capture.snapshots[seq] {
      if snap.surface.isDesktop {
        guard snap.foreground, let action = msg["action"] as? Message,
          allowsDesktopRequest(action)
        else {
          receipt(id, "Open an application first", "")
          return
        }
      } else if !snap.foreground {
        backgroundPress(msg, id: id, frame: snap)
        return
      }
    }
    guard pending == nil, executing == nil, let data = msg["action"] as? Message,
      let op = data["op"] as? String, let seq = msg["seq"] as? Int,
      let frame = capture.snapshots[seq], msg["window"] as? String == frame.surface.identity
    else {
      receipt(id, "Stale target or permission lost", "")
      return
    }
    delivery = .none
    completedFields = 0
    if let key = Adapters.standaloneLaunch(data) {
      launch(key, id: id, frame: frame, message: msg)
      return
    }
    guard eligible(frame.surface), now - frame.time <= 12 else {
      refuse(id, Failure("Window changed"), on: frame)
      return
    }
    if ["hover", "click", "scroll", "drag"].contains(op), let point = frame.surface.point(data) {
      let end = (data["end"] as? Message).flatMap(frame.surface.point)
      uncover([point, end ?? point])
    }
    let documentFocus = msg["document_focus"] as? String
    if op == "scroll", documentFocus == nil, !InputEvidence.held,
      capture.current?.digest == frame.digest,
      let count = data["lines"] as? Int, (-12...12).contains(count), count != 0,
      automaticScroll()
        || (msg["routine"] as? Bool == true
          && BrowserChoice.viewport(data, on: frame.surface))
    {
      if frame.surface.app == Chrome.bundle, ChromeBridge.available,
        BrowserChoice.viewport(data, on: frame.surface)
      {
        let ticket = generation
        proposal = id
        executing = Task {
          defer {
            if generation == ticket {
              executing = nil
              proposal = nil
            }
          }
          let review = Review(
            id: id, action: data, frame: frame, expires: frame.time + 12,
            preview: "", binding: "", validation: .scoped)
          do { try await performBrowser(review, ticket) } catch {
            if generation == ticket { refuse(id, error, on: frame) }
          }
        }
        return
      }
      do {
        let posted = try pointer.perform(data, on: frame.surface) { self.eligible(frame.surface) }
        receipt(id, "ok", "scroll dispatched", posted)
      } catch { receipt(id, "Cannot scroll here", "") }
      return
    }
    if op == "photo" {
      defer { lease = nil }
      guard let consent = lease, consent.allows(op, frame, at: now),
        frame.surface.app == "com.apple.PhotoBooth",
        let point = frame.surface.point(data), point == consent.shutter,
        let winner = data["winner"] as? String, winner == consent.winner
      else {
        receipt(id, "Photo rule expired or changed", "")
        return
      }
      do {
        let posted = try pointer.perform(data, on: frame.surface) { self.eligible(frame.surface) }
        receipt(id, "ok", "Option-click dispatched; verify the new thumbnail", posted)
      } catch { receipt(id, "Shutter unavailable", "") }
      return
    }
    if op == "sample" {
      guard assisted(), let grant = lease, grant.permitsSample(data, frame: frame, at: now) else {
        receipt(id, "Seek permission expired", "")
        return
      }
      lease?.remaining -= 1
      let ticket = generation
      executing = Task {
        defer { if generation == ticket { executing = nil } }
        guard ticket == generation, eligible(frame.surface) else { return }
        do {
          let r = Review(
            id: id, action: data, frame: frame, expires: min(now + 1, grant.until),
            preview: "", binding: "", movie: grant.movie)
          let info = try await adapters.execute(r)
          if generation == ticket { receipt(id, "ok", info) }
        } catch {
          if generation == ticket {
            lease = nil
            receipt(id, (error as? Failure)?.message ?? "Seek failed", "")
          }
        }
      }
      return
    }
    if ["move", "hit"].contains(op) {
      guard lease?.allows(op, frame, at: now) == true, capture.current?.digest == frame.digest
      else {
        receipt(id, "Expired permission or changed board", "")
        return
      }
      if frame.surface.app == Chrome.bundle {
        guard let id = lease?.page, (try? Chrome.pageBinding(frame.surface)) == id,
          eligible(frame.surface), lease?.allows(op, frame, at: now) == true
        else {
          lease = nil
          receipt(id, "Chrome game changed or expired", "")
          return
        }
      }
      if op == "move", frame.surface.app == Chrome.bundle, ChromeBridge.available,
        let direction = data["direction"] as? String,
        ["up", "down", "left", "right"].contains(direction),
        let binding = lease?.page
      {
        let ticket = generation
        proposal = id
        executing = Task {
          defer {
            if generation == ticket {
              executing = nil
              proposal = nil
            }
          }
          let action: Message = ["op": "key", "key": direction, "modifiers": [String]()]
          let review = Review(
            id: id, action: action, frame: frame, expires: frame.time + 0.65, preview: "",
            binding: binding, validation: .scoped)
          do {
            try await performBrowser(review, ticket, move: true)
          } catch {
            if generation == ticket {
              lease = nil
              refuse(id, error, on: frame)
            }
          }
        }
        return
      }
      lease?.remaining -= 1
      do {
        let posted: UInt64
        if op == "move", let d = data["direction"] as? String,
          ["up", "down", "left", "right"].contains(d)
        {
          posted = try Input.key(d, [], frame.surface)
        } else if op == "hit" {
          guard let point = frame.surface.point(data),
            ActionApproval.protectedLabel(ActionApproval.labels(on: frame.surface, at: point))
              == nil
          else {
            lease = nil
            throw Failure("Unverified target")
          }
          posted = try pointer.perform(data, on: frame.surface) { self.eligible(frame.surface) }
        } else {
          throw Failure("Invalid control")
        }
        receipt(id, "ok", "input dispatched", posted)
      } catch { receipt(id, "Target unavailable", "") }
      return
    }
    lease = nil
    let ticket = generation
    proposal = id
    executing = Task {
      defer {
        if ticket == generation {
          executing = nil
          proposal = nil
        }
      }
      do {
        if let documentFocus, let turn = msg["turn"] as? Int {
          let request = try await documentReview(
            msg, id: id, frame: frame, action: data, op: op, focus: documentFocus,
            turn: turn, selected: selected, remembered: remembered)
          guard generation == ticket, eligible(frame.surface), now < request.expires
          else { throw Failure("Window changed") }
          try await performAndReport(request, ticket)
          return
        }
        let bound: String
        var resolvedTarget = continuation != nil
        var standardButton = false
        var movie: MovieBinding?
        var revision: FieldRevision.Proof?
        var exact: ExactText?
        var link: BrowserLink?
        var controlPoint: CGPoint?
        var webControl: Control?
        var labels: [String] = []
        var timeline: PremiereWorkspace?
        if EditorShortcut.supports(data, in: frame.surface.app) {
          timeline = self.timeline(for: frame)
        }
        if op == "file" || op == "save_image" || op == "browser_tab" || op == "keys" {
          let request = committedRequest()
          let target = frame.surface
          @MainActor func valid() -> Bool {
            !Task.isCancelled && self.generation == ticket && self.committedRequest() == request
              && self.now - frame.time < 12 && !InputEvidence.held && self.eligible(target)
          }
          guard frame.foreground, !request.isEmpty, msg["routine"] as? Bool == true,
            try ActionApproval.resolve(msg, op: op, labels: [], requested: true) == nil, valid()
          else { throw Failure("Review authority changed") }
          try checkAuthority(target)
          if op == "save_image" {
            try await ImageDownload.save(
              data, on: target, valid: { valid() && self.capture.current?.digest == frame.digest }
            ) { self.delivery = .started }
            if generation == ticket { receipt(id, "ok", "Verified image file.", nil) }
          } else if op == "file" {
            let command = try files.command(data, request: request)
            let current = target.app == "com.apple.finder" ? WorkspaceInput.location(target) : nil
            guard
              let desktop = FileManager.default.urls(for: .desktopDirectory, in: .userDomainMask)
                .first
            else { throw Failure("Desktop folder unavailable") }
            let result = try files.apply(
              command, desktop: desktop, current: current, trash: nil,
              started: { self.delivery = .started }
            ) {
              valid()
                && (command.onDesktop
                  || current != nil && WorkspaceInput.location(target) == current)
            }
            if command.verb == "open" {
              delivery = .unknown
              try await WorkspaceInput.show(result, folder: command.folder, valid: valid)
            }
            if generation == ticket {
              try files.remember(result, after: command)
              receipt(id, "ok", "Verified file operation.", nil)
            }
          } else {
            guard capture.current?.digest == frame.digest else { throw Failure("View changed") }
            let posted: UInt64
            if op == "browser_tab" {
              posted = try await WorkspaceInput.tab(data, on: target, valid: valid) {
                self.delivery = .started
              }
            } else {
              posted = try await WorkspaceInput.sequence(data, on: target, valid: valid) {
                self.delivery = .started
              }
            }
            if generation == ticket {
              receipt(
                id, "ok",
                op == "browser_tab" ? "Verified tab change." : "Input posted. Verify the result.",
                posted)
            }
          }
          return
        }
        if op == "search_window" || op == "search_current" {
          let request = committedRequest()
          guard frame.foreground,
            try ActionApproval.resolve(
              msg, op: op, labels: [], requested: !request.isEmpty) == nil
          else { throw Failure("Review authority changed") }
          var stage: WindowSearch.Stage?
          do {
            let posted = try await WindowSearch.run(data, on: frame.surface) {
              self.generation == ticket && self.now - frame.time < 12
                && self.committedRequest() == request && self.eligible(frame.surface)
            } started: {
              self.delivery = .started
              stage = $0
            }
            if self.generation == ticket {
              receipt(id, "ok", "Verified search page in the requested window.", posted)
            }
          } catch {
            guard let stage else { throw error }
            if self.generation == ticket {
              onReceipt(
                InputReceipt(
                  id: id, result: "Input refused", info: stage.rawValue,
                  postedAtNS: nil, refusal: (.interrupted, .started)))
            }
          }
          return
        } else if op == "place_window" {
          let request = committedRequest()
          let target = frame.surface
          guard frame.foreground, !request.isEmpty, msg["routine"] as? Bool == true,
            let side = WindowPlacement.side(data),
            try ActionApproval.resolve(msg, op: op, labels: [], requested: true) == nil,
            ticket == generation, eligible(target), now - frame.time < 12, !InputEvidence.held
          else { throw Failure("Review authority changed") }
          let hold = try capture.beginWindowReadback(target)
          defer { capture.finishReadback(hold) }
          try await WindowPlacement.run(
            side, on: target,
            valid: {
              self.generation == ticket && self.permitted() && !InputEvidence.held
                && self.committedRequest() == request && self.now - frame.time < 12
                && !Task.isCancelled
            }, started: { self.delivery = .unknown })
          receipt(id, "ok", "Verified window placement.", nil)
          return
        } else if op == "close_window" {
          let request = committedRequest()
          let target = frame.surface
          guard data.count == 1, frame.foreground, !target.isDesktop, !request.isEmpty,
            try ActionApproval.resolve(msg, op: op, labels: [], requested: true) == nil,
            msg["routine"] as? Bool == true,
            let button = WindowClose.button(target),
            ticket == generation, eligible(target), !InputEvidence.held, now - frame.time < 12,
            request == committedRequest(), !Task.isCancelled
          else { throw Failure("Review authority changed") }
          let hold = try capture.beginWindowReadback(target)
          defer { capture.finishReadback(hold) }
          delivery = .unknown
          guard AXUIElementPerformAction(button, kAXPressAction as CFString) == .success
          else { throw Failure("Control activation unconfirmed") }
          delivery = .started
          let deadline = ContinuousClock.now.advanced(by: .milliseconds(1350))
          while ContinuousClock.now < deadline {
            try Task.checkCancellation()
            guard ticket == generation, permitted() else {
              throw Failure("Review authority changed")
            }
            if WindowClose.removed(target) {
              receipt(id, "ok", "Verified window closed.", nil)
              return
            }
            try await Task.sleep(for: .milliseconds(50))
          }
          throw Failure("Control activation unconfirmed")
        } else if ["create_folder", "open_folder", "move_folder"].contains(op) {
          guard
            try ActionApproval.resolve(
              msg, op: op, labels: [], requested: !committedRequest().isEmpty) == nil,
            msg["routine"] as? Bool == true,
            isFolderRequest(data),
            ticket == generation, frame.foreground, eligible(frame.surface)
          else { throw Failure("Review authority changed") }
          let request = Review(
            id: id, action: data, frame: frame, expires: frame.time + 12,
            preview: "", binding: "", validation: .scoped)
          try await performAndReport(request, ticket)
          return
        } else if op == "canvas_text" {
          guard msg["routine"] as? Bool == true, !committedRequest().isEmpty, ticket == generation,
            eligible(frame.surface),
            frame.foreground, frame.surface.app == Chrome.bundle,
            capture.current?.digest == frame.digest
          else { throw Failure("Canvas text target unavailable") }
          let request = Review(
            id: id, action: data, frame: frame, expires: min(now + 4, frame.time + 12),
            preview: "", binding: "", validation: .scoped)
          try await performAndReport(request, ticket)
          return
        } else if op == "send_visible" {
          guard !self.assisted(), self.capture.current?.digest == frame.digest,
            !self.submittedViews.contains(frame.digest)
          else {
            throw Failure("Inspect Gmail before attempting to send")
          }
          bound = try Chrome.sendBinding(data, on: frame.surface)
        } else if ["play", "track"].contains(op), frame.surface.app == Chrome.bundle {
          bound = try Chrome.pageBinding(frame.surface)
        } else if op == "search" {
          _ = try Chrome.search(data)
          bound = "Google Search · Chrome"
        } else if ["video", "scan"].contains(op) {
          guard assisted() else { throw Failure("Assisted mode required") }
          movie = try await QuickTimeTransport.open(frame.surface).movie
          if op == "scan" { _ = try movie?.interval(data) }
          bound = ""
        } else if ["send", "compose"].contains(op) {
          guard assisted() else { throw Failure("Assisted mode required") }
          bound = try await adapters.preview(frame.surface)
        } else if op == "select_text" || op == "style_text" {
          try await awaitFieldReview(frame, ticket: ticket, expires: frame.time + 12)
          if op == "select_text" {
            exact = try await ExactText.bind(
              data, request: committedRequest(), on: frame.surface,
              image: capture.foregroundImage(frame.surface),
              readback: readback?.resolve(window: frame.surface.identity, now: now))
            try await awaitFieldReview(frame, ticket: ticket, expires: frame.time + 12)
            bound = data["text"] as? String ?? ""
          } else {
            guard let selected, now < selected.expires else {
              throw Failure("Exact text unavailable")
            }
            exact = try await selected.style(data, on: frame.surface)
            try await awaitFieldReview(frame, ticket: ticket, expires: frame.time + 12)
            bound = "Verified selection"
          }
        } else if op == "revise" {
          let request = try FieldRevision(data)
          let editor = try await request.resolve(prior, target: frame.surface)
          _ = try request.check(editor, span: editor.proof.span) {
            self.generation == ticket && self.eligible(frame.surface)
              && self.capture.current?.digest == frame.digest && self.now - frame.time <= 12
          }
          revision = editor.proof
          bound = editor.proof.field.title
        } else if op == "fill" || op == "insert" {
          let fields = try await FieldWriter.resolve(
            FieldWriter.parse(data), in: frame.surface, points: frame.fieldPoints, uncover: uncover)
          resolvedTarget =
            fields.count == 1
            && (fields[0].role == "AXEmptyField"
              || frame.caret != nil
                && FieldWriter.Caret.read(fields[0], on: frame.surface) == frame.caret)
          bound = fields.map(\.title).joined(separator: " · ")
        } else if op == "press", let key = data["id"] as? String {
          let control = try await Accessibility.resolve(key, on: frame.surface)
          uncover([control.point])
          resolvedTarget =
            frame.surface.app != Chrome.bundle && control.role == "AXButton"
            && control.dialog == nil && control.enabled != false
          if control.windowAction != nil {
            standardButton = RoutineInput.allowsWindowButton(
              data, control: control, on: frame.surface
            ) {
              Accessibility.ownsWindowButton(control, on: frame.surface, attribute: $0)
            }
            guard standardButton else { throw Failure("View changed before dispatch") }
          }
          bound = control.title
          labels = [bound] + Accessibility.labels(control.element)
          if frame.surface.app == Chrome.bundle, BrowserLink.isLink(control.role) {
            let anchor = try await BrowserLink.resolve(data, control: control, on: frame.surface)
            link = anchor
            uncover([anchor.point])
            controlPoint = anchor.point
          } else {
            controlPoint = control.point
            if frame.surface.app == Chrome.bundle { webControl = control }
          }
        } else if op == "click", frame.surface.app == Chrome.bundle,
          data["button"] as? String == "left", let point = frame.surface.point(data),
          RoutineInput.inspect(frame.surface, at: point)?.role == "AXLink"
        {
          let anchor = try await BrowserLink.resolve(data, on: frame.surface)
          link = anchor
          bound = anchor.identity.label
        } else {
          bound = ""
        }
        guard ticket == generation, eligible(frame.surface) else { throw Failure("Window changed") }
        // Bind text before deciding who can authorize it. A spoken answer cannot
        // supply a missing editor, range or glyph. Reviewed item opens stay distinct.
        if ["click", "drag"].contains(op), let point = frame.surface.point(data) {
          labels = ActionApproval.labels(on: frame.surface, at: point)
          if let end = data["end"] as? Message, let point = frame.surface.point(end) {
            labels += ActionApproval.labels(on: frame.surface, at: point)
          }
        } else if op == "key", ["enter", "space"].contains(data["key"] as? String ?? "") {
          labels = ActionApproval.labels(on: frame.surface, at: nil)
        }
        let approval = try ActionApproval.resolve(
          msg, op: op, labels: labels,
          requested: !committedRequest().isEmpty)
        let routine = approval == nil
        if continuation != nil && !routine { throw Failure("View changed") }
        var doubleClick: DoubleClick?
        var itemOpen: ItemOpen?
        if op == "click", data["button"] as? String == "double" {
          if let hit = try? DoubleClick.resolve(data, on: frame.surface),
            RoutineInput.allows(data, app: frame.surface.app, target: hit.target)
          {
            doubleClick = hit
          } else if let item = ItemOpen.resolve(data, on: frame.surface) {
            itemOpen = item
          } else {
            throw Failure("Text target unavailable before input")
          }
        }
        let textGesture = BrowserText.resolve(data, on: frame.surface)
        if op == "drag", frame.surface.app == Chrome.bundle, textGesture == nil,
          let point = frame.surface.point(data),
          RoutineInput.inspect(frame.surface, at: point)?.editable == true
            || Chrome.webTarget(point, on: frame.surface).map({ Chrome.isMailbox($0.page) }) == true
        {
          throw Failure("Text target unavailable before input")
        }
        if BrowserText.requiresSelection(data, on: frame.surface), textGesture == nil {
          throw Failure("Text target unavailable before input")
        }
        if op != "revise", routine, itemOpen == nil {
          var item: RoutineInput.Target?
          var typingEditor: FocusedEditor?
          var canvas: BrowserCanvas?
          var choice: BrowserChoice?
          if let control = webControl,
            control.role == "AXButton" || control.role == "AXRadioButton"
          {
            do { choice = try BrowserChoice.named(control, on: frame.surface) } catch let reason
              as BrowserChoice.ReviewReason
            {
              guard reason != .document else { throw Failure("View changed before dispatch") }
              // Continue through the stricter full-frame binding below.
            }
          } else if op == "press", let link, link.browserOwned {
            item = RoutineInput.Target(role: "AXLink", label: link.identity.label, webLink: true)
          } else if op == "press", !standardButton, let controlPoint {
            item = RoutineInput.inspect(frame.surface, at: controlPoint)
          } else if op == "type" || (op == "click" && doubleClick == nil) {
            item = RoutineInput.inspect(frame.surface, at: frame.surface.point(data))
            if op == "type", item == nil, frame.surface.app != Chrome.bundle,
              let editor = try? await FocusedEditor.bind(frame.surface), editor.acceptsInsertion
            {
              typingEditor = editor
              item = RoutineInput.Target(
                role: "AXTextArea", label: "", editable: true, emptySelection: true)
            }
          }
          if frame.surface.app == Chrome.bundle {
            if webControl != nil, item?.ordinaryWebControl == true {
              throw Failure("View changed before dispatch")
            }
            if textGesture == nil
              && (op == "drag" || (op == "key" && !RoutineInput.allows(data, app: Chrome.bundle)))
            {
              canvas = await BrowserCanvas.resolve(data, on: frame.surface)
            } else if op == "click", data["button"] as? String == "left", link == nil,
              let point = frame.surface.point(data), item?.editable != true
            {
              choice = BrowserChoice.at(point, on: frame.surface)
              // Never turn an unverified coordinate into a generic pointer
              // event just because an ordinary control was nearby.
              if item?.ordinaryWebControl == true && choice == nil {
                throw Failure("View changed before dispatch")
              }
            }
          }
          if frame.surface.app == Chrome.bundle,
            link != nil || (op == "click" && data["button"] as? String == "left"),
            (item?.role == "AXLink") != (link != nil)
          {
            throw LinkRefusal.identity
          }
          if op == "hover" || standardButton || exact != nil || op == "fill" || op == "insert"
            || canvas != nil
            || choice != nil
            || textGesture != nil
            || doubleClick != nil
            || EditorShortcut.supports(data, in: frame.surface.app)
            || RoutineInput.allows(data, app: frame.surface.app, target: item)
          {
            if !resolvedTarget
              && (op == "fill" || op == "insert" || textGesture != nil || doubleClick != nil)
            {
              try await awaitFieldReview(frame, ticket: ticket, expires: frame.time + 12)
            }
            let semanticPress = op == "press" && (choice != nil || link != nil)
            guard ticket == generation, eligible(frame.surface), now - frame.time < 12,
              ["open", "search", "video", "scan"].contains(op)
                || InputEvidence.accepts(
                  frame, current: capture.current, resolved: semanticPress || resolvedTarget)
            else { throw Failure("View changed before dispatch") }
            let request = Review(
              id: id, action: data, frame: frame, expires: frame.time + 12,
              preview: "", binding: bound, movie: movie, timeline: timeline, validation: .scoped,
              resolvedTarget: resolvedTarget, exact: exact, link: link,
              canvas: canvas, choice: choice, doubleClick: doubleClick, textGesture: textGesture,
              webPressPoint: webControl?.point, typingEditor: typingEditor,
              fieldTurn: msg["routine"] as? Bool == true
                && (op != "click" || item?.role == "AXTextField") ? msg["turn"] as? Int : nil,
              continuation: continuation)
            try await performAndReport(request, ticket)
            return
          }
        }
        guard continuation == nil else { throw Failure("View changed") }
        guard ticket == generation, eligible(frame.surface) else { throw Failure("Window changed") }
        if EditorShortcut.ripple(data, in: frame.surface.app) {
          let context = try PremiereWorkspace.inspect(
            frame.surface, image: capture.foregroundImage(frame.surface))
          guard context.linkedSelection, ticket == generation, eligible(frame.surface),
            capture.current?.digest == frame.digest
          else { throw Failure("Select the linked timeline segment first.") }
          timeline = context
        }
        if ["click", "drag", "scroll"].contains(op) {
          guard let start = frame.surface.point(data), Input.hitTest(start, frame.surface)
          else { throw Failure("Control obscured") }
          guard capture.current?.digest == frame.digest else {
            throw Failure("View changed before dispatch")
          }
          if op == "drag" {
            guard let end = data["end"] as? Message, let point = frame.surface.point(end),
              Input.hitTest(point, frame.surface)
            else { throw Failure("Control obscured") }
          }
        }
        if let exact, now >= exact.expires || !exact.editor.current(exact.span) {
          throw Failure("Exact text unavailable")
        }
        guard ticket == generation, eligible(frame.surface), now - frame.time < 12 else {
          throw Failure("View changed before dispatch")
        }
        if op == "type" {
          guard let input = RoutineInput.inspect(frame.surface, at: nil),
            input.editable, input.emptySelection
          else { throw Failure("Text target unavailable before input") }
        }
        // Keep control labels local. A coordinate alone says little about the effect.
        let title = bound.isEmpty ? String((labels.first ?? "").prefix(320)) : bound
        let detail =
          approval == nil ? "" : Confirmation.details(data, target: frame.surface, binding: title)
        let review = Review(
          id: id, action: data, frame: frame, expires: approval == nil ? frame.time + 12 : now + 30,
          preview: detail, binding: bound, approval: approval, movie: movie, timeline: timeline,
          revision: revision, exact: exact, link: link, doubleClick: doubleClick,
          itemOpen: itemOpen, textGesture: textGesture, webPressPoint: webControl?.point)
        if approval == nil {
          try await dispatchBound(review, ticket: ticket)
          return
        }
        pending = review
        onReview(review)
        DispatchQueue.main.asyncAfter(deadline: .now() + 30) {
          [weak gate = self, token = review.token] in
          gate?.resolve(token: token, approved: false)
        }
      } catch {
        if ticket == generation {
          refuse(id, error, on: frame)
        }
      }
    }
  }

  /// The focus token is generated by the host, outside the model's action.
  /// It cannot authorize arbitrary coordinates, shortcuts, or selected-text replacement.
  private func documentReview(
    _ msg: Message, id: String, frame: Snapshot, action: Message, op: String, focus: String,
    turn: Int, selected: ExactText?, remembered: ExactText.FollowUp?
  ) async throws -> Review {
    let target = frame.surface
    let request = committedRequest()
    guard try ActionApproval.resolve(msg, op: op, labels: [], requested: !request.isEmpty) == nil,
      frame.foreground, FocusedEditor.nativeFocus(on: target) == focus
    else { throw Failure("Text ownership changed") }
    var review = Review(
      id: id, action: action, frame: frame, expires: frame.time + 12, preview: "", binding: "",
      validation: .scoped, resolvedTarget: true, documentFocus: focus, documentTurn: turn)
    switch op {
    case "select_text":
      review.exact = try await ExactText.bind(
        action, request: request, on: target, image: capture.foregroundImage(target),
        readback: readback?.resolve(window: target.identity, now: now), uncover: uncover)
    case "style_text":
      if let selected {
        review.exact = try await selected.style(action, on: target)
      } else if let remembered {
        review.exact = try await remembered.bind(
          action, on: target, turn: turn, focus: focus, now: now, generation: generation)
      } else {
        throw Failure("Exact text unavailable")
      }
    case "type":
      let editor = try await FocusedEditor.bind(target)
      guard let literal = action["text"] as? String, action.count == 2, literal.count <= 220,
        request.range(of: literal, options: .literal) != nil,
        editor.identity == focus, editor.acceptsInsertion,
        RoutineInput.allows(
          action, app: target.app,
          target: RoutineInput.Target(
            role: "AXTextArea", label: "", editable: true, emptySelection: true))
      else { throw Failure("Field focus interrupted") }
      review.typingEditor = editor
    case "key":
      guard ["pageup", "pagedown"].contains(action["key"] as? String ?? ""),
        RoutineInput.allows(action, app: target.app)
      else { throw Failure("Unsupported key") }
    case "scroll":
      let editor = try await FocusedEditor.bind(target)
      guard action.count == 4, action["x"] as? Double == 0.5, action["y"] as? Double == 0.5,
        let lines = action["lines"] as? Int, (-12...12).contains(lines), lines != 0,
        let point = target.point(action), editor.identity == focus, editor.ownsViewport(point)
      else { throw Failure("Cannot scroll here") }
      review.typingEditor = editor
    default: throw Failure("Unsupported document operation")
    }
    return review
  }

  /// Never pass a background proposal to global event posting or the review path.
  private func backgroundPress(_ msg: Message, id: String, frame: Snapshot) {
    guard pending == nil, executing == nil, !takeover, permitted(), !committedRequest().isEmpty,
      msg["window"] as? String == frame.surface.identity,
      msg["routine"] as? Bool == true, let data = msg["action"] as? Message,
      data.count == 2, data["op"] as? String == "press", let key = data["id"] as? String
    else {
      receipt(id, "Background action unavailable", "")
      return
    }
    let ticket = generation
    proposal = id
    delivery = .none
    completedFields = 0
    executing = Task {
      defer {
        if generation == ticket {
          executing = nil
          proposal = nil
        }
      }
      do {
        let posted = try await BackgroundControls.press(
          id: key, on: frame.surface,
          starting: {
            self.delivery = .unknown
          }
        ) {
          self.generation == ticket && self.permitted() && self.now - frame.time <= 12
            && self.capture.current?.surface == frame.surface
            && self.capture.current?.foreground == false
        }
        if generation == ticket {
          receipt(id, "ok", "Background button invoked. Check the result.", posted)
        }
      } catch {
        if generation == ticket {
          if delivery != .none {
            onReceipt(.refused(id, .interrupted, .unknown))
          } else if !permitted() || IsSecureEventInputEnabled() || !DesktopAccess.current().complete
          {
            onReceipt(.refused(id, .permission))
          } else {
            onReceipt(.refused(id, now - frame.time >= 12 ? .expired : .background))
          }
        }
      }
    }
  }

  func confirm(token: UUID, answer: String) {
    guard let r = pending, r.token == token, let approval = r.approval,
      Confirmation(approval, chinese: false).answer(answer) == .proceed
    else { return }
    resolve(token: token, approved: true)
  }

  private func resolve(token: UUID, approved: Bool) {
    guard let r = pending, r.token == token else { return }
    pending = nil
    onReview(nil)
    guard approved else {
      receipt(r.id, "Review expired", "")
      return
    }
    let ticket = generation
    // Catch an already invalid foreground synchronously. A task hop must
    // never revive an answer submitted against a different window.
    do { try checkAuthority(r.frame.surface) } catch let failure as Failure {
      receipt(r.id, failure.message, "")
      return
    } catch {
      receipt(r.id, "Review authority changed", "")
      return
    }
    executing = Task {
      defer { if generation == ticket { executing = nil } }
      guard generation == ticket else { return }
      do {
        try await dispatchBound(r, ticket: ticket)
      } catch {
        if generation == ticket {
          receipt(r.id, (error as? Failure)?.message ?? "Operation interrupted", "")
        }
      }
    }
  }

  private func dispatchBound(_ r: Review, ticket: Int) async throws {
    try await r.revalidate(current: { self.capture.current }, now: { self.now }) {
      guard self.generation == ticket, !self.committedRequest().isEmpty else {
        throw Failure("Review authority changed")
      }
      try self.checkAuthority(r.frame.surface)
    }
    try Task.checkCancellation()
    guard generation == ticket else { return }
    try checkAuthority(r.frame.surface)
    guard now < r.expires else { throw Failure("Review expired") }
    guard !r.sceneSensitive || capture.current?.digest == r.frame.digest
    else { throw Failure("Review image changed") }
    var validated = r
    validated.validation = .bound
    try await performAndReport(validated, ticket)
  }

  private func awaitFieldReview(_ frame: Snapshot, ticket: Int, expires: TimeInterval) async throws
  {
    try await FieldWriter.awaitReview(frame, current: { self.capture.current }) {
      self.generation == ticket && self.eligible(frame.surface) && self.now < expires
    }
  }

  private func browserKey(_ r: Review) -> String? {
    guard r.op == "key", (r.action["modifiers"] as? [String] ?? []).isEmpty,
      let key = r.action["key"] as? String, RoutineInput.allows(r.action, app: Chrome.bundle)
    else { return nil }
    return [
      "up": "ArrowUp", "down": "ArrowDown", "left": "ArrowLeft", "right": "ArrowRight",
      "tab": "Tab",
    ][key]
  }

  private func performBrowser(_ r: Review, _ ticket: Int, move: Bool = false) async throws {
    let surface = r.frame.surface
    guard r.frame.foreground, let page = ChromeBridge.Binding(surface),
      let point = r.link?.point ?? r.choice?.control.point ?? surface.point(r.action)
        ?? (r.op == "key" ? CGPoint(x: page.viewport.midX, y: page.viewport.midY) : nil),
      var request = ChromeBridge.Request(
        r.op, page: page.url, window: surface.bounds, viewport: page.viewport, point: point)
    else { throw LinkRefusal.document }
    if let link = r.link {
      guard link.identity.label == r.binding,
        link.identity.accepts(r.action, point: point, on: surface),
        let url = link.destination(on: surface)
      else { throw LinkRefusal.identity }
      request.href = url.absoluteString
      let rect = link.identity.bounds
      request.bounds = [
        (rect.minX - page.viewport.minX) / page.viewport.width,
        (rect.minY - page.viewport.minY) / page.viewport.height,
        (rect.maxX - page.viewport.minX) / page.viewport.width,
        (rect.maxY - page.viewport.minY) / page.viewport.height,
      ]
    } else if let choice = r.choice {
      request.name = choice.control.title
    } else if r.op == "scroll" {
      request.lines = r.action["lines"] as? Int
    } else if r.op == "key", let key = browserKey(r) {
      request.key = key
    } else if r.op == "click", let field = BrowserFields.at(point, on: surface) {
      request.field = true
      if !field.title.isEmpty { request.name = field.title }
    } else {
      throw LinkRefusal.unavailable
    }
    let named = r.validation == .scoped && r.op == "press" && (r.link != nil || r.choice != nil)
    var issued: UInt64 = 0
    let reply: ChromeBridge.Reply
    do {
      reply = try await ChromeBridge.execute(request) {
        guard self.generation == ticket, self.now < r.expires, !InputEvidence.held,
          self.eligible(surface), page.matches(surface),
          named || self.capture.current?.digest == r.frame.digest
        else { return false }
        if move {
          guard self.lease?.page == r.binding,
            self.lease?.allows("move", r.frame, at: self.now) == true,
            (try? Chrome.pageBinding(surface)) == r.binding
          else { return false }
        }
        if let link = r.link {
          return link.destination(on: surface)?.absoluteString == request.href
        }
        if let choice = r.choice { return choice.matches(surface) }
        if request.field == true { return BrowserFields.at(point, on: surface) != nil }
        return true
      } starting: {
        if move { self.lease?.remaining -= 1 }
        self.delivery = .started
        issued = HostClock.nowNS
      }
    } catch {
      if issued != 0 { throw Failure("Control activation unconfirmed") }
      throw error
    }
    guard generation == ticket else { return }
    if reply.status == "refused" {
      // A negative commit reply precedes the first CDP write.
      delivery = .none
      throw LinkRefusal.hit
    }
    if reply.status == "verified", let effect = reply.effect {
      onReceipt(
        InputReceipt(
          id: r.id, result: "ok", info: "Browser verified " + effect.rawValue + ".",
          postedAtNS: issued, focusVerified: effect == .focus, browserEffect: effect))
    } else if reply.status == "unknown",
      reply.reason == "posted" && r.op == "key" || reply.reason == "unconfirmed" && r.choice != nil
    {
      receipt(r.id, "ok", "Browser input posted. Check the result.", issued)
    } else {
      throw Failure("Control activation unconfirmed")
    }
  }

  private func performAndReport(_ r: Review, _ ticket: Int) async throws {
    let target = r.frame.surface
    if ["hover", "click", "scroll", "drag", "key", "press", "type", "fill", "insert"].contains(r.op)
    {
      let limit = ContinuousClock.now.advanced(by: .milliseconds(160))
      let settling = InputEvidence.held
      while InputEvidence.held {
        try Task.checkCancellation()
        guard ContinuousClock.now < limit else { throw Failure("Input held") }
        try await Task.sleep(for: .milliseconds(16))
        try checkAuthority(target)
        guard generation == ticket, now < r.expires else { throw Failure("Review expired") }
      }
      if settling && !r.resolvedTarget && !(r.op == "press" && (r.link != nil || r.choice != nil))
        && capture.current?.digest != r.frame.digest
      {
        throw Failure("Review image changed")
      }
    }
    // A receipt permits one fresh AX comparison. It never substitutes for the normal input gate.
    if let proof = r.continuation {
      guard let live = FieldContinuation.Field.focused(on: target),
        proof.field.same(as: live), now < proof.binding.expires,
        generation == ticket, eligible(target), now < r.expires
      else { throw Failure("View changed") }
    }
    // Compound operations can fail after the first effect. A later generic
    // view error is never sufficient evidence to repeat them.
    if !["hover", "click", "scroll", "drag", "key", "press", "fill", "insert"].contains(r.op)
      || r.canvas != nil || r.textGesture != nil
    {
      delivery = .unknown
    }
    if let item = r.itemOpen {
      let posted = try pointer.openItem(item, on: target) {
        r.validation == .bound && self.generation == ticket && self.now < r.expires
          && self.eligible(target) && self.capture.current?.digest == r.frame.digest
      }
      if generation == ticket { receipt(r.id, "ok", "Item double-click posted.", posted) }
      return
    }
    if let hit = r.doubleClick {
      let posted = try pointer.selectWord(hit, on: target) {
        self.generation == ticket && self.now < r.expires && self.eligible(target)
          && self.capture.current?.digest == r.frame.digest
      }
      delivery = .started
      let selected = await hit.selectionVisible(on: target) {
        self.generation == ticket && self.now < r.expires && self.eligible(target)
      }
      if generation == ticket {
        let info =
          selected
          ? "Nonempty text selection observed. Check the selected words."
          : "Double-click posted. Verify selection before formatting."
        receipt(r.id, "ok", info, posted)
      }
      return
    }
    if let gesture = r.textGesture {
      let posted = try await gesture.perform(r.action, on: target, pointer: pointer) {
        self.generation == ticket && self.now < r.expires && self.eligible(target)
          && (self.pointer.dragging || self.capture.current?.digest == r.frame.digest)
      }
      if generation == ticket {
        let info =
          gesture.formatsSelection
          ? "Style shortcut posted to a nonempty selection. Verify the result."
          : "Editor input posted. Check the result."
        receipt(r.id, "ok", info, posted)
      }
      return
    }
    if let canvas = r.canvas {
      let posted = try await canvas.perform(r.action, on: target, pointer: pointer) {
        self.generation == ticket && self.now < r.expires && self.eligible(target)
          && (self.pointer.dragging || self.capture.current?.digest == r.frame.digest)
      }
      if generation == ticket {
        receipt(r.id, "ok", "Canvas input posted. Check the result.", posted)
      }
      return
    }
    if r.op == "drag", target.app == Chrome.bundle, r.validation == .bound,
      let gesture = BrowserCanvas.Gesture(r.action, on: target),
      let point = target.point(r.action), let hit = Chrome.webTarget(point, on: target),
      gesture.permits(hit.page)
    {
      // A drag can be cancelled after down. Never re-plan this as an unposted effect.
      delivery = .unknown
      let posted = try await BrowserCanvas.reviewedDrag(r, pointer: pointer) {
        self.generation == ticket && self.now < r.expires && self.eligible(target)
          && (self.pointer.dragging || self.capture.current?.digest == r.frame.digest)
      }
      if generation == ticket { receipt(r.id, "ok", "Drag posted. Verify the result.", posted) }
      return
    }
    if target.app == Chrome.bundle {
      let field =
        r.op == "click" && r.action["button"] as? String == "left"
        && target.point(r.action).flatMap { BrowserFields.at($0, on: target) } != nil
      if r.link?.browserOwned == true
        || (r.link == nil && ChromeBridge.available
          && (r.choice != nil || field
            || (r.op == "scroll" && BrowserChoice.viewport(r.action, on: target))
            || browserKey(r) != nil))
      {
        try await performBrowser(r, ticket)
        return
      }
    }
    if let choice = r.choice {
      let posted = try pointer.click(choice.control, on: target) {
        self.generation == ticket && self.now < r.expires && self.eligible(target)
          && (r.op == "press" || self.capture.current?.digest == r.frame.digest)
          && choice.matches(target)
      }
      if generation == ticket { receipt(r.id, "ok", "Control clicked. Check the result.", posted) }
      return
    }
    if let link = r.link {
      guard r.frame.foreground, link.identity.label == r.binding,
        link.identity.accepts(r.action, point: link.point, on: target)
      else { throw LinkRefusal.identity }
      let posted = try pointer.click(link, on: target) {
        self.generation == ticket && self.now < r.expires && self.eligible(target)
          && ((r.validation == .scoped && r.op == "press")
            || self.capture.current?.digest == r.frame.digest)
      }
      if generation == ticket {
        pendingLink = (link.identity, r.frame.digest, now)
        receipt(r.id, "ok", "Link clicked. Verify the resulting page.", posted)
      }
      return
    }
    if r.op == "click", r.action["button"] as? String == "left",
      target.app == Chrome.bundle || r.fieldTurn != nil,
      let point = target.point(r.action), let field = FieldWriter.clickTarget(at: point, on: target)
    {
      var sent = false
      let posted = try await FieldWriter.focus(field, target: target, pointer: pointer) {
        self.generation == ticket && self.eligible(target) && self.now < r.expires
          && (sent || self.capture.current?.digest == r.frame.digest)
      } didPost: {
        sent = true
        self.delivery = .started
      }
      guard generation == ticket, eligible(target), let posted else {
        throw Failure("Field focus interrupted")
      }
      if r.fieldTurn != nil, let focused = FieldContinuation.Field.focused(on: target),
        CFEqual(field.element, focused.element)
      {
        rememberField(focused, next: .type, after: r)
      }
      onReceipt(
        InputReceipt(
          id: r.id, result: "ok", info: "Text field focused. No text entered.",
          postedAtNS: posted, focusVerified: true, nextInput: fieldContinuation?.binding.next))
      return
    }
    guard !(r.op == "click" && r.action["button"] as? String == "double"),
      !BrowserText.requiresSelection(r.action, on: target)
    else { throw Failure("Text target unavailable before input") }
    var origin = r.continuation?.field
    if origin == nil, r.fieldTurn != nil,
      FieldContinuation.Next.tab.accepts(r.action) || FieldContinuation.Next.type.accepts(r.action)
    {
      origin = FieldContinuation.Field.focused(on: target)
    }
    let (info, posted) = try await perform(r, ticket)
    guard generation == ticket else { return }
    var focused = false
    if posted != nil, r.fieldTurn != nil,
      let (field, next) = try await FieldContinuation.confirm(
        r.action, on: target, origin: origin,
        valid: { self.generation == ticket && self.eligible(target) && self.now < r.expires }),
      generation == ticket
    {
      focused = r.op == "click"
      rememberField(field, next: next, after: r)
    }
    guard generation == ticket else { return }
    onReceipt(
      InputReceipt(
        id: r.id, result: "ok", info: info, postedAtNS: posted,
        focusVerified: focused, nextInput: fieldContinuation?.binding.next))
  }

  private func rememberField(
    _ field: FieldContinuation.Field, next: FieldContinuation.Next,
    after r: Review
  ) {
    guard let turn = r.fieldTurn else { return }
    fieldContinuation = .init(
      binding: .init(
        receipt: r.id, turn: turn, target: r.frame.surface,
        expires: min(r.expires, now + 2), next: next), field: field)
  }

  private func perform(_ r: Review, _ ticket: Int) async throws -> (String, UInt64?) {
    let data = r.action
    let target = r.frame.surface
    if let focus = r.documentFocus {
      guard generation == ticket, eligible(target), now < r.expires, !InputEvidence.held,
        FocusedEditor.nativeFocus(on: target) == focus,
        r.exact.map({ $0.editor.identity == focus }) ?? true
      else { throw Failure("Text ownership changed") }
      if r.op == "scroll" {
        guard let point = target.point(data), r.typingEditor?.ownsViewport(point) == true
        else { throw Failure("Cannot scroll here") }
        return (
          "scroll dispatched",
          try pointer.perform(data, on: target) {
            self.eligible(target) && self.generation == ticket && self.now < r.expires
          }
        )
      }
      if r.op == "type", let editor = r.typingEditor, let literal = data["text"] as? String {
        return try await editor.insertLiteral(literal) {
          self.generation == ticket && self.eligible(target) && self.now < r.expires
        }
      }
    }
    if target.isDesktop {
      guard generation == ticket, now < r.expires,
        allowsDesktopRequest(data),
        eligible(target)
      else { throw Failure("Desktop changed") }
    }
    let posted: UInt64
    switch r.op {
    case "create_folder":
      let request = committedRequest()
      guard r.validation == .scoped, let folder = DesktopFolder(data, request: request)
      else { throw Failure("Review authority changed") }
      createdFolder = nil
      let created = try await folder.create {
        self.generation == ticket && self.now < r.expires && self.committedRequest() == request
          && self.capture.canSubmit() && self.eligible(target)
      }
      if generation == ticket { createdFolder = created }
      return ("Verified new desktop folder.", nil)
    case "move_folder":
      delivery = .none
      let request = committedRequest()
      guard r.validation == .scoped, let transfer = FolderTransfer(data, request: request),
        let root = FileManager.default.urls(for: .desktopDirectory, in: .userDomainMask).first
      else { throw Failure("Review authority changed") }
      let proof = try await Task.detached(priority: .userInitiated) {
        try transfer.proof(in: root)
      }.value
      try transfer.move(in: root, proof: proof) {
        self.generation == ticket && self.now < r.expires && self.committedRequest() == request
          && self.capture.canSubmit() && self.eligible(target)
      } started: {
        self.delivery = .started
        self.createdFolder = nil
      }
      return ("Verified desktop folder move.", nil)
    case "open_folder":
      let request = committedRequest()
      guard r.validation == .scoped, let folder = FolderNavigation(data, request: request)
      else { throw Failure("Review authority changed") }
      delivery = .none
      var readback: UUID?
      defer {
        if let readback { capture.finishReadback(readback) }
      }
      try await folder.enter(last: createdFolder) {
        self.generation == ticket && self.now < r.expires && self.committedRequest() == request
          && self.capture.canSubmit() && self.eligible(target)
      } started: {
        readback = try self.capture.beginReadback(to: "com.apple.finder")
        self.delivery = .started
      }
      return ("Verified Finder desktop directory.", nil)
    case "select_text", "style_text":
      guard let exact = r.exact, exact.styling == (r.op == "style_text"),
        exact.editor.surface == target, generation == ticket, eligible(target),
        now < r.expires, r.documentFocus != nil || capture.current?.digest == r.frame.digest
      else { throw Failure("Exact text unavailable") }
      let result = try await exact.perform(pointer: pointer) {
        self.generation == ticket && self.now < r.expires && self.eligible(target)
      }
      if !exact.styling, exact.intended != nil, generation == ticket, eligible(target) {
        selectionProof = exact
      } else if !exact.styling, let focus = r.documentFocus, let turn = r.documentTurn,
        generation == ticket, eligible(target)
      {
        followUp = ExactText.FollowUp(
          selection: exact, turn: turn, focus: focus, generation: generation)
      }
      return result
    case "canvas_text":
      guard r.validation == .scoped, r.frame.foreground, let request = CanvasText(data, on: target)
      else { throw Failure("Canvas text target unavailable") }
      let timestamp = try await BrowserCanvas.label(
        request, on: target, pointer: pointer,
        unchanged: { self.capture.current?.digest == r.frame.digest },
        valid: { self.generation == ticket && self.now < r.expires && self.eligible(target) })
      return ("New drawing text read back. Check its placement and color.", timestamp)
    case "search":
      try Chrome.launch(Chrome.search(data), capture: capture)
      return ("Chrome search requested. Verify results in the new tab.", HostClock.nowNS)
    case "open":
      guard let key = data["target"] as? String else { throw Failure("Unknown application") }
      try adapters.open(key, capture: capture)
      posted = HostClock.nowNS
    case "fill", "insert":
      let entries = try FieldWriter.parse(data)
      let fields = try await FieldWriter.resolve(
        entries, in: target, points: r.frame.fieldPoints, uncover: uncover)
      let named =
        r.validation == .scoped && r.resolvedTarget && entries.count == 1
        && (fields[0].role == "AXEmptyField"
          || r.frame.caret != nil
            && FieldWriter.Caret.read(fields[0], on: target) == r.frame.caret)
      guard !r.resolvedTarget || named else { throw Failure("View changed") }
      if !named { try await awaitFieldReview(r.frame, ticket: ticket, expires: r.expires) }
      guard generation == ticket, eligible(target), now < r.expires,
        InputEvidence.accepts(r.frame, current: capture.current, resolved: named),
        fields.map(\.title).joined(separator: " · ") == r.binding
      else { throw Failure("View changed before dispatch") }
      let insertion = try await FieldWriter.insert(
        entries, fields: fields, target: target, pointer: pointer,
        expectedCaret: named && r.op == "insert" ? r.frame.caret : nil,
        starting: {
          self.delivery = .started
        }, completed: { count in self.completedFields = count }
      ) {
        self.generation == ticket && self.eligible(target) && self.now < r.expires
      }
      guard generation == ticket, eligible(target), now < r.expires else {
        throw Failure("Typing interrupted")
      }
      insertionOwnership.remember(insertion.proof)
      return (insertion.info, nil)
    case "revise":
      guard r.validation == .bound, let proof = r.revision,
        proof.field.title == r.binding
      else { throw Failure("Missing revision proof") }
      let change = try FieldRevision(data)
      let editor = try await change.resolve(proof, target: target)
      guard capture.current?.digest == r.frame.digest else {
        throw Failure("View changed before dispatch")
      }
      try await change.apply(to: editor, span: proof.span) {
        self.generation == ticket && self.eligible(target) && self.now < r.expires
          && self.now < proof.expires
      }
      return ("Verified revised range. Nothing submitted.", nil)
    case "press":
      guard let id = data["id"] as? String else { throw Failure("No control ID") }
      let item = try await Accessibility.resolve(id, on: target, webPoint: r.webPressPoint)
      let named =
        r.validation == .scoped && r.resolvedTarget && item.role == "AXButton"
        && item.dialog == nil && target.app != Chrome.bundle
      guard generation == ticket, eligible(target), item.title == r.binding,
        InputEvidence.accepts(r.frame, current: capture.current, resolved: named)
      else { throw Failure("View changed") }
      guard !["AXEmptyField", "AXFocusedField", "AXInsertField"].contains(item.role),
        target.app != Chrome.bundle || !Chrome.isSend(item.title)
      else {
        throw Failure("Ask me to send this draft separately.")
      }
      if target.app == Chrome.bundle {
        if item.role == "AXButton" || BrowserChoice.selectors.contains(item.role) {
          let start = try pointer.click(item, on: target) {
            self.generation == ticket && self.now < r.expires && self.eligible(target)
              && self.capture.current?.digest == r.frame.digest
          }
          return ("Button clicked. Verify the resulting page.", start)
        }
        guard Accessibility.ownsPoint(item, on: target), eligible(target),
          capture.current?.digest == r.frame.digest,
          let page = Chrome.webTarget(item.point, on: target), !page.send
        else { throw Failure("View changed") }
        // The page can redraw synchronously inside AXPress. Fence at call entry
        // and issue one operation only, even if Chrome times out after handling it.
        let start = HostClock.nowNS
        delivery = .unknown
        guard AXUIElementPerformAction(item.element, kAXPressAction as CFString) == .success
        else { throw Failure("Control activation unconfirmed") }
        return ("Control activated. Check the resulting page.", start)
      }
      if item.role == "AXButton", item.windowAction == nil {
        let start = try NativeButton.press(
          item, on: target,
          valid: {
            self.generation == ticket && self.eligible(target) && self.now < r.expires
              && InputEvidence.accepts(r.frame, current: self.capture.current, resolved: named)
          },
          starting: { self.delivery = .unknown })
        return ("Control activated. Check the resulting page.", start)
      }
      if item.windowAction != nil {
        guard named,
          RoutineInput.allowsWindowButton(
            data, control: item, on: target,
            matches: {
              Accessibility.ownsWindowButton(item, on: target, attribute: $0)
            })
        else { throw Failure("View changed") }
      }
      guard Accessibility.ownsPoint(item, on: target, passiveChildrenOnly: true),
        Accessibility.attribute(item.element, kAXEnabledAttribute) as? Bool != false,
        generation == ticket, eligible(target), now < r.expires,
        InputEvidence.accepts(r.frame, current: capture.current, resolved: named)
      else { throw Failure("View changed") }
      if item.windowAction != nil {
        let start = DispatchTime.now().uptimeNanoseconds
        delivery = .unknown
        guard item.pressOnce() else { throw Failure("Control activation unconfirmed") }
        return ("Standard window button pressed.", start)
      }
      posted = try pointer.perform(
        .click, at: item.point, on: target,
        valid: {
          self.generation == ticket && self.eligible(target) && self.now < r.expires
            && InputEvidence.accepts(r.frame, current: self.capture.current, resolved: named)
        }
      ) { Input.hitTest(item.point, target) }
    case "key":
      if let origin = try FieldWriter.navigationOrigin(data) {
        let field = try await Accessibility.resolve(origin, on: target)
        guard FieldWriter.tabOrigin(field, on: target), generation == ticket,
          now < r.expires, capture.current?.digest == r.frame.digest, eligible(target)
        else { throw Failure("Field focus changed before navigation") }
      }
      let ripple = EditorShortcut.ripple(data, in: target.app)
      let editorKey = EditorShortcut.supports(data, in: target.app)
      if PremiereWorkspace.accepts(target.app) && (editorKey || ripple) {
        let workspace: PremiereWorkspace
        do {
          let focusTimeline =
            data["key"] as? String == "3" && data["modifiers"] as? [String] == ["shift"]
          workspace = try PremiereWorkspace.inspect(
            target, image: capture.foregroundImage(target),
            focusingTimeline: focusTimeline)
        } catch {
          throw Failure("Editor focus changed before the shortcut")
        }
        if editorKey, let prior = r.timeline, prior != workspace {
          throw Failure("Editor focus changed before the shortcut")
        }
        if ripple && !workspace.canRipple(after: r.timeline, verified: r.validation == .bound) {
          throw Failure("The timeline or linked selection changed. Check the project.")
        }
        guard generation == ticket, now < r.expires, capture.current?.digest == r.frame.digest,
          eligible(target)
        else { throw Failure("View changed before dispatch") }
      } else if editorKey {
        guard EditorShortcut.workspace(target), generation == ticket, now < r.expires,
          capture.current?.digest == r.frame.digest, eligible(target)
        else { throw Failure("Editor focus changed before the shortcut") }
      }
      if target.app == Chrome.bundle, data["key"] as? String == "enter",
        (data["modifiers"] as? [String] ?? []).contains(where: { ["cmd", "ctrl"].contains($0) })
      {
        throw Failure("Ask me to send this draft separately.")
      }
      delivery = .started
      posted = try Input.key(
        data["key"] as? String ?? "", data["modifiers"] as? [String] ?? [], target)
    case "type":
      // Keep a routine browser typing proposal bound to one focused element
      // for the full Unicode stream, including between chunks.
      let bindFocus = target.app == Chrome.bundle || r.continuation != nil
      let focus =
        r.continuation?.field.element ?? (bindFocus ? FieldWriter.currentFocus(target) : nil)
      if bindFocus && focus == nil { throw Failure("Field focus interrupted") }
      posted = try await Input.text(data["text"] as? String ?? "", target) {
        self.generation == ticket && self.eligible(target) && self.now < r.expires
          && (focus.map { FieldWriter.focused($0, target: target) } ?? !bindFocus)
          && (r.typingEditor?.acceptsInsertion ?? true)
      }
    case "hover":
      guard r.validation == .scoped else { throw Failure("Review authority changed") }
      posted = try pointer.perform(data, on: target) {
        self.generation == ticket && self.now < r.expires && self.eligible(target)
          && InputEvidence.accepts(r.frame, current: self.capture.current, resolved: false)
      }
      return ("Pointer moved without clicking.", posted)
    case "click", "drag", "scroll":
      if r.op != "scroll", target.app == Chrome.bundle, let point = target.point(data),
        let item = Chrome.webTarget(point, on: target), item.send, Chrome.isMailbox(item.page)
      {
        throw Failure("Ask me to send this draft separately.")
      }
      func currentTarget() -> Bool {
        self.generation == ticket && self.now < r.expires && self.eligible(target)
          && (self.pointer.dragging || self.capture.current?.digest == r.frame.digest)
      }
      if r.op == "drag" {
        let deadline = ContinuousClock.now.advanced(by: .milliseconds(450))
        guard let path = AgentPointer.path(data, on: target), currentTarget(),
          path.allSatisfy({ ContinuousClock.now < deadline && Input.hitTest($0, target) })
        else { throw Failure("Drag target obscured") }
        delivery = .unknown
        posted = try await pointer.drag(path, on: target, valid: currentTarget) {
          Input.hitTest($0, target)
        }
      } else {
        posted = try pointer.perform(data, on: target, valid: currentTarget)
      }
    case "send_visible":
      guard !assisted(), try Chrome.sendBinding(data, on: target) == r.binding,
        capture.current?.digest == r.frame.digest, eligible(target), now < r.expires,
        submittedViews.insert(r.frame.digest).inserted
      else {
        throw Failure("Draft changed or release unresolved. Inspect Sent.")
      }
      posted = try pointer.perform(data, on: target) {
        self.generation == ticket && self.eligible(target) && self.now < r.expires
          && self.capture.current?.digest == r.frame.digest
      }
      return ("Send requested, delivery unknown. Inspect Sent.", posted)
    case "round":
      guard target.app == "com.apple.PhotoBooth",
        let side = data["capture_if"] as? String, ["left", "right"].contains(side),
        let winner = data[side] as? String, let raw = data["shutter"] as? Message,
        let shutter = target.point(raw), shutter.y > target.bounds.midY
      else {
        throw Failure("Invalid conditional capture")
      }
      lease = Lease(
        kind: "round", window: target, until: now + 6, shutter: shutter, winner: winner,
        remaining: 1)
      return ("One conditional photo armed for six seconds", nil)
    case "scan":
      guard assisted(), target.app == "com.apple.QuickTimePlayerX",
        let count = data["samples"] as? Int, (2...48).contains(count)
      else { throw Failure("Invalid search") }
      guard let movie = r.movie, try await QuickTimeTransport.open(target).movie == movie,
        ticket == generation, eligible(target), now < r.expires
      else { throw Failure("Movie changed before search") }
      lease = Lease(
        kind: "scan", window: target, until: now + 65, remaining: count,
        movie: movie, interval: try movie.interval(data))
      return (String(movie.duration), nil)
    case "play", "track":
      if target.app == Chrome.bundle {
        guard try Chrome.pageBinding(target) == r.binding, eligible(target), now < r.expires else {
          throw Failure("Chrome page changed before play")
        }
      }
      let duration = r.op == "track" ? (data["seconds"] as? Int ?? 1) : 65
      lease = Lease(
        kind: r.op, window: target, until: now + Double(min(duration, 65)),
        page: target.app == Chrome.bundle ? r.binding : nil)
      return ("Window permission granted for \(duration) seconds", nil)
    case "video", "compose", "clock", "send":
      guard assisted() else { throw Failure("Enable assisted mode") }
      let info = try await adapters.execute(r)
      if r.op == "clock", data["ticking"] as? Bool == true, generation == ticket {
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
          Task { @MainActor in await self?.tick(target, ticket) }
        }
      }
      return (info, nil)
    default: throw Failure("Unsupported operation")
    }
    return ("dispatched", posted)
  }

  private func tick(_ target: Surface, _ ticket: Int) async {
    guard ticket == generation, !clockBusy else { return }
    guard eligible(target), assisted() else {
      fail("Clock stopped")
      return
    }
    clockBusy = true
    defer { clockBusy = false }
    do { try await adapters.tick(target) } catch {
      if generation == ticket { fail("Clock update failed") }
    }
  }
}
