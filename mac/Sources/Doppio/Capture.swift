import AppKit
import Carbon
import CoreAudio
@preconcurrency import CoreImage
import CryptoKit
import ScreenCaptureKit

struct Surface: Equatable {
  let app: String
  let pid: pid_t
  let id: CGWindowID
  let bounds: CGRect
  /// A logical desktop has no screenshot, input coordinates or AX tree.
  /// Keep its owner PID local so a focus change still retires proposals.
  var windowless: Bool { id == kCGNullWindowID && app == "doppio.desktop" }
  var isDesktop: Bool { windowless || (id == kCGNullWindowID && app == "com.apple.finder") }
  var identity: String {
    if windowless { return "desktop-workspace" }
    return isDesktop ? "finder-desktop" : "\(app):\(pid):\(id):\(bounds)"
  }

  /// Apply the same exclusions before starting capture and when advertising
  /// possible task windows. Never depend on secure input alone for auth panels.
  static func permitsApplication(_ bundleID: String) -> Bool {
    let name = bundleID.lowercased()
    guard !name.isEmpty, name != Bundle.main.bundleIdentifier?.lowercased(),
      !name.contains("1password")
    else { return false }
    return ![
      "com.apple.securityagent", "com.apple.authorizationhost", "com.apple.coreauthui",
      "com.apple.loginwindow", "com.apple.passwords", "com.apple.systempreferences",
      "com.apple.keychainaccess", "com.apple.terminal", "com.googlecode.iterm2",
      "dev.doppio.companion", SystemAlert.bundleID,
    ].contains(name)
  }

  static func window(_ item: Message, ownedBy active: NSRunningApplication) -> Surface? {
    guard item[kCGWindowLayer as String] as? Int == 0,
      item[kCGWindowOwnerPID as String] as? pid_t == active.processIdentifier,
      let app = active.bundleIdentifier, permitsApplication(app),
      let id = item[kCGWindowNumber as String] as? CGWindowID, id != kCGNullWindowID,
      let rect = item[kCGWindowBounds as String] as? [String: Double],
      let bounds = CGRect(dictionaryRepresentation: rect as CFDictionary),
      bounds.width >= 80, bounds.height >= 60
    else { return nil }
    return Surface(app: app, pid: active.processIdentifier, id: id, bounds: bounds)
  }

  /// Rows must come from the on-screen list excluding desktop elements. A
  /// small, protected or otherwise unshareable real window still blocks this
  /// mode. Only Doppio's own panels are exempt.
  static func clearDesktop(
    app: String?, pid: pid_t, rows: [Message], companion: pid_t
  ) -> Surface? {
    guard let app, app == "com.apple.finder", pid > 0, pid != companion,
      rows.allSatisfy({ row in
        guard let layer = row[kCGWindowLayer as String] as? Int else { return false }
        return layer != 0 || row[kCGWindowOwnerPID as String] as? pid_t == companion
      })
    else { return nil }
    return Surface(app: app, pid: pid, id: kCGNullWindowID, bounds: .zero)
  }

  /// A desktop request does not imply permission to capture other visible windows.
  /// A known protected owner or a missing window list still fails closed.
  static func desktopScope(app: String?, pid: pid_t?, rows: [Message], companion: pid_t) -> Surface?
  {
    if let pid {
      guard pid > 0, pid == companion || app.map(permitsApplication) == true else { return nil }
      if let desk = clearDesktop(app: app, pid: pid, rows: rows, companion: companion) {
        return desk
      }
    } else {
      guard app == nil,
        rows.allSatisfy({ row in
          guard let layer = row[kCGWindowLayer as String] as? Int else { return false }
          return layer != 0 || row[kCGWindowOwnerPID as String] as? pid_t == companion
        })
      else { return nil }
    }
    return Surface(app: "doppio.desktop", pid: pid ?? 0, id: kCGNullWindowID, bounds: .zero)
  }

