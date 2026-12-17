import SwiftUI

/// The disclosure is local to Settings. Closing Settings hides it again.
private struct SpeechReadout: View {
  let utterances: [String]
  let clear: () -> Void

  var body: some View {
    DisclosureGroup("Recognized speech") {
      ScrollView {
        VStack(alignment: .leading, spacing: 6) {
          ForEach(utterances.indices, id: \.self) { index in
            Text(index == 0 ? "Latest" : "Previous")
              .fontWeight(.semibold).foregroundStyle(.secondary)
            Text(verbatim: utterances[index]).privacySensitive()
              .fixedSize(horizontal: false, vertical: true)
          }
        }.frame(maxWidth: .infinity, alignment: .leading)
      }.frame(height: utterances.count == 1 ? 54 : 98)
      HStack {
        Text("Cleared on pause or stop").foregroundStyle(.secondary)
        Spacer()
        Button("Clear readout", action: clear)
      }
    }
  }
}

private struct AvatarSettings: View {
  @ObservedObject var model: Companion
  @State private var importProblem: String?
  @State private var removeAvatar = false

  private func importAvatar() {
    if model.active { model.pause("Paused to import an avatar") }
    importProblem = nil
    let panel = NSOpenPanel()
    panel.allowedContentTypes = [.json]
    panel.allowsMultipleSelection = false
    panel.canChooseDirectories = false
    panel.prompt = "Import"
    panel.begin { answer in
      guard answer == .OK, let url = panel.url else { return }
      do {
        try model.avatars.install(AvatarDefinition.read(url))
      } catch {
        importProblem = ((error as? AvatarIssue) ?? AvatarIssue.file).localizedDescription
      }
    }
  }

  @ViewBuilder private var avatarControls: some View {
    HStack {
      Picker(
        "Avatar",
        selection: Binding(
          get: { model.avatars.selected.id },
          set: {
            model.avatars.select($0)
            importProblem = nil
          })
      ) {
        ForEach(model.avatars.choices) { item in Text(item.id).tag(item.id) }
      }
      Button("Import…") { importAvatar() }
      if case .custom = model.avatars.selected {
        Button {
          removeAvatar = true
        } label: {
          Image(systemName: "trash")
        }
        .accessibilityLabel("Remove custom avatar")
        .confirmationDialog(
          "Remove the imported copy of \(model.avatars.selected.id)?",
          isPresented: $removeAvatar, titleVisibility: .visible
        ) {
          Button("Remove", role: .destructive) { model.avatars.removeSelected() }
        }
      }
    }
    if let importProblem {
      Text(importProblem).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
    }
  }

  var body: some View {
    SettingsGroup {
      Mascot(state: model.avatarState, energy: model.avatarEnergy, avatar: model.avatars.selected)
        .frame(width: 108, height: 108)
        .background(DoppioMouse.paper, in: Circle())
        .frame(maxWidth: .infinity).padding(.vertical, 26)
      Divider()
      avatarControls.padding(.vertical, 12)
    }
    SettingsGroup("Expressions") {
      LazyVGrid(columns: Array(repeating: GridItem(.flexible()), count: 4), spacing: 14) {
        ForEach(AvatarState.allCases, id: \.self) { state in
          VStack(spacing: 5) {
            Mascot(state: state, energy: 0.7, avatar: model.avatars.selected, time: 0.2)
              .frame(width: 58, height: 58)
            Text(state.title).font(.callout)
          }
        }
      }.padding(.vertical, 16)
    }
  }
}

enum SettingsTab: String, CaseIterable, Identifiable {
  case general = "General"
  case desktop = "Desktop"
  case avatar = "Avatar"
  case models = "Models"
  case permissions = "Permissions"

  var id: Self { self }

  var icon: SettingsIcon {
    switch self {
    case .general: SettingsIcon(symbol: "gearshape.fill", color: .gray)
    case .desktop: SettingsIcon(symbol: "macwindow", color: .blue)
    case .avatar: SettingsIcon(symbol: "face.smiling", color: .purple)
    case .models: SettingsIcon(symbol: "cpu", color: .orange)
    case .permissions: SettingsIcon(symbol: "hand.raised.fill", color: .teal)
    }
  }
}

struct AppBadge: View {
  let size: CGFloat
  var body: some View {
    Mascot(state: .idle, energy: 0, time: 0)
      .frame(width: size * 0.88, height: size * 0.88)
      .frame(width: size, height: size)
      .background(DoppioMouse.paper, in: RoundedRectangle(cornerRadius: size * 0.23))
      .shadow(color: .black.opacity(0.12), radius: 2, y: 1)
      .accessibilityHidden(true)
  }
}

struct SettingsIcon: View {
  let symbol: String
  let color: Color
  var size: CGFloat = 22

  var body: some View {
    Image(systemName: symbol)
      .font(.system(size: size * 0.57, weight: .medium))
      .foregroundStyle(.white).frame(width: size, height: size)
      .background(color.gradient, in: RoundedRectangle(cornerRadius: size * 0.24))
      .accessibilityHidden(true)
  }
}

