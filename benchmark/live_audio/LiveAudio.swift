import AppKit
import Carbon
import Network

private let state = Bundle.main.bundleURL.deletingLastPathComponent().deletingLastPathComponent()
  .appendingPathComponent("var/live-audio")

// Only the separate Live build links this overload of the app's composition root.
extension Companion {
  convenience init() {
    let args = Array(CommandLine.arguments.dropFirst())
    #if BROWSER_CHECK
      guard args.count == 3, args.first == "--browser-check",
        args[1].hasPrefix("/private/tmp/doppio-browser-"),
        let pid = pid_t(args[2]), pid > 0
      else { exit(1) }
      BrowserCheck.run(args[1], pid)
    #endif
    #if SCENE_CHECK
      if args == ["--scene-check"] { SceneCheck.run() }
    #endif
    if args == ["--window-check"] {
      WindowCheck.run(state.appendingPathComponent("window-check.json"))
    }
    if args == ["--folder-check"] {
      FolderCheck.run(state.appendingPathComponent("folder-check.json"))
    }
    if args == ["--pointer-check"] || args == ["--pointer-check-ui"] {
      PointerCheck.run(
        state.appendingPathComponent("pointer-check.json"),
        interactive: args == ["--pointer-check-ui"])
    }
    if args.count == 3, args.first == "--pointer-writer", let window = CGWindowID(args[1]) {
      PointerCheck.send(to: window, slow: args[2] == "slow")
    }
    var environment = ProcessInfo.processInfo.environment
    environment["DOPPIO_CONFIG"] = state.appendingPathComponent("credentials.yaml").path
    var last: DesktopAccess?
    let report = environment["DOPPIO_LIVE_DIAGNOSTICS"] == "1"
    self.init(
      readDesktopAccess: {
        let access = DesktopAccess.current()
        if report && access != last {
          let flags = ["accessibility": access.accessibility, "screen": access.screenRecording]
          if let data = try? JSONEncoder().encode(flags) {
            try? data.write(
              to: state.appendingPathComponent("desktop-access.json"), options: .atomic)
          }
          last = access
        }
        return access
      }, audio: LiveAudio(), bridge: Bridge(environment: environment))
    if args == ["--remote-standby"] {
      // A one-shot, explicitly requested LAN activation. Do not open the
      // Mac microphone, type into the login screen, or re-arm after a stop.
      Task { @MainActor [weak self] in
        for _ in 0..<1800 {
          guard let self else { return }
          if self.mic || self.busy || !self.draft.isEmpty { return }
          if self.ready && !self.automaticStartPending && DesktopAccess.current().complete
            && !IsSecureEventInputEnabled()
            && ((CGSessionCopyCurrentDictionary() as? [String: Any])?["CGSSessionScreenIsLocked"]
              as? Bool) != true
            && FileManager.default.fileExists(
              atPath: state.appendingPathComponent("native.sock").path)
          {
            self.toggleMic()
            return
          }
          try? await Task.sleep(for: .seconds(1))
        }
      }
    }
    if report {
      let writer = ObservationLog()
      onObservationTiming = { writer.record($0) }
    }
  }
}

/// The optional Live build keeps a bounded local trace off the input thread.
private final class ObservationLog: @unchecked Sendable {
  private let queue = DispatchQueue(label: "dev.doppio.liveaudio.observations")
  private let available = DispatchSemaphore(value: 64)
  private let file = state.appendingPathComponent("observations.jsonl")

  func record(_ timing: ObservationTiming) {
    guard available.wait(timeout: .now()) == .success else { return }
    queue.async { [self] in
      defer { available.signal() }
      guard var bytes = try? JSONEncoder().encode(timing) else { return }
      bytes.append(10)
      let fd = open(file.path, O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW | O_NONBLOCK, 0o600)
      guard fd >= 0 else { return }
      defer { close(fd) }
      var info = stat()
      guard fstat(fd, &info) == 0, info.st_mode & S_IFMT == S_IFREG, info.st_nlink == 1,
        info.st_uid == getuid()
      else { return }
      if info.st_size > 8 * 1024 * 1024 && ftruncate(fd, 0) != 0 { return }
      _ = bytes.withUnsafeBytes { Darwin.write(fd, $0.baseAddress, $0.count) }
    }
  }
}

/// A single connection belongs to one local microphone activation.
/// No capture device is opened on the Mac. The browser requests its own permission.
final class LiveAudio: Audio {
  private var link: NWConnection?
  private var pairing: NSPanel?
  private var pending = 0
  private let socket = state.appendingPathComponent("native.sock")
  private var paired = false

