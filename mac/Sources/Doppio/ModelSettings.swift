import SwiftUI

enum ModelRole: String, CaseIterable, Identifiable {
  case reasoning, decision, asr, tts
  var id: Self { self }
  var title: String {
    switch self {
    case .reasoning: "Reasoning"
    case .decision: "Decision"
    case .asr: "Speech recognition (ASR)"
    case .tts: "Speech synthesis (TTS)"
    }
  }
  var icon: SettingsIcon {
    switch self {
    case .reasoning: SettingsIcon(symbol: "brain", color: .purple)
    case .decision: SettingsIcon(symbol: "arrow.triangle.branch", color: .orange)
    case .asr: SettingsIcon(symbol: "waveform", color: .blue)
    case .tts: SettingsIcon(symbol: "speaker.wave.2.fill", color: .teal)
    }
  }
}

enum SpeechAPI: String, CaseIterable {
  case sglang, vllm, dashscope, batch, elevenlabs

  var title: String {
    switch self {
    case .sglang: "Qwen3 · SGLang-Omni"
    case .vllm: "Qwen3 · vLLM"
    case .dashscope: "Qwen3 · DashScope"
    case .batch: "Qwen3 · Batch"
    case .elevenlabs: "ElevenLabs"
    }
  }

  func defaults(for role: ModelRole) -> (model: String, url: String, voice: String) {
    let input = role == .asr
    switch self {
    case .sglang:
      return (
        input ? "Qwen/Qwen3-ASR-1.7B" : "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice",
        input ? "ws://127.0.0.1:8000/v1" : "http://127.0.0.1:8001/v1", "default"
      )
    case .vllm:
      return (
        input ? "Qwen/Qwen3-ASR-1.7B" : "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice",
        input ? "ws://127.0.0.1:8001/v1" : "http://127.0.0.1:8091/v1", "Katerina"
      )
    case .dashscope:
      return (
        input ? "qwen3-asr-flash-realtime" : "qwen3-tts-flash-realtime",
        "wss://dashscope.aliyuncs.com/api-ws/v1", "Cherry"
      )
    case .batch:
      return (
        input ? "Qwen/Qwen3-ASR-1.7B" : "Qwen/Qwen3-TTS-12Hz-1.7B-Base",
        input ? "http://127.0.0.1:8000/v1" : "http://127.0.0.1:8001/v1", "Katerina"
      )
    case .elevenlabs:
      return (
        input ? "scribe_v2_realtime" : "eleven_multilingual_v2",
        input ? "wss://api.elevenlabs.io/v1" : "https://api.elevenlabs.io/v1", ""
      )
    }
  }
}

enum KeySource: String, CaseIterable {
  case saved = "Keep saved API key"
  case inline = "Enter API key"
  case environment = "Environment variable"
  case none = "No key"
}

/// An edit belongs to one service and one version of the file. Saved API keys never enter this draft.
struct ModelDraft {
  let role: ModelRole
  let revision: String
  let hasReference: Bool
  let hasKey: Bool
  private let originalURL: String
  private let originalAPI: SpeechAPI
  var modelID: String
  private(set) var baseURL: String
  private(set) var api: SpeechAPI
  var auth: KeySource
  var keyEnv: String
  var key = ""
  var effort: String
  var images: Bool
  var voice: String
  var mandarinVoice: String
  var language: String
  var allowPrivateHTTP: Bool
  var silenceMS: Int
  var decodeIntervalMS: Int

