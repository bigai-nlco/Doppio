import AppKit
import Carbon
import SwiftUI

/// Session-only, never derived from a task title or a model response.
struct TaskRequests {
  private var instructions: [Int: String] = [:]
  private var priorInstructions: [Int: [String]] = [:]
  private var running: (id: Int, turn: Int, submission: String)?
  private var queued: Set<Int> = []
  private var pausedAdmissionTurn: Int?
  private var clarification: (turn: Int, text: String)?
  private var routing: (turn: Int, text: String)?
  private var resumed: (id: Int, turn: Int, submission: String)?

  mutating func suspend() {
    running = nil
    resumed = nil
    pausedAdmissionTurn = nil
    clarification = nil
    routing = nil
  }

  mutating func advanceAside(from turn: Int, to next: Int) {
    guard next > turn, next == turn + 1, resumed?.turn == turn else {
      resumed = nil
      return
    }
    resumed?.turn = next
  }

  mutating func update(
    _ rows: [TaskRow], previous: [TaskRow], turn: Int, submitted: String?, revised: Int? = nil,
    resumedID: Int? = nil, queuedSpan: TaskSpan? = nil,
    started: TaskSpan? = nil, amendment: TaskSpan? = nil, clarifying: Bool = false
  ) {
    let previousRouting = routing
    routing = nil
    let live = rows.filter(\.liveRequest)
    instructions = instructions.filter { id, _ in live.contains { $0.id == id } }
    priorInstructions = priorInstructions.filter { instructions[$0.key] != nil }
    let running = live.filter { $0.status == .running }
    self.running = nil
    if running.count == 1, let row = running.first, let submitted, !submitted.isEmpty {
      self.running = (row.id, turn, submitted)
    }
    let pending = queued
    queued = queued.filter { id in live.contains { $0.id == id && $0.status == .paused } }
    if clarifying {
      clarification = submitted.map { (turn, $0) }
    }
    if let revised {
      queued.remove(revised)
      // A clarification answer chooses the row. It never supplies the correction.
      let correction: String?
      if let span = amendment {
        correction = span.id == revised ? clause(span, turn: turn, submitted: submitted) : nil
      } else {
        correction = submitted
      }
      resumed = nil
      let previousText = instructions.removeValue(forKey: revised)
      guard live.contains(where: { $0.id == revised }),
        previous.contains(where: { $0.id == revised && $0.liveRequest }), let submitted = correction
      else {
        priorInstructions[revised] = nil
        return
      }
      let parts = submitted.split(maxSplits: 1, whereSeparator: { $0.isWhitespace })
      if parts.first == "/revise", parts.count == 2 {
        instructions[revised] = String(parts[1])
      } else if let first = parts.first, !first.hasPrefix("/") {
        instructions[revised] = submitted
      }
      if instructions[revised] == nil {
        priorInstructions[revised] = nil
      } else if let previousText {
        // The service accepts at most eight amendments per task.
        priorInstructions[revised] = Array(((priorInstructions[revised] ?? []) + [previousText]).suffix(8))
      }
      return
    }
    guard let submitted else {
      resumed = nil
      return
    }
    let command = submitted.trimmingCharacters(in: .whitespacesAndNewlines)
      .split(maxSplits: 1, whereSeparator: { $0.isWhitespace })
    let added = rows.filter { row in !previous.contains { $0.id == row.id } }
    if let span = started {
      // A missing or invalid original submission must not fall back to the answer.
      resumed = (span.id, turn, submitted)
      instructions[span.id] = nil
      priorInstructions[span.id] = nil
      guard added.count == 1, let row = added.first, row.id == span.id,
        row.liveRequest, row.status == .running, !submitted.hasPrefix("/"),
        let text = clause(span, turn: turn, submitted: submitted),
        let first = text.split(whereSeparator: { $0.isWhitespace }).first, !first.hasPrefix("/")
      else { return }
      instructions[row.id] = text
      return
    }
    if let span = queuedSpan {
      guard added.count == 1, let row = added.first, row.id == span.id,
        row.liveRequest, row.status == .paused, !submitted.hasPrefix("/"),
        let text = clause(span, turn: turn, submitted: submitted),
        !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
      else { return }
      instructions[row.id] = text
      queued.insert(row.id)
      return
    }
    // Invalidation publishes a snapshot before routing admits the typed request.
    // Only the immediately following pause or insertion can create it already paused.
    if running.isEmpty, added.isEmpty, let first = command.first, !first.hasPrefix("/") {
      routing = (turn, submitted)
    }
    let preserving =
      (command.first == "/pause" && command.count == 1)
      || (command.first == "/new" && command.count == 2)
    if command.first == "/queue" || (preserving && previousRouting != nil && running.isEmpty) {
      resumed = nil
      guard !added.isEmpty, pausedAdmissionTurn != turn else { return }
      pausedAdmissionTurn = turn
      guard running.isEmpty, added.count == 1, let row = added.first,
        row.liveRequest, row.status == .paused, row.resumable, row.parent == nil,
        !row.handoff, row.steps == 0, row.proposals == 0, row.receipt == .none, row.progress.isEmpty
      else { return }
      if command.first == "/queue", command.count == 2 {
        queued.insert(row.id)
        instructions[row.id] = String(command[1])
      } else if preserving, let previousRouting, previousRouting.turn == turn - 1 {
        instructions[row.id] = previousRouting.text
      }
      return
    }
    guard running.count == 1, let row = running.first else {
      resumed = nil
      return
    }
    let prior = previous.first { $0.id == row.id }
    if let active = resumed, active.turn == turn, active.id == row.id,
      active.submission.utf8.elementsEqual(submitted.utf8),
      resumedID == nil || resumedID == row.id
    {
      return
    }
    let viaNext = command.first == "/next"
    let viaResume = command.first == "/resume"
    if viaNext || viaResume || resumedID != nil {
      let explicitID = viaResume && command.count == 2 && command[1] == String(row.id)
      let natural = command.first.map { !$0.hasPrefix("/") } == true
      let amendment = (command.first == "/detail" || command.first == "/revise") && command.count == 2
      let continuing = resumedID == row.id && (natural || amendment)
      let identified = continuing || (resumedID == row.id && viaResume && command.count == 1)
      // Waiting for an answer and amending ongoing work do not require a pause.
      let ongoing = continuing && (prior?.status == .waiting || prior?.status == .running)
      // An automatic return can follow an explicit child resume in the same turn.
      // Require the service-selected parent and a newly completed child, even for /new.
      let returning = resumedID == row.id && rows.contains { child in
        child.parent == row.id && child.status == .finished
          && previous.contains { $0.id == child.id && $0.parent == row.id && $0.liveRequest }
      }
      guard resumed?.turn != turn || returning, prior?.liveRequest == true,
        prior?.resumable == true || ongoing,
        resumedID == nil || resumedID == row.id,
        returning || explicitID || identified || (viaNext && command.count == 1 && pending.contains(row.id))
      else {
        resumed = nil
        return
      }
      resumed = (row.id, turn, submitted)
      return
    }
    resumed = nil
    guard prior == nil, !submitted.isEmpty else { return }
    if command.first == "/new", command.count == 2 {
      instructions[row.id] = String(command[1])
    } else if !submitted.hasPrefix("/") {
      instructions[row.id] = submitted
    }
  }

