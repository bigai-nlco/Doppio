import AVFoundation
import Foundation

/// Start the second graph only after the microphone has actually delivered a
/// stable stream. A changing headset profile restarts this short settling period.
struct HeadsetStartup {
  private var since: Double?
  private var rate = 0.0
  private var channels: AVAudioChannelCount = 0
  private var observed = 0

  mutating func input(rate: Double, channels: AVAudioChannelCount, at time: Double) -> Bool {
    if rate != self.rate || channels != self.channels {
      self.rate = rate
      self.channels = channels
      since = time
      observed = 0
    }
    observed += 1
    guard let since, rate > 0, channels > 0 else { return false }
    return observed >= 3 && time - since >= 0.3
  }
}

/// The provider contract is little-endian, signed 24 kHz mono PCM16. For a
/// dedicated headset graph, feed exactly the settled hardware rate and channel
/// count to the player. Keep one sample-rate converter across speech blocks.
final class SpeechPCM {
  static let maximumSamples = 24000 * 12
  private let source: AVAudioFormat
  let format: AVAudioFormat
  private let converter: AVAudioConverter?

  init?(rate: Double, channels: AVAudioChannelCount) {
    guard (8000...192000).contains(rate), (1...2).contains(channels),
      let source = AVAudioFormat(standardFormatWithSampleRate: 24000, channels: channels),
      let format = AVAudioFormat(standardFormatWithSampleRate: rate, channels: channels)
    else { return nil }
    self.source = source
    self.format = format
    if rate == 24000 {
      converter = nil
    } else {
      guard let resampler = AVAudioConverter(from: source, to: format) else { return nil }
      resampler.primeMethod = .none
      converter = resampler
    }
  }

  func reset() { converter?.reset() }

  func decode(_ data: Data) -> (buffer: AVAudioPCMBuffer, level: Double)? {
    let count = data.count / 2
    guard data.count.isMultiple(of: 2), (1...Self.maximumSamples).contains(count),
      let input = AVAudioPCMBuffer(pcmFormat: source, frameCapacity: UInt32(count))
    else { return nil }
    input.frameLength = UInt32(count)
    guard let channels = input.floatChannelData else { return nil }
    let mono = channels[0]
    var power = 0.0
    data.withUnsafeBytes { raw in
      for i in 0..<count {
        let integer = raw.loadUnaligned(fromByteOffset: i * 2, as: Int16.self)
        let sample = Float(Int16(littleEndian: integer)) / 32768
        mono[i] = sample
        power += Double(sample * sample)
      }
    }
    if source.channelCount == 2 { channels[1].update(from: mono, count: count) }
    let level = min(1, sqrt(power / Double(count)) * 8)
    guard let converter else { return (input, level) }
    let capacity = UInt32(ceil(Double(count) * format.sampleRate / 24000)) + 64
    guard let output = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: capacity) else {
      return nil
    }
    var supplied = false
    var error: NSError?
    let status = converter.convert(to: output, error: &error) { _, status in
      if supplied {
        status.pointee = .noDataNow
        return nil
      }
      status.pointee = .haveData
      supplied = true
      return input
    }
    guard status != .error, error == nil, output.frameLength > 0 else { return nil }
    return (output, level)
  }
}

/// Only the diagnostic output mixer feeds this meter. Reduce each buffer on
/// the tap callback and retain strictly numeric totals, never audio samples.
final class PlaybackMeter {
  private let lock = NSLock()
  private var frames = 0
  private var windows = 0
  private var nonzero = 0
  private var peak = 0.0
  private var power = 0.0
  private var count = 0
  private var rate = 0.0
  private var channels = 0
  private var invalid = 0
  private var closed = false

  func observe(_ buffer: AVAudioPCMBuffer) {
    let n = Int(buffer.frameLength)
    let width = Int(buffer.format.channelCount)
    guard let data = buffer.floatChannelData, n > 0, width > 0 else { return }
    var maximum = 0.0
    var total = 0.0
    var bad = 0
    for channel in 0..<width {
      let samples = buffer.format.isInterleaved ? data[0] + channel : data[channel]
      let stride = buffer.format.isInterleaved ? width : 1
      for i in 0..<n {
        let value = Double(samples[i * stride])
        if !value.isFinite {
          bad += 1
          continue
        }
        maximum = max(maximum, abs(value))
        total += value * value
      }
    }
    lock.lock()
    defer { lock.unlock() }
    guard !closed else { return }
    frames += n
    windows += 1
    if total > 0 { nonzero += 1 }
    peak = max(peak, maximum)
    power += total
    count += n * width
    rate = buffer.format.sampleRate
    channels = width
    invalid += bad
  }

  func close() {
    lock.lock()
    closed = true
    lock.unlock()
  }