  // Ordinary input, AX, and window-switching callers require a real window.
  static func front(allowDesktop: Bool = false) -> Surface? {
    let active = NSWorkspace.shared.frontmostApplication
    guard
      let list = CGWindowListCopyWindowInfo(
        [.optionOnScreenOnly, .excludeDesktopElements],
        kCGNullWindowID) as? [Message]
    else { return nil }
    if let active {
      let candidates = list.compactMap { window($0, ownedBy: active) }
      if let result = WindowDirectory.foreground(candidates) { return result }
    }
    guard allowDesktop else { return nil }
    return desktopScope(
      app: active?.bundleIdentifier, pid: active?.processIdentifier, rows: list,
      companion: ProcessInfo.processInfo.processIdentifier)
  }

  func point(_ data: Message) -> CGPoint? {
    guard !isDesktop, let x = data["x"] as? Double, let y = data["y"] as? Double,
      (0...1).contains(x), (0...1).contains(y)
    else { return nil }
    return CGPoint(
      x: bounds.minX + (bounds.width - 1) * x,
      y: bounds.minY + (bounds.height - 1) * y)
  }

  var cocoa: CGRect? {
    guard !isDesktop else { return nil }
    return CGRect(
      x: bounds.minX, y: (NSScreen.screens.first?.frame.height ?? 0) - bounds.maxY,
      width: bounds.width, height: bounds.height)
  }
}

/// ScreenCaptureKit displayTime and mach_absolute_time use the same host ticks.
/// Convert both with the system timebase before sending integer nanoseconds.
enum HostClock {
  static var nowNS: UInt64 { AudioConvertHostTimeToNanos(mach_absolute_time()) }

  static func captureNS(_ ticks: UInt64?, now: UInt64 = mach_absolute_time()) -> UInt64? {
    guard let ticks, ticks > 0, ticks <= now else { return nil }
    return AudioConvertHostTimeToNanos(ticks)
  }
}

/// Main-queue state for a single stream. Preserve the first display time
/// across duplicate JPEGs, including while another frame awaits its ACK.
final class DisplaySampleBuffer {
  struct Sample {
    let image: Data
    let digest: Data
    let displayTicks: UInt64?
  }

  private(set) var latest: Sample?
  private var wakeID: UUID?

  func receive(
    _ image: Data, digest: Data, ticks: UInt64?, now: UInt64 = mach_absolute_time()
  ) {
    guard latest?.digest != digest else { return }
    wakeID = nil
    // Admit at most 32 ms of display lead, below our 50 ms frame interval.
    // Implausible timestamps stay unknown even after a long ACK delay.
    let bounded = ticks.flatMap { stamp -> UInt64? in
      guard stamp > 0, stamp <= now || stamp - now <= AudioConvertNanosToHostTime(32_000_000)
      else { return nil }
      return stamp
    }
    latest = Sample(image: image, digest: digest, displayTicks: bounded)
  }

  /// An early wake-up must enter the same clock and authorization checks
  /// again. The callback carries neither pixels nor a replacement timestamp.
  func deferIfEarly(
    now: UInt64,
    schedule: (Int, @escaping () -> Void) -> Void = { delay, work in
      DispatchQueue.main.asyncAfter(deadline: .now() + .nanoseconds(delay), execute: work)
    },
    wake: @escaping () -> Void
  ) -> Bool {
    guard let ticks = latest?.displayTicks, ticks > now else {
      wakeID = nil
      return false
    }
    if wakeID == nil {
      let ticket = UUID()
      wakeID = ticket
      let delay = max(1, Int(AudioConvertHostTimeToNanos(ticks - now)))
      schedule(delay) { [weak self] in
        guard let self, self.wakeID == ticket else { return }
        self.wakeID = nil
        wake()
      }
    }
    return true
  }

  func reset() {
    wakeID = nil
    latest = nil
  }
}

struct Snapshot {
  let surface: Surface
  let digest: Data
  let time: TimeInterval
  let seq: Int
  var capturedAtNS: UInt64? = nil
  var foreground = true
  var windows: [WindowCandidate] = []
  var desktopUnavailable = false
  var transition: (previous: String, turn: Int)?
  var fieldPoints: [String: CGPoint] = [:]
  var caret: FieldWriter.Caret?