struct SettingsGroup<Content: View>: View {
  let title: String?
  let content: Content
  @Environment(\.colorScheme) private var scheme

  init(_ title: String? = nil, @ViewBuilder content: () -> Content) {
    self.title = title
    self.content = content()
  }

  var body: some View {
    VStack(alignment: .leading, spacing: 8) {
      if let title { Text(title).font(.headline) }
      VStack(alignment: .leading, spacing: 0) { content }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 15)
        .background(
          scheme == .dark ? Color.primary.opacity(0.06) : Color(nsColor: .controlBackgroundColor),
          in: RoundedRectangle(cornerRadius: 10)
        )
        .overlay(
          RoundedRectangle(cornerRadius: 10).strokeBorder(.primary.opacity(0.1), lineWidth: 0.5))
    }
  }
}

struct SettingLabel: View {
  let title: String
  var subtitle: String?

  var body: some View {
    VStack(alignment: .leading, spacing: 3) {
      Text(title).fontWeight(.medium)
      if let subtitle {
        Text(subtitle).font(.callout).foregroundStyle(.secondary)
          .fixedSize(horizontal: false, vertical: true)
      }
    }.frame(maxWidth: .infinity, alignment: .leading)
  }
}

struct SettingsDashboard: View {
  @ObservedObject var model: Companion
  @State var selected: SettingsTab = .general

  private var sidebar: some View {
    VStack(alignment: .leading, spacing: 16) {
      HStack(spacing: 10) {
        AppBadge(size: 38)
        VStack(alignment: .leading, spacing: 1) {
          Text("Doppio").font(.title3.bold())
          Text("Settings").foregroundStyle(.secondary)
        }
      }.padding(.leading, 20).padding(.top, 14)
      List(selection: $selected) {
        ForEach(SettingsTab.allCases) { tab in
          HStack(spacing: 10) {
            tab.icon
            Text(tab.rawValue).foregroundStyle(.primary)
          }.padding(.vertical, 5).tag(tab)
        }
      }
      .listStyle(.sidebar).scrollContentBackground(.hidden)
    }
    .frame(width: 196)
    .background(.regularMaterial)
  }

  private func mode(_ name: String, _ description: String, _ flag: Binding<Bool>) -> some View {
    Toggle(
      isOn: Binding(
        get: { flag.wrappedValue },
        set: { value in
          flag.wrappedValue = value
          model.changeMode()
        })
    ) { SettingLabel(title: name, subtitle: description) }
    .toggleStyle(.switch).padding(.vertical, 12)
    .accessibilityLabel(name).accessibilityHint(description)
  }

  private func shortcut(_ name: String, _ keys: [String]) -> some View {
    HStack {
      Text(name)
      Spacer()
      HStack(spacing: 4) {
        ForEach(keys.indices, id: \.self) { i in
          Text(keys[i]).font(.callout.weight(.medium)).frame(minWidth: 12)
            .padding(.horizontal, 5).padding(.vertical, 3)
            .background(.quaternary, in: RoundedRectangle(cornerRadius: 4))
        }
      }
    }.padding(.vertical, 8)
  }

  private func device(_ label: String, _ name: String?, icon: String) -> some View {
    HStack(spacing: 8) {
      Image(systemName: icon).foregroundStyle(.secondary).frame(width: 17).accessibilityHidden(true)
      Text(label).fixedSize()
      Spacer()
      Text(name ?? "Unavailable").foregroundStyle(.secondary)
        .multilineTextAlignment(.trailing).lineLimit(2).privacySensitive()
    }.padding(.vertical, 9)
  }

  @ViewBuilder private var general: some View {
    SettingsGroup("Voice") {
      mode("Speak", "Read replies aloud, even when you type.", $model.voice)
      Divider()
      HStack(spacing: 12) {
        SettingLabel(
          title: "Microphone",
          subtitle: "Use the control bar to start or stop listening.")
        Spacer()
        if model.active && model.mic {
          Label(model.listening ? "Listening" : "Connecting…", systemImage: "mic.fill")
            .foregroundStyle(.tint)
        } else {
          Label("Off", systemImage: "mic.slash").foregroundStyle(.secondary)
        }
      }.padding(.vertical, 12)
      if model.independentAudio {
        Text("Echo cancellation is unavailable. Playback may trigger the microphone.")
          .foregroundStyle(.secondary).padding(.bottom, 12)
      }
      if model.active && model.listening && model.mic && !model.recentUtterances.isEmpty {
        Divider()
        SpeechReadout(utterances: model.recentUtterances, clear: model.clearSpeechReadout)
          .padding(.vertical, 12)
      }
    }
    SettingsGroup("Sound devices") {
      TimelineView(.periodic(from: .now, by: 2)) { _ in
        let route = AudioRoute.current()
        VStack(spacing: 0) {
          device("System input", route.input?.localName, icon: "mic")
          Divider().padding(.leading, 25)
          device("System output", route.output?.localName, icon: "speaker.wave.2")
        }
      }
    }
    SettingsGroup("Keyboard") {
      Toggle(isOn: $model.keepFocus) {
        Text("Keep focus in Doppio").frame(maxWidth: .infinity, alignment: .leading)
      }.toggleStyle(.switch).padding(.vertical, 9)
      Divider()
      shortcut("Show or hide Doppio", ["⌃", "Space"])
      Divider()
      shortcut("Toggle microphone", ["⌘", "D"])
      Divider()
      shortcut("End session", ["Esc", "Esc"])
    }
  }

