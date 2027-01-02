import AppKit

/// Compiled only by --browser-check. Select only the newly launched child,
/// a top-level intercepted test document and an exact control. No fallback.
@MainActor enum BrowserCheck {
  static func run(_ root: String, _ pid: pid_t) -> Never {
    NSApp.setActivationPolicy(.accessory)
    Task { @MainActor in
      var stage = "access"
      do {
        guard DesktopAccess.current().complete else { throw Failure("access") }
        stage = "foreground"
        let deadline = ContinuousClock.now.advanced(by: .seconds(6))
        while ContinuousClock.now < deadline {
          if let surface = Surface.front(), surface.pid == pid, surface.app == Chrome.bundle {
            stage = "document"
            if let binding = ChromeBridge.Binding(surface),
              binding.url.absoluteString == "https://doppio.invalid/"
            {
              stage = "viewport"
              let point = CGPoint(x: binding.viewport.midX, y: binding.viewport.midY)
              guard
                var request = ChromeBridge.Request(
                  "press", page: binding.url, window: surface.bounds,
                  viewport: binding.viewport, point: point)
              else { break }
              request.name = "Toggle"
              stage = "prepare"
              let reply = try await ChromeBridge.execute(
                request, path: root + "/state/commands.sock"
              ) {
                stage = "recheck"
                return Surface.front() == surface && binding.matches(surface) && !InputEvidence.held
                  && DesktopAccess.current().complete
              } starting: {
                stage = "commit"
              }
              if reply.status == "verified", reply.effect == .expanded { stage = "verified" }
              break
            }
          }
          try await Task.sleep(for: .milliseconds(90))
        }
      } catch {}
      print("BROWSER_CHECK \(stage)")
      exit(stage == "verified" ? 0 : 1)
    }
    NSApp.run()
    exit(1)
  }
}