  private func clause(_ span: TaskSpan, turn: Int, submitted: String?) -> String? {
    guard let submitted else { return nil }
    if span.turn == turn { return span.text(in: submitted) }
    guard let clarification, span.turn == clarification.turn, span.turn < turn else { return nil }
    return span.text(in: clarification.text)
  }

  func resolve(
    _ submitted: String, turn: Int, literalTask: Int? = nil, literal: String? = nil
  ) -> String {
    if let literalTask {
      guard let running, running.id == literalTask, running.turn == turn,
        running.submission.utf8.elementsEqual(submitted.utf8), let literal, !literal.isEmpty
      else { return "" }
      let command = submitted.split(whereSeparator: { $0.isWhitespace }).first
      if command == "/resume" || command == "/next" || command == "/new" {
        guard resumed?.id == literalTask, resumed?.turn == turn else { return "" }
      }
      return priorInstructions[literalTask]?.last {
        $0.range(of: literal, options: .literal) != nil
      } ?? ""
    }
    if let resumed, resumed.turn == turn, resumed.submission.utf8.elementsEqual(submitted.utf8) {
      return instructions[resumed.id] ?? ""
    }
    let first = submitted.split(whereSeparator: { $0.isWhitespace }).first
    return first == "/resume" || first == "/next" ? "" : submitted
  }
}

@MainActor final class Companion: ObservableObject {
  @Published var status = "Starting…"
  @Published var reply = ""
  @Published private(set) var taskRows: [TaskRow] = []
  let taskNotes: TaskNotes
  private var taskRequests = TaskRequests()
  @Published private(set) var automaticReturn = false
  @Published var partial = ""
  @Published private(set) var recentUtterances: [String] = []
  private var lastUtteranceTurn = 0
  private var request: (epoch: Int, turn: Int, text: String)?
  private var submitted: (epoch: Int, turn: Int, text: String)?
  private var aside = false
  var committedText: String {
    guard let request, request.epoch == epoch, request.turn == turn else { return "" }
    return request.text
  }
  @Published var draft = "" {
    didSet {
      if draft != oldValue && waitingForStart { startupInput = nil }
      if draft.isEmpty {
        draftingFor = nil
      } else if oldValue.isEmpty {
        draftingFor = review?.token
      }
    }
  }
  @Published var active = false
  @Published var listening = false
  @Published var mic = false {
    didSet { if !mic { clearSpeechReadout() } }
  }
  @Published var voice: Bool {
    didSet { defaults.set(voice, forKey: "speakReplies") }
  }
  var share: Bool { active }
  @Published var routineActions: Bool {
    didSet { defaults.set(routineActions, forKey: "routineActions") }
  }
  var control: Bool { active && routineActions }
  @Published var assisted = false
  @Published var proactive = false
  @Published var automaticScroll = false
  @Published private(set) var independentAudio = false
  private var takeoverSerial = 0
  private var awaitingTakeover: Int?
  private var committedAt: TimeInterval?
  private var reviewAt: TimeInterval?
  private var draftingFor: UUID?
  @Published private var answeringByVoice: String?
  private var chinese = false
  private var approvedAt: TimeInterval?
  private var uptime: TimeInterval { ProcessInfo.processInfo.systemUptime }
  @Published var compact = false
  @Published var pace: String { didSet { defaults.set(pace, forKey: "pace") } }
  @Published var effort: String { didSet { defaults.set(effort, forKey: "effort") } }
  @Published var keepFocus: Bool { didSet { defaults.set(keepFocus, forKey: "keepFocus") } }
  @Published var instructions: String { didSet { defaults.set(instructions, forKey: "guidance") } }
  private var axRead: Task<ControlScan, Never>?
  private var scanSchedule = ControlScan.Schedule()
  @Published var busy = false
  @Published var ready = false
  private enum StartupInput { case submit, microphone }
  @Published private var startupInput: StartupInput?
  private(set) var awaitingService = true
  @Published private(set) var automaticStartPending = false
  private var mutedTurn: Int?
  var waitingForStart: Bool { startupInput != nil }
  // Include pending launches and microphone authorization so Pause can cancel them.
  var canPause: Bool { active || automaticStartPending || waitingForStart || mic }
  @Published var level = 0.0
  @Published private(set) var playbackLevel: Double?
  @Published private(set) var performing = false
  @Published private(set) var paused = false
  @Published var avatars: AvatarLibrary
  var avatarState: AvatarState {
    if !active { return paused ? .paused : .idle }
    if review != nil { return .review }
    if playbackLevel != nil { return .speaking }
    if performing { return .working }
    if busy && status != "Listening…" { return .thinking }
    return listening ? .listening : .idle
  }
  var avatarEnergy: Double { playbackLevel ?? (listening ? level : 0) }
  @Published private(set) var review: Review?
  var confirmation: Confirmation? {
    review?.approval.map { Confirmation($0, chinese: chinese) }
  }
  @Published var endpoints: [String: String] = [:]
  @Published var missing: [String] = []
  @Published var latency = ""
  @Published var scope = ""
  @Published private(set) var overlayDescription = ""
  var draw: ([Message], CGRect?) -> Void = { _, _ in }
  var toggle: () -> Void = {}
  var releaseCommandFocus: () -> Bool = { true }
  var uncover: ([CGPoint]) -> Void = { _ in }
  var openSettings: (SettingsTab) -> Void = { _ in }
  var closeSettings: () -> Void = {}
  var openPermissions: (() -> Void)?
  @Published private(set) var desktopAccess = DesktopAccess(
    accessibility: false, screenRecording: false)
  private let readDesktopAccess: () -> DesktopAccess
  private var showingMissingAccess = false
  private let defaults: UserDefaults
  private(set) var bridge: Bridge
  private let audio: Audio
  private let capture: Capture
  private var targeting: Task<Void, Never>?
  private var presenting: Surface?
  private var sharedActivity = SharedActivity()
  @Published private(set) var waitingToPresent = false
  private lazy var gate = Gate(capture)
  private var epoch = 0
  private var turn = 0
  private var lastEsc = 0.0
  private var minutes = 30
  private let activity: ActivityMonitoring
  private var budget: Timer?
  private var requestDeadline: TimeInterval?
  private var hold = false
  private var frameReady = false
  private var annotationWindow: String?
  private var displayedCaptions: [Message] = []
  private var queuedDraft: String?