  var report: Message {
    lock.lock()
    defer { lock.unlock() }
    return [
      "render_frames": frames, "render_windows": windows,
      "render_nonzero_rms_windows": nonzero, "render_peak": peak,
      "render_rms": count == 0 ? 0 : sqrt(power / Double(count)),
      "render_rate_hz": rate, "render_channels": channels, "render_invalid_samples": invalid,
    ]
  }
}

/// An independent output queue with a generation barrier on stop. The
/// capture engine owns the graph only on routes needing echo cancellation.
final class SpeechOutput {
  let engine: AVAudioEngine
  private let player = AVAudioPlayerNode()
  private let asidePlayer = AVAudioPlayerNode()
  private let asideDecoder: SpeechPCM
  private var paused = false
  private var aside = false
  private var asideQueued = 0
  private var mainSamples = 0
  var renderedSamples: Int {
    if queued == asideQueued { return mainSamples }
    guard let time = player.lastRenderTime, let offset = player.playerTime(forNodeTime: time),
      offset.sampleRate > 0
    else { return 0 }
    return max(0, min(mainSamples, Int(Double(offset.sampleTime) * 24000 / offset.sampleRate)))
  }
  private let decoder: SpeechPCM
  private var serial = 0
  private var levels = ArraySlice<Double>()
  private(set) var queued = 0
  private var metered = false
  var level: (Double?) -> Void = { _ in }
  var audibleBlock: () -> Void = {}

  init(engine: AVAudioEngine, dedicated: Bool, meter: PlaybackMeter?) throws {
    self.engine = engine
    let hardware = engine.outputNode.outputFormat(forBus: 0)
    guard hardware.sampleRate > 0, hardware.channelCount > 0,
      let decoder = SpeechPCM(
        rate: dedicated ? hardware.sampleRate : 24000,
        channels: dedicated ? hardware.channelCount : 1)
    else { throw NSError(domain: "Speaker", code: 1) }
    guard
      let secondary = SpeechPCM(
        rate: decoder.format.sampleRate, channels: decoder.format.channelCount)
    else { throw NSError(domain: "Speaker", code: 2) }
    asideDecoder = secondary
    engine.attach(asidePlayer)
    engine.connect(asidePlayer, to: engine.mainMixerNode, format: secondary.format)
    self.decoder = decoder
    engine.attach(player)
    engine.connect(player, to: engine.mainMixerNode, format: decoder.format)
    if let meter {
      engine.mainMixerNode.installTap(onBus: 0, bufferSize: 2400, format: nil) { output, _ in
        meter.observe(output)
      }
      metered = true
    }
  }

  var hardwareMatches: Bool {
    let hardware = engine.outputNode.outputFormat(forBus: 0)
    return hardware.sampleRate == decoder.format.sampleRate
      && hardware.channelCount == decoder.format.channelCount
  }

  func playback(_ phase: String) {
    switch phase {
    case "start", "discard": silence()
    case "pause":
      paused = true
      player.pause()
      asidePlayer.pause()
      level(nil)
    case "aside":
      paused = false
      aside = true
      player.pause()
    case "resume":
      paused = false
      aside = false
      restart()
    default: break
    }
  }

  private func restart() {
    guard !paused, queued > 0 else { return }
    if asideQueued > 0 {
      if !asidePlayer.isPlaying { asidePlayer.play() }
    } else if !aside && !player.isPlaying {
      player.play()
    }
    level(levels.first)
  }

  func play(_ data: Data) -> Bool {
    let count = data.count / 2
    guard engine.isRunning, count + queued <= SpeechPCM.maximumSamples,
      let block = (aside ? asideDecoder : decoder).decode(data)
    else { return false }
    let version = serial
    let audible = block.level > 0.001
    levels.append(block.level)
    queued += count
    let secondary = aside
    if secondary { asideQueued += count } else { mainSamples += count }
    let node = secondary ? asidePlayer : player
    node.scheduleBuffer(block.buffer, completionCallbackType: .dataPlayedBack) { [weak self] _ in
      DispatchQueue.main.async {
        guard let self, self.serial == version else { return }
        self.queued -= count
        if audible && !self.paused { self.audibleBlock() }
        if secondary { self.asideQueued -= count }
        _ = self.levels.popFirst()
        self.level(self.paused ? nil : self.levels.first)
        if secondary && self.asideQueued == 0 { self.restart() }
      }
    }
    restart()
    return true
  }

  func silence() {
    serial += 1
    player.stop()
    asidePlayer.stop()
    asideDecoder.reset()
    asideQueued = 0
    mainSamples = 0
    paused = false
    aside = false
    queued = 0
    levels = []
    decoder.reset()
    level(nil)
  }

  func stop() {
    silence()
    if metered {
      engine.mainMixerNode.removeTap(onBus: 0)
      metered = false
    }
  }
}