  var badge: String {
    if surface.windowless { return "Desktop · No window" }
    if surface.isDesktop { return desktopUnavailable ? "Desktop · No image" : "Desktop" }
    let key = WindowDirectory.key(surface)
    let title: String
    if let entry = windows.first(where: { $0.key == key }) {
      let siblings = windows.filter { $0.name == entry.name }
      let number = siblings.firstIndex { $0.key == key } ?? 0
      title = siblings.count > 1 ? "\(entry.name) · \(number + 1)" : entry.name
    } else {
      title = surface.app
    }
    return foreground ? title : title + " · Background"
  }

  func message(epoch: Int, image: Data) -> Message {
    var value: Message = [
      "event": "frame", "epoch": epoch, "seq": seq, "window": surface.identity,
      "app": surface.app, "image": image.base64EncodedString(),
      "foreground": foreground,
    ]
    if surface.isDesktop {
      value["desktop"] = true
      if desktopUnavailable || surface.windowless {
        value["desktop_unavailable"] = true
        value["image"] = ""
        return value
      }
    } else {
      value["target"] = WindowDirectory.key(surface)
      value["windows"] = windows.prefix(16).map(\.message)
      if windows.count > 16 {
        value["additional_windows"] = windows.dropFirst(16).map(\.message)
      }
      if let transition, !image.isEmpty {
        value["rebound_from"] = transition.previous
        value["binding_turn"] = transition.turn
      }
    }
    // Empty bytes reference the previously published image and its original display time.
    if !image.isEmpty, let capturedAtNS { value["captured_at_ns"] = capturedAtNS }
    return value
  }
}

class Capture: NSObject, SCStreamOutput, SCStreamDelegate {
  private let queue = DispatchQueue(label: "doppio.encode", qos: .userInitiated)
  private let context = CIContext(options: [.cacheIntermediates: false])
  private var stream: SCStream?
  private var serial = 0
  private var seq = 0
  private var pending: Int?
  private var timer: Timer?
  private var surface: Surface?
  private let samples = DisplaySampleBuffer()
  private var lastPublish = 0.0
  private var publishedDigest: Data?
  private var desktopCapture: (display: CGDirectDisplayID, deadline: TimeInterval)?
  private var firstWindowFrameDeadline: TimeInterval?
  private(set) var initialCapture: InitialCapture?
  private var desktopUnavailable = false
  private var scope = ""
  private var deadline = 0.0
  private var switching = false
  private var readback: UUID?

  /// Retire the old input surface now, but wait for a one-shot native
  /// verification before binding a newly opening window. No pixels or input
  /// from intermediate animation frames can escape during this interval.
  func beginReadback(to destination: String) throws -> UUID {
    guard !switching, readback == nil else { throw Failure("Window changed") }
    try expect(destination)
    let ticket = UUID()
    readback = ticket
    return ticket
  }

  // Hold foreground following only during native close or geometry readback.
  func beginWindowReadback(_ target: Surface) throws -> UUID {
    guard !switching, readback == nil, surface == target, !background
    else { throw Failure("Window changed") }
    let ticket = UUID()
    deadline = ProcessInfo.processInfo.systemUptime + 2
    readback = ticket
    return ticket
  }

  func finishReadback(_ ticket: UUID) {
    if readback == ticket { readback = nil }
  }

  var awaitingReadback: Bool { readback != nil }
  private var activation: WindowFollow.Activation?
  private var requestedPage: URL?
  private var oldDocument: AXUIElement?
  private var pageCheck: Task<Void, Never>?
  private var background = false
  private var selection: UUID?
  private var directoryAt = 0.0
  private var directory: [Surface] = []
  private var advertised: [WindowCandidate] = []
  private var observedFront: Surface?
  private(set) var snapshots = [Int: Snapshot]()
  private(set) var current: Snapshot?
  /// Supply the already consented pixels only while the same foreground
  /// sample is still current. This never requests another screen capture.
  func foregroundImage(_ surface: Surface) -> Data? {
    guard let current, current.foreground, !surface.isDesktop, current.surface == surface,
      let sample = samples.latest, sample.digest == current.digest
    else { return nil }
    return sample.image
  }
  // current can already include an image waiting for the previous pipe ACK.
  // A control sample must only refer to a sequence the service has received.
  var published: Snapshot? { snapshots[seq] }

