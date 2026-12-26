import SwiftUI

private func rgb(_ value: Int) -> Color {
  Color(
    red: Double(value >> 16) / 255, green: Double((value >> 8) & 255) / 255,
    blue: Double(value & 255) / 255)
}

private struct Glass: View {
  let voice: Bool
  var badge = false
  @Environment(\.colorScheme) var scheme
  var body: some View {
    let dark = scheme == .dark
    let palette =
      badge
      ? (dark ? [0x424449, 0x46484c] : [0xb5b5b6, 0xbdbdbd])
      : (voice
        ? (dark
          ? [0x365675, 0x304f71, 0x354d71, 0x484e7a] : [0xa4c2d5, 0x97b9cd, 0x96afcb, 0xa7b4cf])
        : (dark
          ? [0x344650, 0x384950, 0x3c4249, 0x46484f] : [0xa2b4ba, 0xa4b6bb, 0xadb5b7, 0xb7b8b9]))
    let rim =
      voice ? [0xcae0f7, 0x99b6d5, 0x788994, 0xd4deee] : [0xebfeff, 0xb6bdc0, 0x8c9194, 0xdededd]
    Capsule().fill(.ultraThinMaterial)
      .overlay(
        Capsule().fill(
          LinearGradient(colors: palette.map(rgb), startPoint: .top, endPoint: .bottom)
        ).opacity(0.88)
      )
      .overlay(
        Capsule().inset(by: 1.6).stroke(.white.opacity(dark ? 0.15 : 0.44), lineWidth: 1.7).blur(
          radius: 1.5)
      )
      .overlay(
        Capsule().strokeBorder(
          LinearGradient(colors: rim.map(rgb), startPoint: .top, endPoint: .bottom), lineWidth: 0.7)
      )
      .clipShape(Capsule())
      .shadow(color: .black.opacity(0.16), radius: 5, y: 2)
  }
}

struct Bar: View {
  @State private var showingTasks = false
  @ObservedObject var model: Companion
  var resize: (CGSize) -> Void
  private var folded: Bool {
    model.active && model.compact && model.review == nil && !model.waitingToPresent
  }
  private var mascot: Mascot {
    Mascot(state: model.avatarState, energy: model.avatarEnergy, avatar: model.avatars.selected)
  }
  private var attached: Bool {
    model.review != nil || !model.reply.isEmpty || model.waitingToPresent
      || alert
  }
  private var alert: Bool {
    ![
      "Ready when you are", "Starting…", "Paused", "Stopped", "Ready", "Listening", "Thinking…",
      "Listening…",
    ].contains(model.status)
  }

  private var inputPrompt: String {
    if model.review != nil { return model.listening ? "Talk or click to type" : "Click to type" }
    if model.paused { return "Paused · Type a task" }
    return model.listening ? "Talk or type" : "Control computer"
  }

  private var sharingBadge: some View {
    let window =
      model.scope.isEmpty
      ? "Connecting…" : model.scope + (model.control ? " · Control" : " · View")
    return Label(window, systemImage: "rectangle.dashed.badge.record")
      .lineLimit(1)
      .font(.system(size: 10, weight: .medium))
      .foregroundStyle(.white).padding(.horizontal, 10).frame(height: 24)
      .background(.black.opacity(0.68), in: Capsule())
      .accessibilityLabel("Screen sharing")
      .accessibilityValue(Text(verbatim: window))
      .accessibilityHint(Text(verbatim: model.overlayDescription))
  }

  private func stopButton(_ small: Bool) -> some View {
    Button {
      model.cancelTask()
    } label: {
      Circle().fill(.white).frame(width: small ? 16 : 24, height: small ? 16 : 24)
        .overlay(
          RoundedRectangle(cornerRadius: small ? 1.4 : 2)
            .fill(rgb(small ? 0xa9aaaf : 0x829fba)).frame(
              width: small ? 6 : 9, height: small ? 6 : 9))
    }.buttonStyle(.plain)
      .help(
        (model.waitingForStart || model.automaticStartPending)
          ? "Cancel start · ⌘." : "Stop task · ⌘."
      )
      .accessibilityLabel(
        (model.waitingForStart || model.automaticStartPending) ? "Cancel start" : "Stop task"
      )
      .keyboardShortcut(".", modifiers: .command)
  }

  private var compact: some View {
    VStack(spacing: 0) {
      Button {
        model.compact = false
      } label: {
        mascot
          .frame(width: 45, height: 45)
          .frame(width: 54, height: 54)
          .background(
            Circle().fill(DoppioMouse.paper)
              .shadow(color: .black.opacity(0.16), radius: 4, y: 2))
      }.buttonStyle(.plain).accessibilityLabel("Open Talk or type")
      HStack(spacing: 7) {
        Button(model.avatarState.title) { model.compact = false }.buttonStyle(.plain)
          .font(.system(size: 12, weight: .medium)).foregroundStyle(.white)
        stopButton(true)
      }.frame(width: 89, height: 28).background(Glass(voice: false, badge: true))
    }
  }