  init(
    defaults: UserDefaults = .standard,
    readDesktopAccess: @escaping () -> DesktopAccess = DesktopAccess.current,
    capture: Capture = Capture(), activity: ActivityMonitoring? = nil, audio: Audio = Audio(),
    bridge: Bridge = Bridge()
  ) {
    self.bridge = bridge
    self.audio = audio
    self.capture = capture
    self.activity = activity ?? ActivityMonitor()
    self.defaults = defaults
    taskNotes = TaskNotes(defaults: defaults)
    self.readDesktopAccess = readDesktopAccess
    voice = defaults.object(forKey: "speakReplies") as? Bool ?? true
    routineActions = defaults.object(forKey: "routineActions") as? Bool ?? true
    pace = defaults.string(forKey: "pace") ?? "normal"
    effort = defaults.string(forKey: "effort") ?? "default"
    keepFocus = defaults.bool(forKey: "keepFocus")
    instructions = defaults.string(forKey: "guidance") ?? ""
    avatars = AvatarLibrary(defaults: defaults)
  }

  /// Only macOS can satisfy this gate. Refreshing grants never starts a session.
  @discardableResult
  func checkDesktopAccess() -> Bool {
    let access = readDesktopAccess()
    if access != desktopAccess { desktopAccess = access }
    guard access.complete else {
      automaticStartPending = false
      if waitingForStart { startupInput = nil }
      if active { pause("Paused for desktop permissions") }
      // Invalidate a pending microphone authorization even before a session exists.
      if mic { mic = false }
      activity.stop()
      if !showingMissingAccess, let openPermissions {
        showingMissingAccess = true
        openPermissions()
      }
      return false
    }
    showingMissingAccess = false
    return true
  }

  // Wire revocation and capture callbacks independently of starting hardware
  // or the service. A stalled capture must be stoppable without provider I/O.
  func bindSession() {
    gate.committedRequest = { [weak self] in self?.committedText ?? "" }
    gate.literalRequest = { [weak self] submitted, literalTask, literal in
      guard let self else { return "" }
      return self.taskRequests.resolve(
        submitted, turn: self.turn, literalTask: literalTask, literal: literal)
    }
    gate.onReview = { [weak self] proposal in
      self?.presentConfirmation(proposal)
    }
    gate.permitted = { [weak self] in
      guard let self, self.active, self.control, self.share, !self.hold,
        self.awaitingTakeover == nil
      else { return false }
      return self.activity.available
    }
    gate.automaticScroll = { [weak self] in self?.automaticScroll == true }
    gate.uncover = { [weak self] points in self?.uncover(points) }
    gate.assisted = { [weak self] in self?.assisted == true }
    gate.onReceipt = { [weak self] receipt in
      guard let self else { return }
      if let start = self.approvedAt { self.timing("approved_ms", since: start) }
      self.approvedAt = nil
      self.bridge.send(receipt.message(epoch: self.epoch))
      if receipt.result != "ok" && receipt.refusal == nil { self.status = receipt.result }
      if receipt.info.contains("delivery unknown") { self.reply = receipt.info }
    }
    gate.fail = { [weak self] why in self?.pause(why) }
    capture.lost = { [weak self] why in self?.pause(why) }
    capture.preserveTask = { [weak self] frame in
      guard let self, self.taskActive, self.targeting == nil else { return nil }
      self.axRead?.cancel()
      self.gate.rebind(from: frame)
      self.clearWindowMarks()
      self.frameReady = false
      self.scanSchedule = ControlScan.Schedule()
      return self.turn
    }
    capture.willChange = { [weak self] target in
      guard let self, self.active, self.share else { return }
      self.cancelTargeting()
      self.gate.revoke()
      self.annotationWindow = nil
      self.display(self.displayedCaptions, target.cocoa)
      self.scope = ""
      self.frameReady = false
      self.queuedDraft = nil
      self.bridge.send(ClientMessage.viewChanged(epoch: self.epoch))
    }
    capture.publish = { [weak self] snap, data in
      guard let self, self.active, self.share else { return }
      self.gate.observeFocus(snap)
      if let window = self.annotationWindow, window != snap.surface.identity {
        self.annotationWindow = nil
        self.display(self.displayedCaptions, snap.surface.cocoa)
      }
      self.frameReady = true
      if let draft = self.queuedDraft {
        let session = self.epoch
        self.queuedDraft = nil
        DispatchQueue.main.async {
          if self.active && self.epoch == session && self.draft == draft { self.submit() }
        }
      }
      self.scanControls(snap, changed: !data.isEmpty)
      let scope = snap.badge
      if self.scope != scope { self.scope = scope }
      if !self.bridge.send(snap.message(epoch: self.epoch, image: data), media: true) {
        self.pause("Sensor backpressure")
      }
    }
    bridge.onMessage = { [weak self, weak bridge] message in
      guard let self, self.bridge === bridge else { return }
      self.receive(message)
    }
    bridge.onExit = { [weak self, weak bridge] in
      guard let self, self.bridge === bridge else { return }
      self.awaitingService = false
      self.ready = false
      self.pause("Backend offline. Check config and relaunch.", stop: true)
    }
    audio.level = { [weak self] value in self?.level = value }
    audio.interrupted = { [weak self] in
      self?.audioInterrupted()
    }
    audio.playbackLevel = { [weak self] value in self?.playbackLevel = value }
  }