  func recordCaret(_ caret: FieldWriter.Caret?, points: [String: CGPoint] = [:], for snapshot: Snapshot) {
    guard published?.seq == snapshot.seq, snapshot.foreground else { return }
    snapshots[snapshot.seq]?.caret = caret
    snapshots[snapshot.seq]?.fieldPoints = points
  }
  var publish: (Snapshot, Data) -> Void = { _, _ in }
  var lost: (String) -> Void = { _ in }
  var willChange: (Surface) -> Void = { _ in }
  var preserveTask: (Snapshot) -> Int? = { _ in nil }
  private var transition: (previous: String, turn: Int)?
  var taskSurface: Surface? { current?.surface ?? (transition == nil ? nil : surface) }

  func initialSurface() -> Surface? {
    guard !IsSecureEventInputEnabled(), DesktopAccess.current().complete else { return nil }
    return Surface.front(allowDesktop: true)
  }

  /// Older releases cannot suppress menu and child windows explicitly.
  var desktopDisplay: CGDirectDisplayID? {
    guard #available(macOS 14.2, *) else { return nil }
    let display = CGMainDisplayID()
    return display == kCGNullDirectDisplay ? nil : display
  }

  var ready: Bool { current != nil && selection == nil }

  func acceptsAnnotation(window: String?) -> Bool {
    guard ready, let current, !current.surface.isDesktop, current.foreground,
      current.surface.identity == window
    else {
      return false
    }
    return current.surface == initialSurface()
  }

  func canSubmit() -> Bool {
    guard let current, let front = initialSurface(), ready else { return false }
    if current.foreground { return current.surface == front }
    return !front.isDesktop && current.surface != front
      && WindowDirectory.resolve(WindowDirectory.key(current.surface)) == current.surface
  }

  /// A task switch is acknowledged separately from user-initiated view changes.
  /// Never publish the old window while raising the requested one.
  @MainActor func select(
    key: String, present: Bool, from origin: Snapshot,
    stage: (WindowDirectory.Stage) -> Void = { _ in }, valid: () -> Bool
  ) async throws {
    guard selection == nil, !switching, valid(), !origin.surface.isDesktop,
      let front = initialSurface(), !front.isDesktop,
      current?.surface == origin.surface, current?.foreground == origin.foreground,
      (front == origin.surface) == origin.foreground
    else { throw WindowIssue.origin }
    guard let candidate = origin.windows.first(where: { $0.key == key }),
      origin.windows.filter({ $0.key == key }).count == 1,
      let logical = candidate.logical
    else { throw WindowIssue.candidate }
    let inventory = WindowDirectory.list()
    let same = inventory.filter { WindowDirectory.logicalKey($0) == logical }
    guard same.count == 1, let target = same.first, (target == front) == candidate.front
    else { throw WindowIssue.candidate }
    guard WindowDirectory.key(target) == key else { throw WindowIssue.layout }
    stage(.resolved)
    if let previous = candidate.relations, !previous.isEmpty {
      let layout = WindowLayout(
        inventory, front: front, displays: WindowDirectory.displays())
      guard layout.relations(target) == previous else { throw WindowIssue.layout }
    }
    let token = UUID()
    selection = token
    defer { if selection == token { selection = nil } }
    if present && target != front {
      try await WindowDirectory.raise(target, stage: stage) {
        valid() && self.selection == token && self.surface == origin.surface
      }
    }
    try Task.checkCancellation()
    guard selection == token, valid(), surface == origin.surface,
      let after = initialSurface(), after == (present ? target : front),
      WindowDirectory.resolve(key) == target
    else { throw WindowIssue.foreground }
    stage(.foreground)
    guard target != after || WindowDirectory.focused(target) != false else {
      throw WindowIssue.focus
    }
    scope = target.app
    follow(target, background: target != after)
    stage(.selected)
  }

  func start(_ approved: Surface) {
    stop()
    scope = approved.app
    timer = Timer.scheduledTimer(withTimeInterval: 0.1, repeats: true) { [weak self] _ in
      self?.check()
    }
    follow(approved, initial: true)
  }