  override var hasMicrophone: Bool { true }
  override var microphoneAuthorized: Bool { true }

  override func start(mic: Bool, voice: Bool, send: @escaping (Data) -> Void) throws {
    try super.start(mic: false, voice: voice, send: send)
    guard mic else { return }
    guard FileManager.default.fileExists(atPath: socket.path) else {
      throw Failure("Start benchmark.live_audio first.")
    }
    let code = String(Int.random(in: 10_000_000...99_999_999))
    let connection = NWConnection(to: .unix(path: socket.path), using: .tcp)
    link = connection
    connection.stateUpdateHandler = { [weak self, weak connection] state in
      guard let self, let connection, self.link === connection else { return }
      switch state {
      case .ready:
        self.showCode(code)
        self.write(Data(code.utf8), to: connection)
        self.receive(connection, send: send)
      case .failed, .waiting: self.interrupted()
      default: break
      }
    }
    connection.start(queue: .main)
  }

  private func showCode(_ code: String) {
    let frame = NSRect(x: 0, y: 0, width: 360, height: 112)
    let panel = NSPanel(
      contentRect: frame, styleMask: [.titled, .nonactivatingPanel],
      backing: .buffered, defer: false)
    panel.title = "Doppio Live · 远端麦克风"
    panel.level = .floating
    panel.hidesOnDeactivate = false
    let pin = NSTextField(labelWithString: code)
    pin.font = .monospacedDigitSystemFont(ofSize: 34, weight: .medium)
    pin.alignment = .center
    pin.frame = NSRect(x: 0, y: 55, width: frame.width, height: 44)
    let note = NSTextField(labelWithString: "请在自己的网页输入配对码，90 秒内有效。\n配对后可语音操作此 Mac。点击麦克风取消。")
    note.alignment = .center
    note.frame = NSRect(x: 0, y: 8, width: frame.width, height: 40)
    panel.contentView?.addSubview(pin)
    panel.contentView?.addSubview(note)
    panel.center()
    panel.orderFrontRegardless()
    pairing = panel
  }

  private func receive(_ connection: NWConnection, send: @escaping (Data) -> Void) {
    // 20 ms of 16 kHz mono PCM16. A partial final packet never crosses epochs.
    connection.receive(minimumIncompleteLength: 640, maximumLength: 640) {
      [weak self] data, _, done, error in
      guard let self, self.link === connection else { return }
      guard error == nil, !done, let data, data.count == 640 else {
        self.interrupted()
        return
      }
      self.pairing?.orderOut(nil)
      self.pairing = nil
      self.paired = true
      let power = data.withUnsafeBytes { buffer in
        buffer.bindMemory(to: Int16.self).reduce(0.0) { $0 + Double($1) * Double($1) }
      }
      self.level(min(1, sqrt(power / 320) / 4300))
      send(data)
      if self.link === connection { self.receive(connection, send: send) }
    }
  }

  private func write(_ data: Data, to connection: NWConnection) {
    pending += 1
    connection.send(
      content: data,
      completion: .contentProcessed { [weak self] error in
        guard let self, self.link === connection else { return }
        self.pending -= 1
        if error != nil { self.interrupted() }
      })
  }

  // Only mirror PCM that passed the Mac's turn and confirmation checks.
  private func mirror(_ pcm: Data) {
    guard let link, paired else { return }
    guard pending < 32, pcm.count <= 3840 else {
      interrupted()
      return
    }
    var length = UInt16(pcm.count).bigEndian
    write(Data(bytes: &length, count: 2) + pcm, to: link)
  }

  override func play(_ data: Data) -> Bool {
    guard super.play(data) else { return false }
    mirror(data)
    return true
  }

  override func playback(_ phase: String, stream: Int, serial: Int) {
    super.playback(phase, stream: stream, serial: serial)
    guard let link, paired,
      let code = ["start", "pause", "resume", "discard", "aside"].firstIndex(of: phase)
    else { return }
    guard pending < 32, let id = UInt32(exactly: stream), let order = UInt32(exactly: serial)
    else {
      interrupted()
      return
    }
    var frame = Data([255, 255, 1, UInt8(code)])
    for value in [id, order] {
      withUnsafeBytes(of: value.bigEndian) { frame.append(contentsOf: $0) }
    }
    write(frame, to: link)
  }

  override func silence() {
    super.silence()
    mirror(Data())
  }

  override func stop() {
    link?.cancel()
    link = nil
    paired = false
    pending = 0
    pairing?.orderOut(nil)
    pairing = nil
    super.stop()
    level(0)
  }
}