  @discardableResult private func scanControls(
    _ snap: Snapshot, changed: Bool, catchUp: Bool = true
  ) -> Bool {
    guard control, !snap.surface.isDesktop, axRead == nil,
      scanSchedule.start(snap, changed: changed)
    else { return false }
    let ticket = epoch
    let pixels =
      snap.foreground && capture.current?.digest == snap.digest
        && PremiereWorkspace.accepts(snap.surface.app)
      ? capture.foregroundImage(snap.surface) : nil
    let read = Task.detached(priority: .userInitiated) {
      ControlScan.read(snap, image: pixels)
    }
    axRead = read
    Task {
      let observation = await read.value
      self.axRead = nil
      guard !read.isCancelled, self.active, self.control, self.share, self.epoch == ticket,
        self.capture.snapshots[snap.seq] != nil,
        let end = self.capture.published, self.capture.current?.surface == end.surface,
        self.capture.current?.foreground == end.foreground
      else { return }
      let current = self.capture.current?.digest == end.digest
      // A paint published during the read could not schedule its own scan.
      // Skip the partial inventory and coalesce at most once onto the latest view.
      if catchUp, current, observation.interruptedEditor(from: snap, through: end) {
        self.scanSchedule.editor = end.surface
        if self.scanControls(end, changed: true, catchUp: false) { return }
      }
      guard let message = observation.message(epoch: ticket, from: snap, through: end),
        current || message["service"] == nil && end.digest != snap.digest
      else { return }
      let unchanged = snap.digest == end.digest
      self.scanSchedule.editor = unchanged && observation.editing ? end.surface : nil
      self.gate.recordTimeline(unchanged ? observation.timeline : nil, frame: end)
      self.capture.recordCaret(
        unchanged ? observation.caret : nil,
        points: unchanged ? observation.fieldPoints : [:], for: end)
      self.bridge.send(message)
    }
    return true
  }

  func connect() {
    bindSession()
    monitor()
    do { try bridge.launch() } catch {
      awaitingService = false
      automaticStartPending = false
      startupInput = nil
      status = "Run make setup in the project folder."
    }
  }

  /// Never carry a task, microphone grant or queued input across a provider change.
  func reloadModels() {
    pause()
    // Keep sharing paused across reload, but the replacement service owns a new task book.
    forgetTaskRequests()
    bridge.stop()
    bridge = bridge.replacement()
    awaitingService = true
    ready = false
    endpoints = [:]
    missing = []
    latency = ""
    connect()
  }

  func monitor() {
    activity.start { [weak self] event, local in
      self?.input(event, local: local)
    }
  }

  /// Only the visible app after initial setup can arm launch. A later permission
  /// refresh, unlock or duplicate ready never re-arms a suspended session.
  func prepareDesktopLaunch() {
    guard awaitingService, !active, !paused, desktopAccess.complete else { return }
    automaticStartPending = true
  }

  func startIfReady() {
    guard automaticStartPending, ready, !active, !paused, !waitingForStart,
      checkDesktopAccess()
    else { return }
    guard !missing.contains("reasoning"), !missing.contains("decision") else {
      automaticStartPending = false
      status = "Set up models"
      return
    }
    // System Settings may still own focus after setup. Wait for the first
    // eligible surface without retaining an instruction or opening audio.
    guard capture.initialSurface() != nil else {
      status = "Waiting for a shareable window…"
      return
    }
    start(closePreferences: false)
  }

  private var taskActive: Bool {
    control && activity.available && awaitingTakeover == nil && !hold
      && request?.epoch == epoch && request?.turn == turn && review == nil && gate.canRebind
  }

  private var mayPresent: Bool {
    sharedActivity.quiet(at: uptime, held: InputEvidence.held)
  }