  func expect(_ app: String, page: URL? = nil) throws {
    if surface?.isDesktop == true, !canSubmit() { throw Failure("Desktop changed") }
    pageCheck?.cancel()
    pageCheck = nil
    oldDocument =
      page != nil && surface?.isDesktop == false
      ? surface.flatMap(Accessibility.document) : nil
    requestedPage = page
    scope = app
    switching = true
    deadline = ProcessInfo.processInfo.systemUptime + 8
    detach()
  }

  /// Delivery and foreground evidence are independent. Never accept a frame
  /// from a different process merely because it uses the same bundle ID.
  @MainActor func activationHandler(for app: String)
    -> @Sendable (NSRunningApplication?, Error?) -> Void
  {
    let ticket = serial
    activation = .pending
    let finish: @MainActor @Sendable (pid_t?) -> Void = { [weak self] pid in
      guard let self, self.serial == ticket, self.switching, self.scope == app,
        self.activation == .pending
      else { return }
      guard let pid, pid > 0 else {
        self.lost("Could not verify application launch.")
        return
      }
      self.activation = .launched(pid)
    }
    return { running, error in
      let valid = error == nil && running?.bundleIdentifier == app && running?.isTerminated == false
      let pid = valid ? running?.processIdentifier : nil
      Task { @MainActor in finish(pid) }
    }
  }

  private func check() {
    // A closed window has already revoked its scope. Its bounded transition
    // below owns the next bind until it succeeds or the session is paused.
    guard surface != nil || switching else { return }
    let now = ProcessInfo.processInfo.systemUptime
    let protected =
      !CGPreflightScreenCaptureAccess() || !AXIsProcessTrusted() || IsSecureEventInputEnabled()
    if awaitingReadback && !protected && now < deadline { return }
    if selection != nil && !protected { return }
    let front = protected ? nil : Surface.front(allowDesktop: !background)
    guard checkStartup(front: front, alert: SystemAlert.frontmost, protected: protected, now: now)
    else { return }
    if let front, !front.isDesktop { refreshDirectory(front, now: now) }
    if !switching, let front, let published, let surface,
      let task = WindowFollow.taskWindow(
        current: surface, front: front, directory: directory, background: background),
      let turn = preserveTask(published)
    {
      scope = task.app
      follow(task, background: task != front)
      transition = (WindowDirectory.key(surface), turn)
      return
    }
    switch WindowFollow.route(
      current: surface, front: front, protected: protected,
      expected: switching ? scope : nil, waiting: now < deadline,
      background: background, stillAvailable: surface.map(directory.contains) == true,
      activation: activation)
    {
    case .pause:
      lost("Screen unavailable or protected input")
    case .wait: break
    case .keep:
      switching = false
      if let desktopCapture, now >= desktopCapture.deadline, samples.latest == nil, let surface {
        withoutDesktopImage(surface)
      } else if now - lastPublish > 0.15 {
        push()
      }
    case .replace:
      guard let front else { return }
      if switching, let requestedPage {
        if now >= deadline {
          lost("Could not verify the new browser page. Check Chrome.")
          return
        }
        guard pageCheck == nil else { return }
        let ticket = serial
        pageCheck = Task { @MainActor in
          let page = await Task.detached(priority: .userInitiated) {
            Accessibility.document(front)
          }.value
          guard ticket == serial, !Task.isCancelled else { return }
          self.pageCheck = nil
          guard let page, self.oldDocument.map({ !CFEqual($0, page) }) ?? true,
            let url = Accessibility.attribute(page, kAXURLAttribute) as? URL,
            Chrome.matches(requestedPage, actual: url),
            Surface.front() == front, !IsSecureEventInputEnabled(),
            CGPreflightScreenCaptureAccess()
          else { return }
          self.requestedPage = nil
          self.oldDocument = nil
          self.switching = false
          self.follow(front)
        }
        return
      }
      if surface != nil && !switching { willChange(front) }
      switching = false
      scope = front.app
      follow(front)
    }
  }

