import AVFoundation
import CoreAudio
import Foundation

/// Core Audio can represent a headset as a pair of endpoints or one duplex
/// device. Device IDs and UIDs are used in memory only and never reported.
struct AudioRoute: Equatable {
  struct Endpoint: Equatable {
    let id: AudioDeviceID
    let transport: UInt32
    var related: Set<AudioDeviceID> = []
    var uid: String = ""
    /// For the local Settings view only. Never sent to the service or metrics.
    var localName: String {
      var address = AudioRoute.property(kAudioObjectPropertyName)
      var name: Unmanaged<CFString>?
      var size = UInt32(MemoryLayout.size(ofValue: name))
      guard AudioObjectGetPropertyData(id, &address, 0, nil, &size, &name) == noErr, let name
      else { return "System default" }
      return name.takeRetainedValue() as String
    }
    var bluetooth: Bool {
      transport == kAudioDeviceTransportTypeBluetooth
        || transport == kAudioDeviceTransportTypeBluetoothLE
    }

    // Some Bluetooth drivers publish complementary address:input and
    // address:output UIDs. Never infer identity from the display name or model.
    func address(suffix: String) -> String? {
      let normalized = uid.lowercased()
      guard normalized.hasSuffix(suffix) else { return nil }
      let pieces = normalized.dropLast(suffix.count).split(whereSeparator: {
        $0 == "-" || $0 == ":"
      })
      guard pieces.count == 6, pieces.allSatisfy({ $0.count == 2 && UInt8($0, radix: 16) != nil })
      else { return nil }
      let address = pieces.joined()
      return address == "000000000000" ? nil : address
    }
  }

  let input: Endpoint?
  let output: Endpoint?
  /// Leave both system defaults intact. Try echo-cancelled voice I/O first
  /// on mixed devices. Some Bluetooth mic / speaker pairs cannot form that
  /// shared graph. Only the bounded startup repair can take the split path.
  func graph(microphone: Bool, recovering: Bool) -> AudioGraph {
    guard microphone else { return .outputOnly }
    if pairedBluetooth { return .headset }
    if recovering, let input, let output, input.id != output.id,
      input.bluetooth || output.bluetooth
    {
      return .independent
    }
    return .processed
  }
  var pairedBluetooth: Bool {
    guard let input, let output, input.id != 0, output.id != 0,
      input.bluetooth, output.bluetooth
    else { return false }
    if input.id == output.id { return true }
    if input.related.contains(output.id) && output.related.contains(input.id) { return true }
    guard let address = input.address(suffix: ":input") else { return false }
    return output.address(suffix: ":output") == address
  }