  private func input(_ event: NSEvent, local: Bool) {
    if event.cgEvent?.getIntegerValueField(.eventSourceUserData) == Input.tag { return }
    if event.type == .keyDown && !event.isARepeat {
      if local && event.modifierFlags.contains(.command) && event.keyCode == 2 && compact
        && event.window is SessionPanel
      {
        toggleMic()
        return
      }
      if event.keyCode == 53 {
        if event.timestamp - lastEsc <= 1 && lastEsc > 0 {
          stop()
          lastEsc = 0
          return
        }
        lastEsc = event.timestamp
      }
      if event.keyCode == 49 && event.modifierFlags.contains(.control) {
        toggle()
        return
      }
    }
    if !local && active && (event.type != .mouseMoved || gate.takeover) {
      if event.type != .mouseMoved { gate.forgetInsertion() }
      let escape = event.type == .keyDown && event.keyCode == 53
      let sharing = taskActive || (capture.current?.foreground == false && !proactive)
      if !escape && !IsSecureEventInputEnabled() && annotationWindow == nil,
        sharing || capture.initialCapture != nil,
        let target = presenting ?? capture.taskSurface ?? capture.initialCapture?.target
      {
        if event.type == .mouseMoved { return }
        let recipient = event.cgEvent.flatMap {
          pid_t(exactly: $0.getIntegerValueField(.eventTargetUnixProcessID))
        }
        let point = event.type == .keyDown ? nil : event.cgEvent?.location
        if sharing, let front = Surface.front(),
          SharedActivity.elsewhere(
            target: target, front: front, recipient: recipient, point: point,
            windows: WindowDirectory.list())
        {
          sharedActivity.note(at: uptime)
          return
        }
        // A macOS sharing alert can receive the click while the task or a
        // different app remains frontmost. It is never in the shareable list.
        if SystemAlert.receivedInput(
          target: target.pid, recipient: recipient, hit: SystemAlert.inputOwner(at: point))
        {
          sharedActivity.note(at: uptime)
          return
        }
      }
      if !proactive && !IsSecureEventInputEnabled()
        && Surface.front(allowDesktop: true) != nil
        && (event.type != .keyDown || event.keyCode != 53)
      {
        if !taskActive && annotationWindow == nil && !busy && targeting == nil && !hold
          && !performing
          && review == nil && !gate.takeover && !audio.playbackPending && reply.isEmpty
          && queuedDraft == nil
        {
          return
        }
        takeControl()
      } else {
        pause("You have control")
      }
    }
  }

  /// Relinquish all desktop input locally, without discarding a spoken correction.
  /// Only the acknowledgement for this barrier may re-enable a later task.
  func takeControl() {
    guard active, awaitingTakeover == nil else { return }
    cancelTargeting()
    clearWindowMarks()
    gate.revoke()
    audio.silence()
    approvedAt = nil
    committedAt = nil
    queuedDraft = nil
    busy = false
    performing = false
    takeoverSerial += 1
    awaitingTakeover = takeoverSerial
    status = listening ? "Listening" : "Ready"
    bridge.send(ClientMessage.takeover(epoch: epoch, serial: takeoverSerial))
  }

  private func timing(_ name: String, since: TimeInterval) {
    bridge.send(
      ClientMessage.timing(epoch: epoch, turn: turn, name: name, ms: (uptime - since) * 1000))
  }

  func changeMode() {
    let reconfigure = active
    let keepMicrophone = mic
    startupInput = nil
    if reconfigure { pause("Updating settings…") }
    if !routineActions {
      assisted = false
      automaticScroll = false
    }
    if reconfigure { start(microphone: keepMicrophone, closePreferences: false) }
  }

  // Launch, menu resume and typed input never inherit a previous microphone choice.
  func start(microphone: Bool = false, closePreferences: Bool = true) {
    automaticStartPending = false
    guard ready, !active, checkDesktopAccess() else { return }
    if missing.contains("reasoning") || missing.contains("decision")
      || (microphone && missing.contains("asr"))
    {
      status = "Add keys in Settings → Models"
      openSettings(.models)
      return
    }
    if routineActions {
      monitor()
      guard activity.available else {
        status = "Input monitor unavailable"
        return
      }
    }
    mic = microphone
    if mic && !audio.hasMicrophone {
      mic = false
      status = "No microphone available. Connect one or use the keyboard."
      return
    }
    if mic && !audio.microphoneAuthorized {
      let attempt = epoch
      audio.requestMicrophoneAccess { [weak self] granted in
        DispatchQueue.main.async {
          guard let self, self.epoch == attempt, self.mic else { return }
          if granted {
            self.start(microphone: true, closePreferences: closePreferences)
          } else {
            self.mic = false
            self.status = "Microphone access is off. Type or open Settings → Permissions."
          }
        }
      }
      return
    }
    guard let front = capture.initialSurface() else {
      mic = false
      status = "Bring a permitted app to the front"
      return
    }
    epoch += 1
    let session = epoch
    turn = 0
    lastUtteranceTurn = 0
    clearSpeechReadout()
    mutedTurn = nil
    awaitingTakeover = nil
    committedAt = nil
    approvedAt = nil
    latency = ""
    active = true
    paused = false
    if closePreferences { closeSettings() }
    status = mic ? "Connecting microphone…" : "Ready"
    hold = false
    frameReady = false
    bridge.send(
      ClientMessage.start(
        epoch: session, mic: mic, voice: voice, control: control, proactive: proactive,
        assisted: assisted, pace: pace, effort: effort, instructions: instructions,
        apps: Adapters.availableApps, saved: taskNotes.saved))
    capture.start(front)
    frameReady = capture.ready
    scheduleDeadline(session)
    // Keyboard sessions need no audio hardware until the first spoken reply.
    // Device negotiation must never block automatic sharing.
    guard mic else { return }
    do {
      try audio.start(mic: mic, voice: voice) { [weak self] pcm in
        guard let self, self.epoch == session, self.active, self.mic else { return }
        if !self.bridge.send(ClientMessage.audio(epoch: session, pcm: pcm), media: true) {
          self.pause("Audio backpressure")
        }
      }
      independentAudio = audio.inputMode == AudioGraph.independent.rawValue
    } catch {
      let reason =
        (error as? Failure)?.message
        ?? "macOS audio unavailable (\((error as NSError).code)). Check both system devices and retry."
      pause(reason)
      return
    }
  }

  private func forgetTaskRequests() {
    budget?.invalidate()
    budget = nil
    requestDeadline = nil
    taskRequests = TaskRequests()
  }