  func checkStartup(
    front: Surface?, alert: @autoclosure () -> Bool, protected: Bool, now: TimeInterval
  ) -> Bool {
    guard
      let route = initialCapture?.route(
        front: front, alert: !protected && alert(), protected: protected, now: now)
    else { return true }
    switch route {
    case .normal: return true
    case .wait:
      samples.reset()
      return false
    case .pause:
      detach()
      lost("Screen unavailable or protected input")
      return false
    case .resume:
      // Keep the original filtered stream. Discard samples received during the
      // alert and give the exact returning window its usual first-frame budget.
      initialCapture = nil
      if let desktopCapture {
        self.desktopCapture = (desktopCapture.display, now + 3)
      } else {
        armFirstFrameTimeout(now: now)
      }
      return true
    }
  }

  // ScreenCaptureKit can start a stream without ever delivering a usable buffer.
  // Bound the wait for publication, including content discovery and encoding.
  func armFirstFrameTimeout(
    initial: Surface? = nil, now: TimeInterval = ProcessInfo.processInfo.systemUptime
  ) {
    if let initial { initialCapture = InitialCapture(target: initial) }
    firstWindowFrameDeadline = now + 4
  }

  func expireWindowIfNeeded(now: TimeInterval = ProcessInfo.processInfo.systemUptime) -> Bool {
    guard initialCapture?.waiting != true, let deadline = firstWindowFrameDeadline, now >= deadline
    else { return false }
    // Invalidate the binding before notifying the session. A late stream or
    // encode callback must never release input queued against this window.
    detach()
    lost("Window capture timed out. Check screen sharing and submit again.")
    return true
  }