  init(role: ModelRole, response: Message) throws {
    guard let revision = response["revision"] as? String,
      let fields = response["fields"] as? Message,
      let model = fields["model"] as? String, let url = fields["base_url"] as? String,
      let api = SpeechAPI(rawValue: fields["wire"] as? String ?? "vllm"),
      let hasKey = response["has_key"] as? Bool
    else { throw Failure("Unable to read this service.") }
    self.role = role
    self.revision = revision
    self.hasKey = hasKey
    hasReference = response["has_reference"] as? Bool ?? false
    originalURL = url
    originalAPI = api
    modelID = model
    baseURL = url
    self.api = api
    keyEnv = fields["key_env"] as? String ?? ""
    auth = hasKey ? .saved : (keyEnv.isEmpty ? .none : .environment)
    effort = fields["effort"] as? String ?? "low"
    images = fields["images"] as? Bool ?? false
    voice = fields["voice"] as? String ?? ""
    mandarinVoice = fields["mandarin_voice"] as? String ?? ""
    language = fields["language"] as? String ?? "auto"
    allowPrivateHTTP = fields["allow_private_http"] as? Bool ?? false
    silenceMS = fields["silence_ms"] as? Int ?? 300
    decodeIntervalMS = fields["decode_interval_ms"] as? Int ?? 600
  }

  var canKeepKey: Bool { hasKey && baseURL == originalURL && api == originalAPI }

  var complete: Bool {
    var required = [modelID, baseURL]
    if role == .tts { required.append(voice) }
    if auth == .inline { required.append(key) }
    if auth == .environment { required.append(keyEnv) }
    return required.allSatisfy { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
  }

  mutating func setURL(_ url: String) {
    guard url != baseURL else { return }
    baseURL = url
    allowPrivateHTTP = false
    clearCredentials()
  }

  private mutating func clearCredentials() {
    key = ""
    keyEnv = ""
    if canKeepKey {
      auth = .saved
    } else {
      auth = ["wss", "https"].contains(URL(string: baseURL)?.scheme) ? .inline : .none
    }
  }

  mutating func select(_ provider: SpeechAPI) {
    guard api != provider else { return }
    api = provider
    let preset = api.defaults(for: role)
    modelID = preset.model
    baseURL = preset.url
    voice = preset.voice
    mandarinVoice = ""
    language = provider == .sglang && role == .asr ? "en" : "auto"
    allowPrivateHTTP = false
    if provider == .sglang { silenceMS = 300 }
    clearCredentials()
  }

  var request: Message {
    func trimmed(_ value: String) -> String {
      value.trimmingCharacters(in: .whitespacesAndNewlines)
    }
    var changes: Message = ["base_url": trimmed(baseURL), "model": trimmed(modelID)]
    if auth != .saved {
      changes["key_env"] = auth == .environment ? trimmed(keyEnv) : ""
      changes["api_key"] = auth == .inline ? trimmed(key) : ""
    }
    switch role {
    case .reasoning: changes["effort"] = effort
    case .decision: changes["images"] = images
    case .asr:
      changes["wire"] = api.rawValue
      if api != .vllm { changes["language"] = trimmed(language) }
      if api == .sglang {
        changes["silence_ms"] = silenceMS
        changes["decode_interval_ms"] = decodeIntervalMS
      }
    case .tts:
      changes["wire"] = api.rawValue
      changes["voice"] = trimmed(voice)
      if api != .elevenlabs {
        let alternate = trimmed(mandarinVoice)
        changes["mandarin_voice"] = alternate.isEmpty ? NSNull() : alternate as Any
        changes["language"] = language
      }
    }
    if role == .asr || role == .tts {
      changes["allow_private_http"] = allowPrivateHTTP
    }
    return ["role": role.rawValue, "revision": revision, "changes": changes]
  }
}

struct ModelServices: View {
  @ObservedObject var model: Companion
  @State private var editing: ModelRole?
  @StateObject private var client = ModelSettingsClient()