  private func scheduleDeadline(_ session: Int) {
    let now = uptime
    if let requestDeadline, now >= requestDeadline { forgetTaskRequests() }
    let duration = Double(minutes * 60)
    let deadline = now + duration
    requestDeadline = deadline
    budget?.invalidate()
    budget = Timer.scheduledTimer(withTimeInterval: duration, repeats: false) { [weak self] _ in
      Task { @MainActor in
        guard let self, self.requestDeadline == deadline else { return }
        if self.active, self.epoch == session {
          self.pause("Session time limit", stop: true)
        } else if !self.active {
          self.forgetTaskRequests()
        }
      }
    }
  }

  func audioInterrupted() {
    guard active else { return }
    if mic {
      pause("System audio changed. Click the microphone to reconnect.")
    } else {
      // Never replay a partial reply through a newly selected output.
      audio.stop()
      mutedTurn = turn
      status = "Audio interrupted. The reply is available as text."
    }
  }

  private func play(_ data: Data) {
    guard mutedTurn != turn else { return }
    if !mic && !audio.running {
      do { try audio.start(mic: false, voice: true) { _ in } } catch {
        audioInterrupted()
        return
      }
    }
    guard audio.play(data) else {
      audioInterrupted()
      return
    }
    if let start = committedAt {
      timing("playback_ms", since: start)
      committedAt = nil
    }
  }

  // The panel can accept input while the bundled service is still launching.
  // Remember only the user's action. Editing the draft cancels that action.
  private func waitForService(_ input: StartupInput) {
    guard awaitingService, checkDesktopAccess() else { return }
    automaticStartPending = false
    startupInput = input
  }

  enum TaskControl {
    case pause, resume, cancel
  }

  var canChangeReturn: Bool {
    active && !hold && !busy && review == nil && draft.isEmpty && awaitingTakeover == nil
  }

  func changeReturn(_ enabled: Bool) {
    guard canChangeReturn, enabled != automaticReturn else { return }
    draft = enabled ? "/auto on" : "/auto off"
    submit()
  }

  func canManage(_ row: TaskRow) -> Bool {
    active && !hold && review == nil && draft.isEmpty && awaitingTakeover == nil
      && taskRows.contains(row)
      && (!busy || row.status == .running)
  }

  func manage(_ row: TaskRow, _ control: TaskControl) {
    guard canManage(row) else { return }
    switch (control, row.status) {
    case (.pause, .running), (.pause, .waiting): draft = "/pause"
    case (.resume, .paused), (.resume, .review):
      guard row.resumable else { return }
      draft = "/resume \(row.id)"
    case (.cancel, .running), (.cancel, .paused), (.cancel, .waiting), (.cancel, .watching),
      (.cancel, .review):
      draft = "/cancel \(row.id)"
    default: return
    }
    submit()
  }

  func submit() {
    guard !draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
    if active {
      guard checkDesktopAccess() else { return }
    } else {
      guard ready else { return waitForService(.submit) }
      start()
    }
    guard active else { return }
    if let token = draftingFor {
      guard let review, token == review.token, uptime < review.expires else {
        draft = ""
        status = "That question expired. Please give a new instruction."
        return
      }
      if answer(draft, id: review.id, spoken: false) {
        draft = ""
        return
      }
    }
    if !keepFocus && !releaseCommandFocus() { return }
    if review != nil && (!frameReady || !capture.ready || !capture.canSubmit()) {
      gate.revoke()
      audio.silence()
      hold = true
      bridge.send(ClientMessage.cancel(epoch: epoch))
      draftingFor = nil
    }
    if share && (!frameReady || !capture.ready) {
      queuedDraft = draft
      status = "Waiting for first frame…"
      return
    }
    if share {
      guard capture.canSubmit() else {
        status = "Window changed. Send again when the new view is ready."
        return
      }
    }
    gate.revoke(keepLease: true)
    audio.silence()
    hold = true
    chinese = Confirmation.chinese(draft)
    submitted = (epoch, turn + 1, draft)
    bridge.send(ClientMessage.say(epoch: epoch, text: draft))
    draft = ""
    reply = ""
    busy = true
  }

  func toggleMic() {
    guard ready else { return waitForService(.microphone) }
    guard checkDesktopAccess() else { return }
    let wasListening = active && mic
    if active { pause() }
    start(microphone: !wasListening)
  }

  func clearSpeechReadout() {
    partial = ""
    recentUtterances = []
  }

  private func rememberUtterance(_ text: String) {
    guard mic, listening, turn > lastUtteranceTurn else { return }
    let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
    guard !trimmed.isEmpty else { return }
    // Copy short previews so a substring never retains the original input.
    let preview = trimmed.count > 240 ? String(trimmed.prefix(239)) + "…" : trimmed
    recentUtterances = [preview] + recentUtterances.prefix(1)
    lastUtteranceTurn = turn
    partial = ""
  }

  func cancelTask() {
    if automaticStartPending {
      pause()
      return
    }
    if waitingForStart {
      startupInput = nil
      return
    }
    submitted = nil
    queuedDraft = nil
    cancelTargeting()
    performing = false
    busy = false
    gate.revoke()
    audio.silence()
    hold = true
    clearOverlays()
    reply = ""
    clearSpeechReadout()
    compact = false
    status = listening ? "Listening" : "Ready"
    bridge.send(ClientMessage.cancel(epoch: epoch))
  }

  func presentConfirmation(_ proposal: Review?) {
    if let proposal, review?.token == proposal.token { return }
    if let review {
      audio.silence()
      if let start = reviewAt {
        timing(uptime >= review.expires ? "review_expire_ms" : "review_revoke_ms", since: start)
      }
    }
    answeringByVoice = nil
    review = proposal
    reviewAt = proposal == nil ? nil : uptime
    guard let proposal, let confirmation else { return }
    timing("review_open_ms", since: proposal.frame.time)
    compact = false
    reply = ""
    audio.silence()
    bridge.send(
      ClientMessage.confirmation(
        epoch: epoch, turn: turn, id: proposal.id, phase: .ask(confirmation.question)))
  }

  var canApproveReview: Bool {
    guard let review else { return false }
    return active && !hold && awaitingTakeover == nil && draft.isEmpty && answeringByVoice == nil
      && uptime < review.expires
  }

