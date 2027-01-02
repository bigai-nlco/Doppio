import AppKit
import Carbon
import SwiftUI

/// Transport evidence only. No view identity, pixel data or control labels.
struct ObservationTiming: Encodable, Sendable {
  let epoch: Int
  let turn: Int
  let seq: Int
  let phase: String
  let uptime: TimeInterval
  var capturedAtNS: UInt64? = nil
  var through: Int? = nil
  var scanMS: Int? = nil
  var accepted: Bool? = nil
  var reason: String? = nil
  var elapsedMS: Int? = nil
}

@MainActor final class Companion: ObservableObject {
  @Published var status = "Starting…"
  @Published var reply = ""
  @Published var partial = ""
  @Published private(set) var recentUtterances: [String] = []
  private var lastUtteranceTurn = 0
  private var request: (epoch: Int, turn: Int, text: String)?
  @Published var draft = "" {
    didSet {
      if draft != oldValue {
        if waitingForStart { startupInput = nil }
        refreshDraft?.cancel()
        refreshDraft = nil
      }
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
  private var turnTiming = TurnTiming()
  private var submittedAt: TimeInterval?
  private var reviewAt: TimeInterval?
  private var draftingFor: UUID?
  @Published private var answeringByVoice: String?
  private(set) var chinese = false
  private var approvedAt: TimeInterval?
  private var uptime: TimeInterval { ProcessInfo.processInfo.systemUptime }
  @Published var compact = false
  @Published var pace: String { didSet { defaults.set(pace, forKey: "pace") } }
  @Published var effort: String { didSet { defaults.set(effort, forKey: "effort") } }
  @Published var keepFocus: Bool { didSet { defaults.set(keepFocus, forKey: "keepFocus") } }
  @Published var instructions: String { didSet { defaults.set(instructions, forKey: "guidance") } }
  private var axRead: Task<ControlScan, Never>?
  private var scanSchedule = ControlScan.Schedule()
  var onObservationTiming: ((ObservationTiming) -> Void)?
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
  var pointer: AgentPointer { gate.pointer }
  private var epoch = 0
  private var turn = 0
  private var speechStream = 0
  private var playbackSerial = 0
  private var awaitingDrain = false
  private var playingAside = false
  private var taskPaused = false
  private var lastEsc = 0.0
  private var minutes = 30
  private let activity: ActivityMonitoring
  private var budget: Timer?
  private var hold = false
  private var frameReady = false
  private var annotationWindow: String?
  private var displayedCaptions: [Message] = []
  private var refreshDraft: Task<Void, Never>?
  private var queuedDraft: String? {
    didSet {
      refreshDraft?.cancel()
      refreshDraft = nil
    }
  }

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
    gate.committedRequest = { [weak self] in
      guard let self, let request = self.request, request.epoch == self.epoch,
        request.turn == self.turn
      else { return "" }
      return request.text
    }
    gate.onReview = { [weak self] proposal in
      self?.presentConfirmation(proposal)
    }
    gate.permitted = { [weak self] in
      guard let self, self.active, self.control, self.share, !self.hold, !self.taskPaused,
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
      if receipt.result == "ok" {
        if let start = self.turnTiming.firstAction() {
          self.timing("first_applied_ms", since: start)
        }
        if receipt.info != "Exact selection verified." { self.gate.readback = nil }
      }
      if receipt.result != "ok" && receipt.refusal == nil { self.status = receipt.result }
      if receipt.info.contains("delivery unknown") { self.reply = receipt.info }
    }
    gate.fail = { [weak self] why in self?.pause(why) }
    capture.lost = { [weak self] why in self?.pause(why) }
    capture.preserveTask = { [weak self] frame in
      guard let self, self.taskActive, self.targeting == nil else { return nil }
      self.gate.rebind(from: frame)
      self.clearWindowMarks()
      self.frameReady = false
      self.axRead?.cancel()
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
      if self.queuedDraft != nil { self.queuedDraft = nil }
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
      let accepted = self.bridge.send(snap.message(epoch: self.epoch, image: data), media: true)
      self.onObservationTiming?(
        ObservationTiming(
          epoch: self.epoch, turn: self.turn, seq: snap.seq,
          phase: data.isEmpty ? "heartbeat" : "image", uptime: self.uptime,
          capturedAtNS: data.isEmpty ? nil : snap.capturedAtNS, accepted: accepted))
      if !accepted {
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
      self.pause("Backend offline. Check config and relaunch.")
    }
    audio.audibleBlock = { [weak self] in
      guard let self, self.active, let start = self.turnTiming.firstAudio() else { return }
      self.timing("first_audible_ms", since: start)
    }
    audio.level = { [weak self] value in self?.level = value }
    audio.interrupted = { [weak self] in
      self?.audioInterrupted()
    }
    audio.playbackLevel = { [weak self] value in
      self?.playbackLevel = value
      if value == nil { self?.reportDrain() }
    }
  }

  @discardableResult private func scanControls(
    _ snap: Snapshot, changed: Bool, catchUp: Bool = true
  ) -> Bool {
    guard control, !snap.surface.isDesktop, axRead == nil,
      scanSchedule.start(snap, changed: changed)
    else { return false }
    let ticket = epoch
    let readTurn = turn
    let began = uptime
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
      var accepted = false
      var reason = observation.incomplete ? "scan_unavailable" : "snapshot_retired"
      defer {
        if self.epoch == ticket {
          self.onObservationTiming?(
            ObservationTiming(
              epoch: ticket, turn: readTurn, seq: snap.seq, phase: "scan", uptime: self.uptime,
              through: self.capture.published?.seq, scanMS: Int((self.uptime - began) * 1000),
              accepted: accepted, reason: accepted ? nil : reason))
        }
      }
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
      reason = snap.digest == end.digest ? "binding_changed" : "repaint_filtered"
      guard var message = observation.message(epoch: ticket, from: snap, through: end),
        current || message["service"] == nil && end.digest != snap.digest
      else { return }
      let unchanged = snap.digest == end.digest
      if unchanged, current,
        let start = self.gate.linkArrivalStart(at: observation.page, frame: end)
      {
        self.timing("link_arrived_ms", since: start)
      }
      self.scanSchedule.editor = unchanged && observation.editing ? end.surface : nil
      self.gate.recordTimeline(unchanged ? observation.timeline : nil, frame: end)
      self.capture.recordCaret(
        unchanged ? observation.caret : nil,
        points: unchanged ? observation.fieldPoints : [:], for: end)
      message["scan_start"] = snap.seq
      if let document = observation.document { message["document"] = document }
      reason = "bridge_busy"
      accepted = self.bridge.send(message)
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
    guard event.type != .mouseMoved, !Input.isOwn(event.cgEvent) else { return }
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
    if !local && active {
      gate.pointer.reset()
      gate.forgetInsertion()
      let escape = event.type == .keyDown && event.keyCode == 53
      if !escape && !IsSecureEventInputEnabled() && annotationWindow == nil,
        taskActive || (capture.current?.foreground == false && !proactive),
        let target = presenting ?? capture.taskSurface, let front = Surface.front()
      {
        let recipient = event.cgEvent.flatMap {
          pid_t(exactly: $0.getIntegerValueField(.eventTargetUnixProcessID))
        }
        if SharedActivity.elsewhere(
          target: target, front: front, recipient: recipient,
          point: event.type == .keyDown ? nil : event.cgEvent?.location,
          windows: WindowDirectory.list())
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
    turnTiming = TurnTiming()
    submittedAt = nil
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

  private func reportPlayback(_ phase: String) {
    guard active, playbackSerial > 0 else { return }
    bridge.send(
      ClientMessage.playbackReport(
        epoch: epoch, turn: turn, stream: speechStream, serial: playbackSerial, phase: phase,
        samples: audio.renderedSamples))
  }

  private func reportDrain() {
    if awaitingDrain && !audio.playbackPending {
      awaitingDrain = false
      reportPlayback("drained")
    }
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
      status =
        IsSecureEventInputEnabled()
        ? "Protected input is active. Leave the secure field to start."
        : "The foreground app or desktop is unavailable. Check sharing permissions."
      return
    }
    epoch += 1
    gate.forgetFiles()
    gate.createdFolder = nil
    taskPaused = false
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
        apps: Adapters.availableApps, launchables: control ? Adapters.refreshApplications() : []))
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

  private func scheduleDeadline(_ session: Int) {
    budget = Timer.scheduledTimer(withTimeInterval: Double(minutes * 60), repeats: false) {
      [weak self] _ in
      Task { @MainActor in
        guard let self, self.active, self.epoch == session else { return }
        self.pause("Session time limit", stop: true)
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
    if share && !capture.canSubmit() {
      guard let original = capture.current?.surface, refreshDraft == nil else { return }
      let reference = WindowDirectory.reference(original)
      let start = uptime
      refreshDraft = Task { [weak self] in
        while let self, self.active, !Task.isCancelled {
          if self.capture.ready, let fresh = self.capture.current?.surface, self.capture.canSubmit()
          {
            guard reference == WindowDirectory.reference(fresh) else { break }
            self.refreshDraft = nil
            self.submittedAt = start
            self.submit()
            return
          }
          if self.uptime - start >= 0.8 { break }
          do { try await Task.sleep(for: .milliseconds(40)) } catch { return }
        }
        guard let self, self.active, !Task.isCancelled else { return }
        self.refreshDraft = nil
        self.reply =
          Confirmation.chinese(self.draft)
          ? "原窗口已切换，我保留了指令，没有在其他窗口操作。"
          : "The original window changed. I kept the draft and left other windows untouched."
      }
      return
    }
    gate.revoke(keepLease: true)
    audio.silence()
    hold = true
    chinese = Confirmation.chinese(draft)
    turnTiming = TurnTiming()
    submittedAt = submittedAt ?? uptime
    request = (epoch, turn + 1, draft)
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
    turnTiming = TurnTiming()
    submittedAt = nil
    if automaticStartPending {
      pause()
      return
    }
    if waitingForStart {
      startupInput = nil
      return
    }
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
    if proposal != nil { turnTiming = TurnTiming() }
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
    turnTiming = TurnTiming()
    submittedAt = nil
    // Revoke locally first. No IPC or model acknowledgement on this path.
    automaticStartPending = false
    startupInput = nil
    awaitingTakeover = nil
    approvedAt = nil
    committedAt = nil
    active = false
    request = nil
    independentAudio = false
    paused = !stop
    performing = false
    queuedDraft = nil
    compact = false
    epoch += 1
    gate.forgetFiles()
    cancelTargeting()
    gate.revoke()
    hold = false
    budget?.invalidate()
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

  private func presentAllowed(_ msg: Message) -> Bool {
    msg["present"] as? Bool == false || (control && activity.available)
  }

  private func targetWindow(_ msg: Message) {
    guard let id = msg["id"] as? String else { return }
    let began = uptime
    let sourceSeq = msg["seq"] as? Int ?? 0
    let sourceEpoch = epoch
    let sourceTurn = turn
    func record(_ phase: String, reason: String? = nil, accepted: Bool? = nil) {
      self.onObservationTiming?(
        ObservationTiming(
          epoch: sourceEpoch, turn: sourceTurn, seq: sourceSeq,
          phase: phase, uptime: self.uptime, accepted: accepted, reason: reason,
          elapsedMS: Int((self.uptime - began) * 1000)))
    }
    record("window_received")
    func acknowledge(_ result: String, _ reason: String = "") {
      record("window_receipt", reason: reason.isEmpty ? nil : reason, accepted: result == "ok")
      bridge.send(
        InputReceipt(id: id, result: result, info: reason, postedAtNS: nil).message(epoch: epoch))
    }
    guard targeting == nil, review == nil, !gate.takeover,
      let key = msg["key"] as? String, let present = msg["present"] as? Bool,
      presentAllowed(msg),
      let seq = msg["seq"] as? Int, let origin = capture.snapshots[seq],
      origin.surface.identity == msg["window"] as? String, uptime - origin.time <= 2
    else {
      acknowledge("Window changed", presentAllowed(msg) ? "origin_stale" : "permission")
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
              acknowledge("User active", "operator_busy")
              return
            }
            try await Task.sleep(for: .milliseconds(40))
          }
          waitingToPresent = false
        }
        try await capture.select(
          key: key, present: present, from: origin, stage: { record("window_" + $0.rawValue) }
        ) {
          self.active && self.epoch == session && self.turn == request && !self.hold
            && self.awaitingTakeover == nil && !Task.isCancelled && (!present || self.mayPresent)
        }
        if !Task.isCancelled {
          frameReady = false
          scope = ""
          acknowledge("ok")
        }
      } catch {
        if !Task.isCancelled {
          acknowledge("Window changed", (error as? WindowIssue)?.rawValue ?? "revoked")
        }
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
      automaticStartPending = false
      awaitingService = false
      startupInput = nil
      status = msg["message"] as? String ?? "Error"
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
      turn = version
      taskPaused = false
      playbackSerial = 0
      awaitingDrain = false
      playingAside = false
      speechStream = 0
      if request?.turn != turn { request = nil }
      turnTiming = TurnTiming(from: request == nil ? nil : submittedAt)
      submittedAt = nil
      latency = ""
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
      pause(msg["message"] as? String ?? "Paused")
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
      switch msg["playback"] as? String {
      case "hold":
        audio.setPlaybackHeld(true)
      case "resume":
        audio.setPlaybackHeld(false)
      case "discard":
        turnTiming = TurnTiming()
        audio.silence()
      default:
        if status == "Thinking…", let commit = committedAt,
          let elapsed = msg["voice_elapsed_ms"] as? Int
        {
          turnTiming = TurnTiming(from: commit - Double(elapsed) / 1000)
        }
      }
    case .confirmationOnset:
      guard mic && listening, let review, review.id == msg["id"] as? String else { return }
      answeringByVoice = review.id
    case .playback:
      guard let phase = msg["phase"] as? String,
        let stream = msg["stream"] as? Int, let serial = msg["serial"] as? Int,
        serial > playbackSerial, stream >= speechStream,
        stream == speechStream || phase == "start" || speechStream == 0
      else { return }
      playbackSerial = serial
      speechStream = stream
      if phase == "task_pause" || phase == "task_resume" {
        taskPaused = phase == "task_pause"
        status = taskPaused ? "Task paused" : "Thinking…"
        return
      }
      if phase == "resume" { answeringByVoice = nil }
      if phase == "start" || phase == "discard" {
        awaitingDrain = false
        playingAside = false
      }
      if phase == "aside" { playingAside = true }
      if phase == "resume" { playingAside = false }
      audio.playback(phase, stream: stream, serial: serial)
      if phase == "pause" || phase == "resume" { reportPlayback(phase) }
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
      turnTiming = TurnTiming(from: committedAt)
      if let text = msg["text"] as? String {
        chinese = Confirmation.chinese(text)
        request = (epoch, turn, text)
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
    case .reply:
      reply = msg["text"] as? String ?? ""
      gate.readback = nil
      if let window = msg["read_window"] as? String, let frame = capture.current,
        frame.foreground, frame.surface.identity == window, reply.unicodeScalars.count <= 120
      {
        gate.readback = ExactText.Readback(window: window, text: reply, expires: uptime + 60)
      }
    case .question:
      compact = false
      status = "Waiting for your answer"
    case .error:
      turnTiming = TurnTiming()
      compact = false
      performing = false
      status = msg["message"] as? String ?? "Error"
      busy = false
    case .metric:
      if let ms = msg["ms"] as? Double {
        switch msg["name"] as? String {
        case "first_applied_ms": latency = "First action receipt \(Int(ms)) ms"
        case "first_audible_ms" where latency.isEmpty: latency = "First audio \(Int(ms)) ms"
        default: break
        }
      }
    case .pcm:
      guard msg["confirmation"] as? String == review?.id, answeringByVoice == nil else { return }
      if voice, let raw = msg["pcm"] as? String, let data = Data(base64Encoded: raw) {
        play(data)
      }
    case .overlay:
      presentOverlay(msg)
    case .targetWindow: targetWindow(msg)
    case .action:
      compact = false
      performing = true
      gate.propose(msg)
    case .pcmEnd:
      if !playingAside {
        awaitingDrain = true
        reportDrain()
      }
    case .ready, .fatal, .frameAck, .invalidate, .micError, .pause:
      break  // Handled before the active-turn check.
    }
  }
}