  var body: some View {
    SettingsGroup("Model services") {
      ForEach(ModelRole.allCases) { role in
        if role != .reasoning { Divider() }
        HStack(spacing: 12) {
          role.icon
          VStack(alignment: .leading, spacing: 3) {
            HStack {
              Text(role.title).fontWeight(.medium)
              if model.missing.contains(role.rawValue) {
                Label("Key needed", systemImage: "exclamationmark.triangle")
                  .font(.callout).foregroundStyle(.orange)
              }
            }
            Text(
              verbatim: model.endpoints[role.rawValue]
                ?? (model.awaitingService ? "Loading…" : "Offline")
            )
            .font(.callout).foregroundStyle(.secondary).lineLimit(1).truncationMode(.middle)
            .textSelection(.enabled).privacySensitive()
          }.frame(maxWidth: .infinity, alignment: .leading)
          Button("Edit…") { editing = role }
            .accessibilityLabel("Edit \(role.title)")
        }.padding(.vertical, 10)
      }
      Divider()
      HStack {
        Text("Advanced settings are in the configuration file.").foregroundStyle(.secondary)
        Spacer()
        Button("Config…") {
          NSWorkspace.shared.activateFileViewerSelecting([model.bridge.configURL])
        }
      }.padding(.vertical, 10)
    }
    .onDisappear { client.stop() }
    .sheet(item: $editing) { role in
      ModelEditor(model: model, role: role, client: client)
    }
  }
}

private struct ModelEditor: View {
  @ObservedObject var model: Companion
  let role: ModelRole
  let client: ModelSettingsClient
  @Environment(\.dismiss) private var dismiss
  @State private var draft: ModelDraft?
  @State private var problem: String?
  @State private var saving = false

  private func load() async {
    do {
      let response = try await client.request(["role": role.rawValue], using: model.bridge)
      draft = try ModelDraft(role: role, response: response)
    } catch {
      problem = (error as? Failure)?.message ?? "Unable to load the configuration."
    }
  }

  private func save() {
    guard let draft, draft.complete, !saving else { return }
    saving = true
    problem = nil
    Task {
      do {
        let result = try await client.request(draft.request, using: model.bridge)
        guard result["saved"] as? Bool == true else { throw Failure("Unable to save changes.") }
        model.reloadModels()
        dismiss()
      } catch {
        problem = (error as? Failure)?.message ?? "Unable to save changes."
        saving = false
      }
    }
  }

  var body: some View {
    VStack(alignment: .leading, spacing: 14) {
      HStack {
        role.icon
        Text(role.title).font(.title2.bold())
      }
      if let draft = Binding($draft) {
        ModelForm(draft: draft).disabled(saving)
        Text("Saving restarts the model service and ends the current session. Doppio stays paused.")
          .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
      } else if problem == nil {
        ProgressView("Loading model settings…").frame(maxWidth: .infinity).padding()
      }
      if let problem {
        Label(problem, systemImage: "exclamationmark.triangle").foregroundStyle(.orange)
          .fixedSize(horizontal: false, vertical: true)
      }
      HStack {
        Spacer()
        if saving { ProgressView().controlSize(.small) }
        Button("Cancel") { dismiss() }.keyboardShortcut(.cancelAction).disabled(saving)
        Button("Save & Apply", action: save).keyboardShortcut(.defaultAction)
          .disabled(draft?.complete != true || saving)
      }
    }.padding(22).frame(width: 490).fixedSize(horizontal: false, vertical: true)
      .interactiveDismissDisabled(saving)
      .task { await load() }
  }
}

struct ModelForm: View {
  @Binding var draft: ModelDraft

  @ViewBuilder private var options: some View {
    switch draft.role {
    case .reasoning:
      Picker("Reasoning effort", selection: $draft.effort) {
        ForEach(["none", "low", "medium", "high"], id: \.self) { Text($0.capitalized).tag($0) }
      }
    case .decision:
      Toggle("Allow this model to inspect shared images", isOn: $draft.images)
    case .asr:
      if draft.api == .sglang {
        Picker("Language", selection: $draft.language) {
          Text("Server default").tag("auto")
          Text("English").tag("en")
          Text("Mandarin").tag("zh")
          if !["auto", "en", "zh"].contains(draft.language) {
            Text(draft.language).tag(draft.language)
          }
        }
        Stepper(
          "End pause · \(draft.silenceMS) ms", value: $draft.silenceMS, in: 96...3000, step: 50)
        Stepper(
          "Partial interval · \(draft.decodeIntervalMS) ms", value: $draft.decodeIntervalMS,
          in: 200...30000, step: 100)
      } else if draft.api != .vllm {
        TextField("Language", text: $draft.language, prompt: Text("auto, en, zh…"))
      }
    case .tts:
      TextField(
        draft.api == .elevenlabs ? "Voice ID" : "Voice", text: $draft.voice,
        prompt: Text(draft.api == .elevenlabs ? "ElevenLabs voice ID" : "Speaker name"))
      if draft.api != .elevenlabs {
        TextField("Mandarin voice", text: $draft.mandarinVoice, prompt: Text("Use primary voice"))
        if draft.api == .batch || draft.api == .dashscope || draft.api == .sglang {
          Picker("Language", selection: $draft.language) {
            ForEach(
              [
                "auto", "English", "Chinese", "Japanese", "Korean", "German", "French", "Russian",
                "Portuguese", "Spanish", "Italian",
              ], id: \.self
            ) { Text($0.capitalized).tag($0) }
          }
        }
      }
    }
  }