  /// A button can answer only the local question it was rendered for.
  /// Preserve the user's typed correction and never race a voice answer.
  func respond(to token: UUID, approve: Bool) {
    guard let review, review.token == token, let confirmation else { return }
    guard !approve || canApproveReview else { return }
    _ = answer(approve ? confirmation.actionLabel : "Cancel", id: review.id, spoken: false)
  }

  /// Only local review controls, the command editor and a fresh microphone turn call this.
  /// An ordinary reply, caption or partial transcript cannot answer a question.
  private func answer(_ text: String, id: String, spoken: Bool) -> Bool {
    guard let review, review.id == id, let confirmation,
      !hold, awaitingTakeover == nil, uptime < review.expires
    else { return true }
    answeringByVoice = nil
    audio.silence()
    switch spoken ? confirmation.spokenAnswer(text) : confirmation.answer(text) {
    case .cancel:
      if let start = reviewAt { timing("review_cancel_ms", since: start) }
      reviewAt = nil
      cancelTask()
    case .clarify:
      if let start = reviewAt { timing("review_clarify_ms", since: start) }
      let prompt =
        chinese ? "请说明要确认的具体操作，或取消。" : "Please name the action to confirm, or say cancel."
      bridge.send(ClientMessage.confirmation(epoch: epoch, turn: turn, id: id, phase: .close))
      bridge.send(ClientMessage.confirmation(epoch: epoch, turn: turn, id: id, phase: .ask(prompt)))
      status = prompt
    case .redirect:
      if let start = reviewAt { timing("review_redirect_ms", since: start) }
      reviewAt = nil
      if !spoken { return false }
      gate.revoke()
      hold = true
      bridge.send(ClientMessage.confirmation(epoch: epoch, turn: turn, id: id, phase: .redirect))
    case .proceed:
      guard releaseCommandFocus(), self.review?.token == review.token else {
        status = "Finish editing the command before confirming."
        return true
      }
      if let start = reviewAt { timing("review_ms", since: start) }
      reviewAt = nil
      approvedAt = uptime
      status = "Thinking…"
      bridge.send(ClientMessage.confirmation(epoch: epoch, turn: turn, id: id, phase: .close))
      gate.confirm(token: review.token, answer: text)
    }
    return true
  }

  func suspend(_ reason: String = "Paused") {
    automaticStartPending = false
    startupInput = nil
    if active {
      pause(reason)
    } else if mic {
      // Invalidate pending microphone authorization without creating a paused session.
      epoch += 1
      mic = false
    }
  }

  func pause(_ message: String = "Paused", stop: Bool = false) {
    // Revoke locally first. No IPC or model acknowledgement on this path.
    automaticStartPending = false
    startupInput = nil
    awaitingTakeover = nil
    approvedAt = nil
    committedAt = nil
    active = false
    taskRows = []
    if stop {
      forgetTaskRequests()
    } else {
      taskRequests.suspend()
    }
    automaticReturn = false
    request = nil
    submitted = nil
    aside = false
    independentAudio = false
    paused = !stop
    performing = false
    queuedDraft = nil
    compact = false
    epoch += 1
    cancelTargeting()
    gate.revoke()
    hold = false
    audio.stop()
    capture.stop()
    scope = ""
    listening = false
    mic = false
    reply = ""
    busy = false
    clearOverlays()
    status = message
    bridge.send(ClientMessage.end(epoch: epoch, stop: stop))
  }
  func stop() {
    pause("Stopped", stop: true)
  }
  func quit() {
    stop()
    activity.stop()
    bridge.stop()
  }

  private func clearOverlays() {
    annotationWindow = nil
    displayedCaptions.removeAll()
    display([], nil)
  }

  private func clearWindowMarks() {
    annotationWindow = nil
    display(displayedCaptions, capture.current?.surface.cocoa)
  }

  private func cancelTargeting() {
    // Keep the slot occupied until the outstanding native call returns.
    axRead?.cancel()
    targeting?.cancel()
    targeting = nil
    presenting = nil
    waitingToPresent = false
  }

  func continuePresentation() {
    guard waitingToPresent, targeting != nil, taskActive else { return }
    sharedActivity = SharedActivity()
  }

  private func targetWindow(_ msg: Message) {
    guard let id = msg["id"] as? String else { return }
    func acknowledge(_ result: String) {
      bridge.send(
        InputReceipt(id: id, result: result, info: "", postedAtNS: nil).message(epoch: epoch))
    }
    guard targeting == nil, review == nil, !gate.takeover,
      let key = msg["key"] as? String, let present = msg["present"] as? Bool,
      !present || (control && activity.available),
      let seq = msg["seq"] as? Int, let origin = capture.snapshots[seq],
      origin.surface.identity == msg["window"] as? String, uptime - origin.time <= 2
    else {
      acknowledge("Window changed")
      return
    }
    let session = epoch
    let request = turn
    presenting = present ? WindowDirectory.resolve(key) : nil
    clearWindowMarks()
    axRead?.cancel()
    gate.revoke()
    targeting = Task {
      defer {
        if !Task.isCancelled {
          targeting = nil
          presenting = nil
          waitingToPresent = false
        }
      }
      do {
        if present {
          let deadline = uptime + 2
          while !mayPresent {
            try Task.checkCancellation()
            waitingToPresent = true
            if uptime >= deadline {
              acknowledge("User active")
              return
            }
            try await Task.sleep(for: .milliseconds(40))
          }
          waitingToPresent = false
        }
        try await capture.select(key: key, present: present, from: origin) {
          self.active && self.epoch == session && self.turn == request && !self.hold
            && self.awaitingTakeover == nil && !Task.isCancelled && (!present || self.mayPresent)
        }
        if !Task.isCancelled {
          frameReady = false
          scope = ""
          acknowledge("ok")
        }
      } catch {
        if !Task.isCancelled { acknowledge("Window changed") }
      }
    }
  }

