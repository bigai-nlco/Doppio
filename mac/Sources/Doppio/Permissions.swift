import AVFoundation
import AppKit
import SwiftUI

/// A snapshot for presentation and start checks. Dispatch still checks the live OS grants.
struct DesktopAccess: Equatable {
  let accessibility: Bool
  let screenRecording: Bool

  static func current() -> Self {
    Self(accessibility: AXIsProcessTrusted(), screenRecording: CGPreflightScreenCaptureAccess())
  }

  /// On recent macOS, general AX trust can mean access to only one unrelated app.
  /// Check the actual destination at the point of use. Never prompt from a scan.
  static func canControl(_ bundle: String) -> Bool {
    guard Surface.permitsApplication(bundle) else { return false }
    #if compiler(>=6.4.4)
      if #available(macOS 27.3, *) {
        let key = kAXTrustedCheckOptionTargetBundleIdentifier as String
        return AXIsProcessTrustedWithOptions([key: bundle] as CFDictionary)
      }
    #endif
    return AXIsProcessTrusted()
  }

  var complete: Bool { accessibility && screenRecording }
  var grantedCount: Int { [accessibility, screenRecording].filter { $0 }.count }
}

enum PrivacyPane: String {
  case accessibility = "Privacy_Accessibility"
  case screenRecording = "Privacy_ScreenCapture"
  case microphone = "Privacy_Microphone"

  var url: URL {
    URL(
      string: "x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?\(rawValue)")!
  }

  /// Only a user's click can register Doppio for a missing grant. macOS owns
  /// the actual switches and any authentication, including revocation.
  @MainActor func open() -> Bool {
    switch self {
    case .accessibility where !AXIsProcessTrusted():
      let key = kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String
      AXIsProcessTrustedWithOptions([key: true] as CFDictionary)
    case .screenRecording where !CGPreflightScreenCaptureAccess():
      if CGRequestScreenCaptureAccess() { return true }
    default: break
    }
    return NSWorkspace.shared.open(url)
  }
}

struct PermissionsView: View {
  @ObservedObject var model: Companion
  var setup = false
  private var access: DesktopAccess { model.desktopAccess }
  @State private var failedToOpen = false
  @State private var microphone = AVAuthorizationStatus.notDetermined

  private func manage(_ pane: PrivacyPane) {
    if model.active { model.pause("Paused to change permissions") }
    failedToOpen = !pane.open()
    model.checkDesktopAccess()
  }

  private func permission(
    _ title: String, subtitle: String, icon: String, color: Color,
    pane: PrivacyPane, granted: Bool
  ) -> some View {
    // Never optimistically flip the switch or persist an authorization in defaults.
    Toggle(isOn: Binding(get: { granted }, set: { _ in manage(pane) })) {
      HStack(spacing: 12) {
        SettingsIcon(symbol: icon, color: color, size: 32)
        SettingLabel(title: title, subtitle: subtitle)
      }
    }
    .toggleStyle(.switch)
    .help("Manage \(title) in System Settings")
    .accessibilityLabel(title)
    .accessibilityHint("\(subtitle) Opens Privacy & Security in System Settings.")
    .padding(.vertical, 14)
  }

  private var desktop: some View {
    SettingsGroup {
      permission(
        "Accessibility", subtitle: "Lets Doppio click, type, and scroll in apps.",
        icon: "accessibility", color: .blue, pane: .accessibility, granted: access.accessibility)
      Divider().padding(.leading, 44)
      permission(
        "Screen & System Audio Recording",
        subtitle: "Lets Doppio see the task window. System audio stays off.",
        icon: "rectangle.dashed.badge.record", color: .purple, pane: .screenRecording,
        granted: access.screenRecording)
    }
  }

  private var microphoneDescription: String {
    switch microphone {
    case .authorized: return "Allowed. Click the microphone in the bar to start or stop listening."
    case .denied: return "Access denied. You can still type requests."
    case .restricted: return "Access restricted on this Mac. You can still type requests."
    default: return "macOS asks when you first start voice input. You can always type."
    }
  }

  var body: some View {
    VStack(alignment: .leading, spacing: 16) {
      if setup {
        VStack(spacing: 8) {
          AppBadge(size: 60)
          Text("Allow desktop access").font(.title.bold())
          Text(
            "After setup Doppio starts sharing one task window automatically.\nThe microphone stays off until you click it."
          )
          .multilineTextAlignment(.center).foregroundStyle(.secondary)
        }.frame(maxWidth: .infinity)
      } else {
        Text("Required to use Doppio").font(.headline)
      }

      desktop
      if failedToOpen {
        Label(
          "Open System Settings → Privacy & Security to change access.",
          systemImage: "exclamationmark.triangle"
        )
        .foregroundStyle(.secondary)
      } else {
        Text(
          access.complete
            ? "Both permissions are allowed. To stop sharing and listening, choose Pause Doppio from the menu bar."
            : "Select a switch, then turn on Doppio in System Settings. Authenticate there if asked. If a change doesn’t appear, quit and reopen Doppio."
        )
        .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
      }

      if setup {
        HStack {
          Label(
            "\(access.grantedCount) of 2 allowed",
            systemImage: access.complete ? "checkmark.circle.fill" : "lock.shield"
          ).foregroundStyle(.secondary)
          Spacer()
          Button("Quit Doppio") { NSApp.terminate(nil) }
        }.padding(.top, 8)
      } else {
        Text("Optional").font(.headline).padding(.top, 8)
        SettingsGroup {
          HStack(spacing: 12) {
            SettingsIcon(symbol: "mic.fill", color: .orange, size: 32)
            SettingLabel(title: "Microphone", subtitle: microphoneDescription)
            Spacer()
            if microphone != .notDetermined {
              Button("System Settings…") { manage(.microphone) }
            }
          }.padding(.vertical, 14)
        }
      }
    }
    .task {
      guard !setup else { return }
      while !Task.isCancelled {
        microphone = AVCaptureDevice.authorizationStatus(for: .audio)
        try? await Task.sleep(for: .seconds(2))
      }
    }
  }
}