  static func property(_ selector: AudioObjectPropertySelector) -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress(
      mSelector: selector, mScope: kAudioObjectPropertyScopeGlobal,
      mElement: kAudioObjectPropertyElementMain)
  }

  private static func read(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector)
    -> UInt32?
  {
    var address = property(selector)
    var value: UInt32 = 0
    var size = UInt32(MemoryLayout.size(ofValue: value))
    guard AudioObjectGetPropertyData(object, &address, 0, nil, &size, &value) == noErr,
      size == MemoryLayout.size(ofValue: value)
    else { return nil }
    return value
  }

  private static func endpoint(_ selector: AudioObjectPropertySelector) -> Endpoint? {
    guard let id = read(AudioObjectID(kAudioObjectSystemObject), selector), id != 0,
      read(id, kAudioDevicePropertyDeviceIsAlive) == 1,
      let transport = read(id, kAudioDevicePropertyTransportType)
    else { return nil }
    var item = Endpoint(id: id, transport: transport)
    guard item.bluetooth else { return item }
    var address = property(kAudioDevicePropertyDeviceUID)
    var uid: Unmanaged<CFString>?
    var size = UInt32(MemoryLayout.size(ofValue: uid))
    if AudioObjectGetPropertyData(id, &address, 0, nil, &size, &uid) == noErr,
      let uid
    {
      item.uid = uid.takeRetainedValue() as String
    }
    address = property(kAudioDevicePropertyRelatedDevices)
    let stride = UInt32(MemoryLayout<AudioDeviceID>.stride)
    if AudioObjectGetPropertyDataSize(id, &address, 0, nil, &size) == noErr,
      size > 0, size <= stride * 64, size.isMultiple(of: stride)
    {
      var related = [AudioDeviceID](repeating: 0, count: Int(size / stride))
      let status = related.withUnsafeMutableBytes {
        AudioObjectGetPropertyData(id, &address, 0, nil, &size, $0.baseAddress!)
      }
      if status == noErr { item.related = Set(related.prefix(Int(size / stride))) }
    }
    return item
  }

  static func current() -> AudioRoute {
    AudioRoute(
      input: endpoint(kAudioHardwarePropertyDefaultInputDevice),
      output: endpoint(kAudioHardwarePropertyDefaultOutputDevice))
  }

  func sameDevices(as other: AudioRoute) -> Bool {
    guard let input, let output else { return false }
    return input.id == other.input?.id && output.id == other.output?.id
      && input.transport == other.input?.transport && output.transport == other.output?.transport
      && input.uid == other.input?.uid && output.uid == other.output?.uid
      && pairedBluetooth == other.pairedBluetooth
  }

  func matchesSystem(_ current: AudioRoute, microphone: Bool) -> Bool {
    if microphone { return sameDevices(as: current) }
    // A Mac without a microphone can still synthesize and play replies.
    guard let output, let active = current.output else { return false }
    return output.id == active.id && output.transport == active.transport
      && output.uid == active.uid
  }
}

enum AudioGraph: String {
  case outputOnly = "none"
  case processed = "voice_processing"
  case headset = "native_bluetooth"
  case independent = "independent_defaults"

  var split: Bool { self == .headset || self == .independent }
  var playback: String {
    switch self {
    case .headset: return "bluetooth_split"
    case .independent: return "independent_defaults"
    default: return "shared"
    }
  }
}

/// The tap's actual format can settle after a Bluetooth profile switch.
/// Keep the converter on the serial tap callback and bind it to that format.
typealias MicrophoneConverter = PCMConverter

final class PCMConverter {
  private let capture: AVAudioFormat

  init(rate: Double = 16000) {
    capture = AVAudioFormat(
      commonFormat: .pcmFormatInt16, sampleRate: rate, channels: 1, interleaved: false)!
  }
  private var converter: AVAudioConverter?

  func samples(_ input: AVAudioPCMBuffer) -> (Data, Double)? {
    let format = input.format
    guard format.sampleRate > 0, format.channelCount > 0 else { return nil }
    if converter?.inputFormat != format { converter = AVAudioConverter(from: format, to: capture) }
    let capacity = Double(input.frameLength) * capture.sampleRate / format.sampleRate + 64
    guard let converter, capacity <= 65536,
      let out = AVAudioPCMBuffer(pcmFormat: capture, frameCapacity: UInt32(capacity))
    else { return nil }
    var supplied = false
    var error: NSError?
    converter.convert(to: out, error: &error) { _, status in
      if supplied {
        status.pointee = .noDataNow
        return nil
      }
      supplied = true
      status.pointee = .haveData
      return input
    }
    guard error == nil, out.frameLength > 0, let samples = out.int16ChannelData?[0] else {
      return nil
    }
    let count = Int(out.frameLength)
    let data = Data(bytes: samples, count: count * 2)
    let power = UnsafeBufferPointer(start: samples, count: count).reduce(0.0) {
      $0 + Double($1) * Double($1)
    }
    return (data, min(1, sqrt(power / Double(count)) / 4300))
  }
}

/// Create the graph when capture starts. A graph bound while the service boots can
/// hold an obsolete device format by the time voice processing changes the route.
class Audio {
  private var device: AudioDevice?
  var level: (Double) -> Void = { _ in }
  var playbackLevel: (Double?) -> Void = { _ in }
  var audibleBlock: () -> Void = {}
  var interrupted: () -> Void = {}
  var running: Bool { device?.running == true }
  private(set) var inputMode = "none"
  private(set) var startupRepairs = 0
  private(set) var startupErrorCode: Int?
  private var meter: PlaybackMeter?
  private(set) var outputMode = "none"
  var outputReady: Bool { device?.outputReady == true }
  var playbackPending: Bool { device?.playbackPending == true }
  var renderReport: Message { meter?.report ?? [:] }