  private func display(_ items: [Message], _ rect: CGRect?) {
    let description = OverlayReadout.describe(items)
    if description != overlayDescription { overlayDescription = description }
    draw(items, rect)
  }

  private func presentOverlay(_ msg: Message) {
    let surface = capture.current?.surface
    let items = msg["marks"] as? [Message] ?? []
    displayedCaptions = items.filter {
      CaptionDisplay.owns($0) && $0["shape"] as? String == "label"
    }
    let window = msg["window"] as? String
    let valid = capture.acceptsAnnotation(window: window)
    annotationWindow = valid ? window : nil
    display(valid ? items : displayedCaptions, surface?.cocoa)
  }

  func receive(_ msg: Message) {
    guard let event = ServiceEvent(record: msg) else { return }
    if event == .fatal {
      pause(msg["message"] as? String ?? "Error", stop: true)
      ready = false
      awaitingService = false
      return
    }
    if event == .ready {
      guard awaitingService else { return }
      endpoints = msg["endpoints"] as? [String: String] ?? [:]
      missing = msg["missing"] as? [String] ?? []
      minutes = msg["minutes"] as? Int ?? 30
      awaitingService = false
      ready = true
      if !paused { status = missing.isEmpty ? "Ready when you are" : "Set up models" }
      let input = startupInput
      startupInput = nil
      switch input {
      case .submit: submit()
      case .microphone: toggleMic()
      case nil: startIfReady()
      }
      return
    }
    guard msg["epoch"] as? Int == epoch, active else { return }
    if event == .frameAck {
      capture.ack(msg["seq"] as? Int ?? -1)
      return
    }
    guard let version = msg["turn"] as? Int else { return }
    if event == .invalidate {
      guard version > turn else { return }
      if let serial = awaitingTakeover {
        guard msg["takeover"] as? Int == serial else { return }
        awaitingTakeover = nil
      }
      // A progress question must never become the request used by the input gate.
      aside = msg["aside"] as? Bool == true && msg["takeover"] == nil && version == turn + 1
      if aside, request?.epoch == epoch, request?.turn == turn {
        taskRequests.advanceAside(from: turn, to: version)
        request?.turn = version
      } else if aside {
        request = nil
      } else {
        request = submitted?.turn == version && msg["takeover"] == nil ? submitted : nil
      }
      submitted = nil
      turn = version
      cancelTargeting()
      approvedAt = nil
      committedAt = nil
      performing = false
      hold = false
      gate.revoke(keepLease: true)
      let wasPlaying = playbackLevel != nil
      let start = uptime
      audio.silence()
      if wasPlaying { timing("stop_ms", since: start) }
      busy = false
      partial = ""
      reply = ""
      return
    }
    if event == .micError || event == .pause {
      guard version >= turn else { return }
      pause(msg["message"] as? String ?? "Paused", stop: event == .pause)
      return
    }
    guard version == turn, !hold, awaitingTakeover == nil else { return }
    switch event {
    case .release:
      cancelTargeting()
      gate.revoke()
      performing = false
      busy = false
      status = listening ? "Listening" : "Ready"
    case .listening:
      guard mic else { return }
      listening = true
      status = "Listening"
      compact = draft.isEmpty
    case .status:
      status = msg["message"] as? String ?? ""
      busy = true
    case .confirmationOnset:
      guard mic && listening, let review, review.id == msg["id"] as? String else { return }
      answeringByVoice = review.id
      audio.silence()
    case .idle:
      cancelTargeting()
      request = nil
      answeringByVoice = nil
      busy = false
      performing = false
      if status == "Thinking…" || status == "Listening…" {
        status = listening ? "Listening" : "Ready"
      }
    case .partial:
      if mic && listening { partial = msg["text"] as? String ?? "" }
    case .utterance:
      committedAt = uptime
      if let text = msg["text"] as? String {
        chinese = Confirmation.chinese(text)
        if !aside { request = (epoch, turn, text) }
        rememberUtterance(text)
      }
    case .confirmationText:
      guard let id = msg["id"] as? String, id == answeringByVoice, id == review?.id,
        mic && listening, let text = msg["text"] as? String
      else { return }
      if !draft.isEmpty {
        cancelTask()
        return
      }
      _ = answer(text, id: id, spoken: true)
    case .tasks:
      if let rows = TaskRow.decode(msg) {
        taskRequests.update(
          rows, previous: taskRows, turn: turn,
          submitted: request?.epoch == epoch && request?.turn == turn ? request?.text : nil,
          revised: msg["revised"] as? Int, resumedID: msg["resumed"] as? Int,
          queuedSpan: TaskSpan(msg["queued"]), started: TaskSpan(msg["started"]),
          amendment: TaskSpan(msg["amendment"]),
          clarifying: msg["clarifying"] as? Bool == true)
        taskRows = rows
        automaticReturn = msg["automatic"] as? Bool ?? false
        taskNotes.update(rows)
      }
    case .reply: reply = msg["text"] as? String ?? ""
    case .question:
      compact = false
      status = "Waiting for your answer"
    case .error:
      compact = false
      performing = false
      status = msg["message"] as? String ?? "Error"
      busy = false
    case .metric:
      if msg["name"] as? String == "first_output_ms", let ms = msg["ms"] as? Double {
        latency = "First response \(Int(ms)) ms"
      }
    case .pcm:
      guard msg["confirmation"] as? String == review?.id, answeringByVoice == nil else { return }
      if voice, let raw = msg["pcm"] as? String, let data = Data(base64Encoded: raw) {
        play(data)
      }
    case .overlay: presentOverlay(msg)
    case .targetWindow: targetWindow(msg)
    case .action:
      compact = false
      performing = true
      gate.propose(msg)
    case .pcmEnd:
      // The producer has finished. The device still owns its queued audio.
      break
    case .ready, .fatal, .frameAck, .invalidate, .micError, .pause:
      break  // Handled before the active-turn check.
    }
  }
}