  @ViewBuilder private var desktop: some View {
    SettingsGroup("Task window") {
      VStack(alignment: .leading, spacing: 5) {
        Label(
          model.active
            ? (model.scope.isEmpty ? "Connecting…" : model.scope)
            : (model.paused ? "Paused" : "Automatic"),
          systemImage: "macwindow.on.rectangle"
        ).fontWeight(.medium)
        Text(
          "Doppio shares one task window automatically. It can read covered windows and bring one forward for guidance or typing. Choose Pause Doppio from the menu bar to stop sharing and listening."
        )
        .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
      }.frame(maxWidth: .infinity, alignment: .leading).padding(.vertical, 12)
      Divider()
      mode("Proactive hints", "Offer guidance when the foreground view changes.", $model.proactive)
    }
    SettingsGroup("Computer control") {
      mode(
        "Run routine actions",
        "Let Doppio carry out requests, including replacing content and sending messages. Only purchases, payments and administrator-level system changes prompt for confirmation. Turn off for guidance only.",
        $model.routineActions
      )
      Divider()
      mode(
        "Allow scrolling in other apps",
        "Scroll up to 12 lines at a time. Routine web scrolling is already included.",
        $model.automaticScroll
      )
      .disabled(!model.routineActions)
      Divider()
      mode("Assisted editor commands", "Use dedicated commands in supported apps.", $model.assisted)
        .disabled(!model.routineActions)
      Divider()
      HStack {
        Text("Action speed")
        Spacer()
        Picker("Action speed", selection: $model.pace) {
          Text("Deliberate").tag("slow")
          Text("Balanced").tag("normal")
          Text("Fast").tag("fast")
        }.labelsHidden().fixedSize()
      }.padding(.vertical, 12)
    }
    if model.active && !model.overlayDescription.isEmpty {
      SettingsGroup {
        DisclosureGroup("On screen") {
          Text(verbatim: model.overlayDescription).privacySensitive()
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
        }.padding(.vertical, 12)
      }
    }
    Text(
      "Your instructions, app names and selected frames can go to the services in Models. Pause or end the session to stop sharing."
    )
    .foregroundStyle(.secondary)
  }

  @ViewBuilder private var models: some View {
    SettingsGroup("Behavior") {
      HStack {
        Text("Model speed")
        Spacer()
        Picker("Model speed", selection: $model.effort) {
          Text("From config").tag("default")
          Text("Fastest").tag("none")
          Text("Fast").tag("low")
          Text("Deliberate").tag("medium")
        }.labelsHidden().fixedSize()
      }.padding(.vertical, 12)
      Divider()
      TextField("Custom instructions", text: $model.instructions, axis: .vertical)
        .textFieldStyle(.plain).lineLimit(2...6).padding(.vertical, 12)
    }
    SettingsGroup("Model services") {
      ForEach(["reasoning", "decision", "asr", "tts"], id: \.self) { role in
        if role != "reasoning" { Divider() }
        VStack(alignment: .leading, spacing: 3) {
          HStack {
            Text(
              ["asr": "Speech recognition", "tts": "Speech synthesis"][role] ?? role.capitalized
            )
            .fontWeight(.medium)
            if model.missing.contains(role) {
              Label("Key needed", systemImage: "exclamationmark.triangle").foregroundStyle(.orange)
            }
          }
          Text(model.endpoints[role] ?? "Offline").foregroundStyle(.secondary)
            .textSelection(.enabled).privacySensitive()
        }.padding(.vertical, 10)
      }
      Divider()
      HStack {
        Text("Relaunch Doppio after editing the configuration.").foregroundStyle(.secondary)
        Spacer()
        Button("Config…") {
          NSWorkspace.shared.activateFileViewerSelecting([model.bridge.configURL])
        }
      }.padding(.vertical, 12)
    }
    if model.active && !model.latency.isEmpty { Text(model.latency).foregroundStyle(.secondary) }
  }

  var body: some View {
    HStack(spacing: 0) {
      sidebar
      Rectangle().fill(.separator).frame(width: 1).ignoresSafeArea()
      VStack(alignment: .leading, spacing: 0) {
        Text(selected.rawValue).font(.title.bold())
          .padding(.horizontal, 26).padding(.top, 12).padding(.bottom, 16)
        ScrollView {
          VStack(alignment: .leading, spacing: 18) {
            switch selected {
            case .general: general
            case .desktop: desktop
            case .avatar: AvatarSettings(model: model)
            case .models: models
            case .permissions: PermissionsView(model: model)
            }
          }.frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 26).padding(.bottom, 20)
        }.id(selected)
      }.background(Color(nsColor: .windowBackgroundColor))
    }
    .frame(minWidth: 704, idealWidth: 764, minHeight: 480, idealHeight: 612)
    .background(Color(nsColor: .windowBackgroundColor))
  }
}