  var hasMicrophone: Bool { AudioRoute.current().input != nil }
  var microphoneAuthorized: Bool { AVCaptureDevice.authorizationStatus(for: .audio) == .authorized }

  func requestMicrophoneAccess(_ completion: @escaping @Sendable (Bool) -> Void) {
    AVCaptureDevice.requestAccess(for: .audio, completionHandler: completion)
  }

  func start(mic: Bool, voice: Bool, send: @escaping (Data) -> Void) throws {
    stop()
    guard mic || voice else { return }
    startupRepairs = 0
    startupErrorCode = nil
    let route = AudioRoute.current()
    if mic && route.input == nil {
      throw Failure("No macOS input. Connect a microphone and retry.")
    }
    if route.output == nil {
      throw Failure("No macOS output. Connect a playback device and retry.")
    }
    try launch(mic: mic, voice: voice, route: route, send: send)
  }

  private func launch(mic: Bool, voice: Bool, route: AudioRoute, send: @escaping (Data) -> Void)
    throws
  {
    let arguments = CommandLine.arguments
    meter =
      voice && arguments.contains("--audio-check")
      ? PlaybackMeter() : nil
    let graph = route.graph(microphone: mic, recovering: startupRepairs > 0)
    inputMode = graph.rawValue
    outputMode = voice ? graph.playback : "none"
    let active = AudioDevice(route: route, meter: meter, graph: graph)
    device = active
    active.playbackLevel = { [weak self, weak active] level in
      guard let self, let active, self.device === active else { return }
      self.playbackLevel(level)
    }
    active.audibleBlock = { [weak self, weak active] in
      guard let self, let active, self.device === active else { return }
      self.audibleBlock()
    }
    active.level = { [weak self, weak active] level in
      guard let self, let active, self.device === active else { return }
      self.level(level)
    }
    active.repair = { [weak self, weak active] in
      guard let self, let active, self.device === active else { return }
      do {
        try self.recover(mic: mic, voice: voice, route: route, send: send)
      } catch {
        self.interrupted()
      }
    }
    active.interrupted = { [weak self, weak active] in
      guard let self, let active, self.device === active else { return }
      self.stop()
      self.interrupted()
    }
    do {
      try active.start(mic: mic, voice: voice) { [weak self, weak active] data in
        guard let self, let active, self.device === active else { return }
        send(data)
      }
    } catch {
      startupErrorCode = (error as NSError).code
      if startupRepairs != 0 {
        stop()
        throw error
      }
      try recover(mic: mic, voice: voice, route: route, send: send)
    }
  }

  private func recover(mic: Bool, voice: Bool, route: AudioRoute, send: @escaping (Data) -> Void)
    throws
  {
    stop()
    guard startupRepairs == 0, route.matchesSystem(.current(), microphone: mic) else {
      throw NSError(domain: "Microphone", code: 2)
    }
    startupRepairs += 1
    try launch(mic: mic, voice: voice, route: route, send: send)
  }

  func play(_ data: Data) -> Bool { device?.play(data) ?? false }
  func setPlaybackHeld(_ held: Bool) { device?.playback(held ? "pause" : "resume") }
  var renderedSamples: Int { device?.renderedSamples ?? 0 }
  func playback(_ phase: String, stream: Int, serial: Int) { device?.playback(phase) }
  func silence() { device?.silence() }
  func stop() {
    device?.stop()
    meter?.close()
    device = nil
  }
}