  private var wave: some View {
    HStack(spacing: 2.4) {
      ForEach(0..<4, id: \.self) { i in
        Capsule().fill(.white.opacity(0.94)).frame(
          width: 1.6,
          height: 3 + model.level * Double([6, 14, 11, 5][i])
        ).animation(.linear(duration: 0.08), value: model.level)
      }
    }.frame(width: 24, height: 26)
  }

  private var expanded: some View {
    HStack(spacing: 6) {
      if model.active
        && (model.busy || model.playbackLevel != nil || model.review != nil)
      {
        Button {
          model.compact = true
        } label: {
          mascot.frame(width: 28, height: 28)
        }.buttonStyle(.plain).help(model.avatarState.title)
          .disabled(model.review != nil)
      }
      CommandField(
        text: $model.draft, prompt: inputPrompt,
        label: model.paused ? "Paused. Submit a task to resume sharing." : "Task",
        keepFocus: model.keepFocus && model.review == nil, submit: model.submit
      ).frame(maxWidth: .infinity)
      Button {
        showingTasks.toggle()
      } label: {
        Image(systemName: "checklist").frame(width: 22, height: 26)
      }.buttonStyle(.plain).accessibilityLabel("Tasks").help("Tasks")
        .popover(isPresented: $showingTasks) {
          TaskPanel(model: model, notes: model.taskNotes)
        }
      if model.waitingForStart {
        ProgressView().controlSize(.small).accessibilityLabel("Starting Doppio")
      } else {
        if !model.draft.isEmpty {
          Button {
            model.submit()
          } label: {
            Image(systemName: "arrow.up.circle.fill").font(.system(size: 22))
          }.buttonStyle(.plain).accessibilityLabel("Send").help("Send")
        }
        Button {
          model.toggleMic()
        } label: {
          if model.listening {
            wave
          } else {
            Image(systemName: "mic").font(.system(size: 15, weight: .medium)).frame(
              width: 24, height: 26)
          }
        }.buttonStyle(.plain).accessibilityLabel(
          model.listening ? "Stop listening" : "Connect microphone"
        )
        .help("Toggle microphone · ⌘D").keyboardShortcut("d", modifiers: .command)
      }
      if model.active || model.waitingForStart || model.automaticStartPending { stopButton(false) }
    }.padding(.leading, 14.5).padding(.trailing, 6.5)
      .foregroundStyle(.white).frame(width: 241, height: 36)
      .background {
        Glass(voice: model.listening || model.busy)
          .onTapGesture(count: 2) { if model.active { model.compact = true } }
      }
  }

  @ViewBuilder private var detail: some View {
    VStack(alignment: .leading, spacing: 8) {
      if model.waitingToPresent {
        Button("Bring forward and continue") { model.continuePresentation() }
          .controlSize(.small)
      }
      if alert {
        Text(model.status).font(.callout).foregroundStyle(.secondary).fixedSize(
          horizontal: false, vertical: true)
      }
      if !model.reply.isEmpty && model.review == nil {
        ScrollView {
          Text(model.reply).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
        }
        .frame(height: min(126, CGFloat(24 + model.reply.count / 36 * 18)))
        Button("Dismiss") { model.reply = "" }.controlSize(.small)
      }
      if let review = model.review, let confirmation = model.confirmation {
        Text(verbatim: confirmation.question).fontWeight(.medium)
          .fixedSize(horizontal: false, vertical: true)
        ScrollView {
          Text(verbatim: review.preview).font(.callout).foregroundStyle(.secondary)
            .frame(maxWidth: .infinity, alignment: .leading).privacySensitive()
        }.frame(
          height: min(
            110,
            CGFloat(
              20 * (review.preview.count / 38 + review.preview.components(separatedBy: "\n").count))
          ))
        Text(verbatim: confirmation.hint).font(.callout)
          .fixedSize(horizontal: false, vertical: true)
        HStack {
          Button("Cancel") { model.respond(to: review.token, approve: false) }
          Spacer()
          Button(confirmation.actionLabel) { model.respond(to: review.token, approve: true) }
            .disabled(!model.canApproveReview)
        }.id(review.token)
      }
    }.padding(14).frame(width: 348).background(
      .regularMaterial, in: RoundedRectangle(cornerRadius: 18)
    )
    .overlay(RoundedRectangle(cornerRadius: 18).strokeBorder(.white.opacity(0.28)))
  }

  var body: some View {
    VStack(spacing: 6) {
      Group { if folded { compact } else { expanded } }
      if model.active { sharingBadge }
      if attached { detail }
    }.fixedSize().padding(10)
      .background(
        GeometryReader { geo in
          Color.clear.onAppear { resize(geo.size) }
            .onChange(of: geo.size) { _, size in resize(size) }
        })
  }
}