  private var hint: String {
    switch draft.role {
    case .reasoning:
      return "Use a Responses API base URL. Model speed can override the configured effort."
    case .decision: return "Use a Choice API service or OpenRouter Decisions."
    case .asr, .tts:
      switch draft.api {
      case .sglang:
        return draft.role == .asr
          ? "Use a realtime WebSocket base ending in /v1. The server detects speech and selects the model."
          : "Use the HTTP base ending in /v1. CustomVoice streams 24 kHz audio with a built-in speaker."
      case .elevenlabs:
        return draft.role == .asr
          ? "Use a Scribe realtime model. Leave the language on auto for automatic detection."
          : "Copy the voice ID from ElevenLabs. This voice is used for every language."
      case .dashscope:
        return "Use the WSS base URL for your DashScope region, ending in /api-ws/v1."
      case .vllm:
        return draft.role == .asr
          ? "Use a vLLM Realtime WebSocket base URL ending in /v1."
          : "Use a vLLM-Omni server that streams 24 kHz PCM audio."
      case .batch:
        if draft.role == .asr { return "Batch recognition requires the local turn detector." }
        return draft.hasReference
          ? "Voice references in the configuration file take priority over speaker names."
          : "Use the speaker names installed on your server."
      }
    }
  }

  var body: some View {
    VStack(alignment: .leading, spacing: 10) {
      Form {
        if draft.role == .asr || draft.role == .tts {
          Picker("Provider", selection: Binding(get: { draft.api }, set: { draft.select($0) })) {
            ForEach(SpeechAPI.allCases, id: \.self) { Text($0.title).tag($0) }
          }
        }
        TextField("Model ID", text: $draft.modelID)
        TextField("Base URL", text: Binding(get: { draft.baseURL }, set: { draft.setURL($0) }))
        options
        if (draft.role == .asr || draft.role == .tts)
          && (draft.api == .sglang || draft.api == .batch)
          && ["ws", "http"].contains(URL(string: draft.baseURL)?.scheme)
          && !["localhost", "127.0.0.1", "[::1]"].contains(URL(string: draft.baseURL)?.host)
        {
          Toggle("Allow unencrypted audio on a private LAN", isOn: $draft.allowPrivateHTTP)
        }
        Picker("Authentication", selection: $draft.auth) {
          ForEach(KeySource.allCases.filter { $0 != .saved || draft.canKeepKey }, id: \.self) {
            Text($0.rawValue).tag($0)
          }
        }
        if draft.auth == .environment {
          TextField("Variable name", text: $draft.keyEnv, prompt: Text("Name in .env"))
        } else if draft.auth == .inline {
          SecureField("API key", text: $draft.key)
        }
      }.formStyle(.columns).privacySensitive().disableAutocorrection(true)
      Text(hint).font(.callout).foregroundStyle(.secondary)
        .fixedSize(horizontal: false, vertical: true)
      if draft.auth == .inline {
        Text("Doppio stores this key in plaintext in your private configuration file.")
          .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
      }
      if draft.hasKey && draft.auth != .saved {
        Text("Saving replaces the previously saved key for this role.").font(.callout)
          .foregroundStyle(.orange)
      }
    }
  }
}