/// Keep the AEC reference on the capture engine for speaker routes. The
/// Bluetooth headset starts a separate output engine after its mic settles.
private final class AudioDevice {
  private let engine = AVAudioEngine()
  var running: Bool { engine.isRunning && (output?.engine.isRunning ?? true) }
  var outputReady: Bool { output?.engine.isRunning == true }
  var renderedSamples: Int { output?.renderedSamples ?? 0 }
  var playbackPending: Bool { !pending.isEmpty || (output?.queued ?? 0) > 0 }
  private let meter: PlaybackMeter?
  private var output: SpeechOutput?
  private var outputObserver: NSObjectProtocol?
  private var startup = HeadsetStartup()
  private var pending: [Data] = []
  private var pendingControls: [(Int, String)] = []
  private var pendingSamples = 0
  private var observer: NSObjectProtocol?
  private let route: AudioRoute
  private let graph: AudioGraph
  private var microphone = false
  private var listeners: [(AudioObjectPropertySelector, AudioObjectPropertyListenerBlock)] = []
  var repair: () -> Void = {}
  private var played = false
  private var startupDeadline: TimeInterval = 0
  private var receivedInput = false
  var interrupted: () -> Void = {}
  private var tapped = false
  var level: (Double) -> Void = { _ in }
  /// The playing buffer's RMS, or nil when silent. Playback may outlive the model task.
  var playbackLevel: (Double?) -> Void = { _ in }
  var audibleBlock: () -> Void = {}

  init(route: AudioRoute, meter: PlaybackMeter?, graph: AudioGraph) {
    self.route = route
    self.meter = meter
    self.graph = graph
  }

  private func attachOutput(to hardware: AVAudioEngine, dedicated: Bool) throws {
    let speaker = try SpeechOutput(engine: hardware, dedicated: dedicated, meter: meter)
    speaker.level = { [weak self] in self?.playbackLevel($0) }
    speaker.audibleBlock = { [weak self] in self?.audibleBlock() }
    output = speaker
    if dedicated {
      outputObserver = NotificationCenter.default.addObserver(
        forName: .AVAudioEngineConfigurationChange, object: hardware, queue: nil
      ) { [weak self, weak speaker] _ in
        DispatchQueue.main.async {
          guard let self, let speaker, self.output === speaker else { return }
          if !speaker.hardwareMatches || !speaker.engine.isRunning
            || !self.route.sameDevices(as: .current())
          {
            self.interrupted()
          }
        }
      }
      hardware.prepare()
      try hardware.start()
      guard speaker.hardwareMatches, route.sameDevices(as: .current()) else {
        throw NSError(domain: "Speaker", code: 2)
      }
    }
  }

  private func startIndependentOutput() {
    guard output == nil, observer != nil else { return }
    guard engine.isRunning, route.sameDevices(as: .current()) else {
      interrupted()
      return
    }
    do {
      // Construct the engine here, never while the capture graph is still
      // negotiating a switch from stereo playback to the headset profile.
      try attachOutput(to: AVAudioEngine(), dedicated: true)
      for (index, block) in pending.enumerated() {
        for control in pendingControls where control.0 == index { output?.playback(control.1) }
        guard output?.play(block) == true else {
          interrupted()
          return
        }
      }
      for control in pendingControls where control.0 == pending.count {
        output?.playback(control.1)
      }
      pendingControls.removeAll()
      pending.removeAll()
      pendingSamples = 0
    } catch {
      interrupted()
    }
  }