  private func follow(_ target: Surface, background: Bool = false, initial: Bool = false) {
    detach()
    surface = target
    self.background = background
    let displayID = target.isDesktop && !target.windowless ? desktopDisplay : nil
    if target.isDesktop {
      guard !background, initialSurface() == target else {
        lost("Desktop changed")
        return
      }
      guard let displayID else {
        withoutDesktopImage(target)
        return
      }
      desktopCapture = (displayID, ProcessInfo.processInfo.systemUptime + 3)
      if initial { initialCapture = InitialCapture(target: target) }
    } else {
      armFirstFrameTimeout(initial: initial ? target : nil)
    }
    let ticket = serial
    Task { @MainActor in
      guard serial == ticket, !target.isDesktop || initialSurface() == target else { return }
      do {
        let content = try await SCShareableContent.excludingDesktopWindows(
          !target.isDesktop, onScreenWindowsOnly: true)
        guard serial == ticket else { return }
        let config = SCStreamConfiguration()
        config.minimumFrameInterval = CMTime(value: 1, timescale: 20)
        config.queueDepth = 3
        config.showsCursor = false
        config.capturesAudio = false
        config.ignoreShadowsSingleWindow = true
        config.scalesToFit = true
        config.pixelFormat = kCVPixelFormatType_32BGRA
        let filter: SCContentFilter
        let bounds: CGRect
        if target.isDesktop {
          guard initialSurface() == target else { return }
          guard #available(macOS 14.2, *), let displayID, desktopDisplay == displayID,
            let selected = DesktopShare.filter(content, for: target, displayID: displayID)
          else {
            withoutDesktopImage(target)
            return
          }
          bounds = selected.bounds
          filter = selected.filter
          filter.includeMenuBar = false
          config.includeChildWindows = false
          config.ignoreShadowsDisplay = true
        } else {
          bounds = target.bounds
          guard
            let window = content.windows.first(where: {
              $0.windowID == target.id && $0.owningApplication?.processID == target.pid
            })
          else {
            self.ended(target, message: "Window unavailable")
            return
          }
          if !background,
            let display = content.displays.first(where: { $0.frame.contains(target.bounds) }),
            let crop = WindowCrop.source(target.bounds, on: display.frame)
          {
            // Desktop-independent sheet capture can return the scaled parent
            // window inside the sheet's buffer. Bind to the single selected
            // window and crop in display points to retain the on-screen mapping.
            filter = SCContentFilter(display: display, including: [window])
            config.sourceRect = crop
            config.ignoreShadowsDisplay = true
            if #available(macOS 14.2, *) {
              filter.includeMenuBar = false
              config.includeChildWindows = false
            }
          } else {
            // A window straddling monitors cannot be represented by one display crop.
            filter = SCContentFilter(desktopIndependentWindow: window)
            config.ignoreGlobalClipSingleWindow = true
            guard abs(filter.contentRect.width - target.bounds.width) <= 1,
              abs(filter.contentRect.height - target.bounds.height) <= 1
            else {
              self.ended(target, message: "Move the entire window onto one display")
              return
            }
          }
        }
        // Keep small Retina toolbar glyphs legible. Bound the long edge so
        // the policy models see the same aspect ratio without a second resize.
        let scale = min(2, 1536 / max(bounds.width, bounds.height))
        config.width = max(2, Int(bounds.width * scale) / 2 * 2)
        config.height = max(2, Int(bounds.height * scale) / 2 * 2)
        let newStream = SCStream(filter: filter, configuration: config, delegate: self)
        try newStream.addStreamOutput(self, type: .screen, sampleHandlerQueue: queue)
        if target.isDesktop, initialSurface() != target || desktopDisplay != displayID { return }
        stream = newStream
        try await newStream.startCapture()
        if ticket != serial { try? await newStream.stopCapture() }
      } catch {
        if ticket == serial {
          self.ended(target, message: "Screen capture failed. Check permission.")
        }
      }
    }
  }

  /// A missing desktop layer or a first-frame timeout is explicit on the
  /// wire. Never widen the filter or reuse pixels from an earlier window.
  private func withoutDesktopImage(_ target: Surface) {
    guard target.isDesktop, surface == target, current == nil, initialSurface() == target else {
      return
    }
    detach()
    surface = target
    desktopUnavailable = true
    push()
  }

  func stream(_ stream: SCStream, didStopWithError error: Error) {
    DispatchQueue.main.async { [weak self] in
      guard let self, self.stream === stream, let target = self.surface else { return }
      self.ended(target, message: "Screen stream ended")
    }
  }

  /// Closing a modal often ends its stream before the next foreground poll.
  /// Revoke immediately. Rebind only to a different permitted foreground
  /// surface and only while the same sharing session still owns this stream.
  private func ended(_ target: Surface, message: String) {
    guard surface == target else { return }
    if initialCapture?.waiting == true {
      detach()
      lost(message)
      return
    }
    if target.isDesktop, current == nil, initialSurface() == target {
      withoutDesktopImage(target)
      return
    }
    if background {
      lost("The task window is no longer available")
      return
    }
    guard CGPreflightScreenCaptureAccess(), !IsSecureEventInputEnabled() else {
      lost("Screen unavailable or protected input")
      return
    }
    willChange(target)
    detach()
    let ticket = serial
    DispatchQueue.main.asyncAfter(deadline: .now() + 0.12) { [weak self] in
      guard let self, self.serial == ticket else { return }
      let protected = !CGPreflightScreenCaptureAccess() || IsSecureEventInputEnabled()
      let front = protected ? nil : self.initialSurface()
      guard let front,
        WindowFollow.route(
          current: target, front: front, protected: protected,
          expected: self.switching ? self.scope : nil) == .replace
      else {
        self.lost(message)
        return
      }
      self.switching = false
      self.scope = front.app
      self.follow(front)
    }
  }

  func stream(
    _ stream: SCStream, didOutputSampleBuffer sample: CMSampleBuffer, of type: SCStreamOutputType
  ) {
    guard type == .screen, sample.isValid, let pixels = sample.imageBuffer,
      let attachments = CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: false)
        as? [[SCStreamFrameInfo: Any]],
      let status = attachments.first?[.status] as? Int, status == SCFrameStatus.complete.rawValue
    else { return }
    let displayTicks = (attachments.first?[.displayTime] as? NSNumber)?.uint64Value
    let image = CIImage(cvPixelBuffer: pixels)
    guard
      let data = context.jpegRepresentation(
        of: image, colorSpace: CGColorSpaceCreateDeviceRGB(),
        options: [kCGImageDestinationLossyCompressionQuality as CIImageRepresentationOption: 0.86]),
      !data.isEmpty, data.count < 2_000_000
    else { return }
    let digest = Data(SHA256.hash(data: data))
    DispatchQueue.main.async { [weak self] in
      guard let self, self.stream === stream, self.initialCapture?.waiting != true else { return }
      self.samples.receive(data, digest: digest, ticks: displayTicks)
      self.push()
    }
  }

  private func refreshDirectory(_ front: Surface, now: TimeInterval) {
    // A rejected focus sample needs a new AX read, even on a static page.
    let conflicted = advertised.contains { $0.front && $0.focused == false }
    guard observedFront != front || now - directoryAt >= (conflicted ? 0.12 : 0.5) else { return }
    observedFront = front
    directoryAt = now
    directory = WindowDirectory.list()
    advertised = WindowCandidate.describe(directory, front: front)
  }

  private func push() {
    guard selection == nil, initialCapture?.waiting != true, let surface else { return }
    // Both the periodic check and sample delivery pass through here. Even a
    // first sample arriving after a delayed timer must respect the deadline.
    guard !expireWindowIfNeeded() else { return }
    if surface.isDesktop {
      guard !background, !switching, initialSurface() == surface else { return }
      if desktopUnavailable {
        let snap = Snapshot(
          surface: surface, digest: Data(), time: ProcessInfo.processInfo.systemUptime,
          seq: seq + 1,
          desktopUnavailable: true)
        emit(snap, image: Data())
        return
      }
      guard let desktopCapture, desktopCapture.display == desktopDisplay else {
        lost("Main display changed")
        return
      }
    } else {
      guard let front = Surface.front(), (surface == front) != background,
        !IsSecureEventInputEnabled(), CGPreflightScreenCaptureAccess(), AXIsProcessTrusted()
      else { return }
      refreshDirectory(front, now: ProcessInfo.processInfo.systemUptime)
      if background && !directory.contains(surface) { return }
    }
    guard let latest = samples.latest else { return }
    let now = mach_absolute_time()
    let snap = Snapshot(
      surface: surface, digest: latest.digest, time: ProcessInfo.processInfo.systemUptime,
      seq: seq + 1,
      capturedAtNS: HostClock.captureNS(latest.displayTicks, now: now),
      foreground: !background, windows: advertised, transition: transition)
    let ticket = serial
    if samples.deferIfEarly(
      now: now,
      wake: { [weak self] in
        guard let self, self.serial == ticket else { return }
        self.push()
      })
    {
      // Revoke old pixel-sensitive approvals immediately, as for a pending
      // ACK. Never make a new surface ready before its first displayed frame.
      if current != nil { current = snap }
      return
    }
    emit(snap, image: latest.image)
  }

  func emit(_ snap: Snapshot, image: Data) {
    firstWindowFrameDeadline = nil
    current = snap
    guard pending == nil else { return }
    let priorPoints = publishedDigest == snap.digest ? published?.fieldPoints : nil
    let priorCaret = publishedDigest == snap.digest ? published?.caret : nil
    seq += 1
    pending = seq
    lastPublish = snap.time
    snapshots[seq] = snap
    snapshots[seq]?.caret = priorCaret
    snapshots[seq]?.fieldPoints = priorPoints ?? [:]
    transition = nil
    snapshots.removeValue(forKey: seq - 300)
    let payload = publishedDigest == snap.digest ? Data() : image
    publishedDigest = snap.digest
    publish(snap, payload)
  }

  func ack(_ id: Int) {
    guard pending == id else { return }
    pending = nil
    if let latest = samples.latest, latest.digest != publishedDigest { push() }
  }

  private func detach() {
    readback = nil
    activation = nil
    transition = nil
    serial += 1
    initialCapture = nil
    firstWindowFrameDeadline = nil
    desktopCapture = nil
    desktopUnavailable = false
    background = false
    selection = nil
    directory.removeAll()
    advertised.removeAll()
    observedFront = nil
    if let old = stream { old.stopCapture { _ in } }
    stream = nil
    surface = nil
    current = nil
    samples.reset()
    publishedDigest = nil
    pending = nil
    snapshots.removeAll()
  }

  func stop() {
    pageCheck?.cancel()
    pageCheck = nil
    requestedPage = nil
    oldDocument = nil
    timer?.invalidate()
    timer = nil
    scope = ""
    switching = false
    detach()
  }
}