  func start(mic: Bool, voice: Bool, send: @escaping (Data) -> Void) throws {
    guard mic || voice else { return }
    microphone = mic
    let split = mic && graph.split
    try watchDefaults()
    if mic {
      let node = engine.inputNode
      if split {
        // A fresh, input-only engine must still own the exact selected endpoints.
        guard route.sameDevices(as: .current()), !node.isVoiceProcessingEnabled else {
          throw NSError(domain: "Microphone", code: 3)
        }
      } else if !node.isVoiceProcessingEnabled {
        try node.setVoiceProcessingEnabled(true)
      }
      let format = node.outputFormat(forBus: 0)
      guard format.sampleRate > 0, format.channelCount > 0 else {
        throw NSError(domain: "Microphone", code: 1)
      }
      let converter = MicrophoneConverter()
      node.installTap(onBus: 0, bufferSize: 960, format: nil) { [weak self] input, _ in
        guard let (data, volume) = converter.samples(input) else { return }
        let rate = input.format.sampleRate
        let channels = input.format.channelCount
        let at = ProcessInfo.processInfo.systemUptime
        DispatchQueue.main.async {
          guard let self, self.tapped else { return }
          self.receivedInput = true
          self.level(volume)
          send(data)
          if split && voice && self.output == nil
            && self.startup.input(rate: rate, channels: channels, at: at)
          {
            self.startIndependentOutput()
          }
        }
      }
      tapped = true
    }
    if !split { try attachOutput(to: engine, dedicated: false) }
    observer = NotificationCenter.default.addObserver(
      forName: .AVAudioEngineConfigurationChange, object: engine, queue: nil
    ) { [weak self] _ in
      DispatchQueue.main.async { self?.handleDeviceChange() }
    }
    engine.prepare()
    try engine.start()
    startupDeadline = ProcessInfo.processInfo.systemUptime + 2
    if split && voice {
      DispatchQueue.main.asyncAfter(deadline: .now() + 4) { [weak self] in
        guard let self, self.observer != nil, self.output == nil else { return }
        self.interrupted()
      }
    }
    if !route.matchesSystem(.current(), microphone: mic) {
      throw NSError(domain: "Microphone", code: 4)
    }
  }

  private func watchDefaults() throws {
    for selector in [
      kAudioHardwarePropertyDefaultInputDevice, kAudioHardwarePropertyDefaultOutputDevice,
    ] {
      if !microphone && selector == kAudioHardwarePropertyDefaultInputDevice { continue }
      var address = AudioRoute.property(selector)
      let callback: AudioObjectPropertyListenerBlock = { [weak self] _, _ in
        self?.handleDeviceChange()
      }
      guard
        AudioObjectAddPropertyListenerBlock(
          AudioObjectID(kAudioObjectSystemObject), &address,
          .main, callback) == noErr
      else { throw NSError(domain: "Microphone", code: 5) }
      listeners.append((selector, callback))
    }
  }

  private func handleDeviceChange() {
    guard observer != nil else { return }
    if !route.matchesSystem(.current(), microphone: microphone) {
      interrupted()
      return
    }
    guard !running else { return }
    // A profile change can invalidate the graph and converter before the first tap.
    // Never repeat audio or restart after capture began, even during the startup window.
    if !receivedInput, !played, ProcessInfo.processInfo.systemUptime < startupDeadline {
      repair()
    } else {
      interrupted()
    }
  }

  func play(_ data: Data) -> Bool {
    guard running, data.count >= 2, data.count.isMultiple(of: 2) else { return false }
    played = true
    if let output { return output.play(data) }
    guard microphone, graph.split, pending.count < 256,
      pendingSamples + data.count / 2 <= SpeechPCM.maximumSamples
    else { return false }
    pendingSamples += data.count / 2
    pending.append(data)
    return true
  }

  func playback(_ phase: String) {
    if let output {
      output.playback(phase)
    } else if pendingControls.count < 128 {
      pendingControls.append((pending.count, phase))
    } else {
      interrupted()
    }
  }

  func silence() {
    pendingControls.removeAll()
    pending.removeAll()
    pendingSamples = 0
    output?.silence()
  }

  func stop() {
    for (selector, callback) in listeners {
      var address = AudioRoute.property(selector)
      AudioObjectRemovePropertyListenerBlock(
        AudioObjectID(kAudioObjectSystemObject), &address, .main, callback)
    }
    listeners.removeAll()
    if let observer {
      NotificationCenter.default.removeObserver(observer)
      self.observer = nil
    }
    if let outputObserver {
      NotificationCenter.default.removeObserver(outputObserver)
      self.outputObserver = nil
    }
    pending.removeAll()
    pendingSamples = 0
    output?.stop()
    if let hardware = output?.engine, hardware !== engine { hardware.stop() }
    output = nil
    if tapped {
      engine.inputNode.removeTap(onBus: 0)
      tapped = false
    }
    engine.stop()
    level(0)
  }
}
