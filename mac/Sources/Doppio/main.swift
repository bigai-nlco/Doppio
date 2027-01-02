import AppKit
import SwiftUI

final class SessionPanel: NSPanel {
  override var canBecomeKey: Bool { true }
  override var canBecomeMain: Bool { false }

  func releaseCommandFocus() -> Bool {
    guard (firstResponder as? NSTextView)?.hasMarkedText() != true,
      makeFirstResponder(nil)
    else { return false }
    if isKeyWindow { resignKey() }
    return !isKeyWindow
  }
}

@MainActor final class App: NSObject, NSApplicationDelegate, NSWindowDelegate {
  let model: Companion
  let panel = SessionPanel(
    contentRect: NSRect(x: 0, y: 0, width: 261, height: 56),
    styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
  let overlay = NSPanel(
    contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered,
    defer: false)
  let subtitles = NSPanel(
    contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered,
    defer: false)
  private lazy var item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
  private lazy var pointerOverlay = PointerOverlay()
  private var dashboard: NSPanel?
  private var permissions: NSWindow?
  private var connected = false
  private var accessMonitor: Timer?
  private var barAnchor: BarAnchor = .center
  private var draggingBar = false

  init(model: Companion) {
    self.model = model
  }

  func applicationDidFinishLaunching(_ notification: Notification) {
    installMenu()
    for view in [panel, overlay, subtitles] {
      view.hidesOnDeactivate = false
      view.backgroundColor = .clear
      view.isOpaque = false
      view.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]
      view.isFloatingPanel = true
      view.level = .floating
    }
    overlay.ignoresMouseEvents = true
    subtitles.ignoresMouseEvents = true
    subtitles.hasShadow = false
    panel.level = .statusBar
    panel.hasShadow = false
    panel.delegate = self
    panel.becomesKeyOnlyIfNeeded = true
    panel.isMovableByWindowBackground = true
    let display = NSScreen.main?.visibleFrame ?? .zero
    panel.setFrameTopLeftPoint(
      NSPoint(x: display.midX - panel.frame.width / 2, y: display.maxY - 10))
    panel.contentView = NSHostingView(
      rootView: Bar(
        model: model,
        resize: { [weak self] size in
          DispatchQueue.main.async {
            guard let self, size.height > 0, size.width > 0 else { return }
            var frame = self.panel.frame
            if let screen = self.panel.screen?.visibleFrame, !self.draggingBar {
              frame.origin.x = self.barAnchor.left(in: screen, width: size.width)
            } else {
              frame.origin.x = frame.midX - size.width / 2
            }
            frame.origin.y = frame.maxY - size.height
            frame.size = size
            self.panel.setFrame(
              self.panel.constrainFrameRect(frame, to: self.panel.screen), display: true)
          }
        }))
    model.pointer.draw = { [weak self] sample in
      guard let self else { return }
      self.pointerOverlay.present(sample, chinese: self.model.chinese)
    }
    model.draw = { [weak self] marks, rect in
      guard let self else { return }
      let fallback = NSScreen.main?.visibleFrame ?? self.panel.screen?.visibleFrame ?? .zero
      self.present(
        marks.filter { !CaptionDisplay.owns($0) }, in: self.overlay, frame: rect ?? fallback)
      let display = CaptionDisplay.frame(
        for: rect, displays: NSScreen.screens.map(\.visibleFrame), fallback: fallback)
      let bar = self.panel.frame
      let occupied = CGRect(
        x: bar.minX - display.minX, y: display.maxY - bar.maxY, width: bar.width, height: bar.height
      )
      self.present(
        marks.filter(CaptionDisplay.owns), in: self.subtitles, frame: display,
        avoiding: self.panel.isVisible ? occupied : nil)
    }
    model.toggle = { [weak self] in self?.toggle() }
    model.releaseCommandFocus = { [weak self] in self?.panel.releaseCommandFocus() == true }
    model.uncover = { [weak self] points in
      guard let self, self.panel.isVisible, !self.draggingBar, !self.panel.isKeyWindow,
        let screen = self.panel.screen?.visibleFrame, let top = NSScreen.screens.first?.frame.maxY
      else { return }
      let local = points.map { CGPoint(x: $0.x, y: top - $0.y) }
      let frame = self.panel.frame
      guard let anchor = BarAnchor.avoiding(local, bar: frame, in: screen) else { return }
      self.barAnchor = anchor
      self.panel.setFrameOrigin(
        CGPoint(x: anchor.left(in: screen, width: frame.width), y: frame.minY))
    }
    model.openSettings = { [weak self] in self?.showDashboard($0) }
    model.closeSettings = { [weak self] in self?.dashboard?.close() }
    model.openPermissions = { [weak self] in self?.showPermissions() }
    item.button?.image =
      doppioMenuImage()
      ?? NSImage(
        systemSymbolName: "computermouse.fill", accessibilityDescription: "Doppio")
    item.button?.toolTip = "Doppio"
    for event in [
      NSWorkspace.willSleepNotification, NSWorkspace.sessionDidResignActiveNotification,
      NSWorkspace.screensDidSleepNotification,
    ] {
      NSWorkspace.shared.notificationCenter.addObserver(
        self, selector: #selector(suspend), name: event, object: nil)
    }
    DistributedNotificationCenter.default().addObserver(
      self, selector: #selector(suspend),
      name: Notification.Name("com.apple.screenIsLocked"), object: nil)
    NotificationCenter.default.addObserver(
      self, selector: #selector(suspend),
      name: NSApplication.didChangeScreenParametersNotification, object: nil)
    finishSetup()
    item.menu = makeStatusMenu()
    // The bar and dashboard are nonactivating panels, so an application
    // activation notification alone can miss a change in System Settings.
    accessMonitor = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
      Task { @MainActor in
        guard let self, self.model.checkDesktopAccess() else { return }
        if self.permissions != nil { self.finishSetup() }
        if self.panel.isVisible { self.model.startIfReady() }
      }
    }
  }

  func applicationDidBecomeActive(_ notification: Notification) {
    if accessMonitor != nil { model.checkDesktopAccess() }
  }

  private func finishSetup() {
    guard model.checkDesktopAccess() else { return }
    permissions?.close()
    panel.orderFrontRegardless()
    if connected {
      model.monitor()
    } else {
      connected = true
      model.prepareDesktopLaunch()
      model.connect()
    }
  }

  private func canShowControls() -> Bool {
    if let permissions {
      NSApp.activate()
      permissions.makeKeyAndOrderFront(nil)
      return false
    }
    return model.checkDesktopAccess()
  }

  private func installMenu() {
    let main = NSMenu()
    let app = NSMenu()
    main.addItem(withTitle: "", action: nil, keyEquivalent: "").submenu = app
    app.addItem(withTitle: "Settings…", action: #selector(showSettings), keyEquivalent: ",")
      .target = self
    app.addItem(.separator())
    app.addItem(
      withTitle: "Quit Doppio", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")

    let file = NSMenu(title: "File")
    main.addItem(withTitle: "", action: nil, keyEquivalent: "").submenu = file
    file.addItem(
      withTitle: "Close Window", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
    let edit = NSMenu(title: "Edit")
    main.addItem(withTitle: "", action: nil, keyEquivalent: "").submenu = edit
    edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
    edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
    edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
    edit.addItem(
      withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
    NSApp.mainMenu = main
  }

  private func showDashboard(_ tab: SettingsTab) {
    guard canShowControls() else { return }
    panel.orderFrontRegardless()
    if let dashboard, tab == .general {
      dashboard.makeKeyAndOrderFront(nil)
      return
    }
    let window = dashboard ?? SettingsWindows.dashboard(model: model, tab: tab)
    if dashboard != nil {
      window.contentView = NSHostingView(rootView: SettingsDashboard(model: model, selected: tab))
    }
    window.delegate = self
    if dashboard == nil { window.center() }
    dashboard = window
    window.makeKeyAndOrderFront(nil)
  }

  private func showPermissions() {
    guard permissions == nil else { return }
    dashboard?.close()
    panel.orderOut(nil)
    let window = SettingsWindows.permissions(model: model)
    window.delegate = self
    window.center()
    permissions = window
    NSApp.activate()
    window.makeKeyAndOrderFront(nil)
  }

  func windowWillClose(_ notification: Notification) {
    guard let window = notification.object as? NSWindow else { return }
    if window === dashboard {
      dashboard = nil
      if model.desktopAccess.complete { panel.orderFrontRegardless() }
    }
    if window === permissions { permissions = nil }
  }
  private func present(_ items: [Message], in host: NSPanel, frame: CGRect, avoiding: CGRect? = nil)
  {
    guard !items.isEmpty, !frame.isEmpty else {
      host.orderOut(nil)
      host.contentView = nil
      return
    }
    host.setFrame(frame, display: true)
    let marks = Marks(items: items, avoiding: avoiding)
    if let view = host.contentView as? NSHostingView<Marks> {
      view.rootView = marks
    } else {
      host.contentView = NSHostingView(rootView: marks)
    }
    host.orderFrontRegardless()
  }
  func windowDidEndLiveResize(_ notification: Notification) {
    if notification.object as? NSWindow === panel { snap() }
  }
  func windowDidMove(_ notification: Notification) {
    if notification.object as? NSWindow === panel && NSEvent.pressedMouseButtons != 0 {
      draggingBar = true
      NSObject.cancelPreviousPerformRequests(
        withTarget: self, selector: #selector(snap), object: nil)
      perform(#selector(snap), with: nil, afterDelay: 0.25)
    }
  }
  @objc func snap() {
    if NSEvent.pressedMouseButtons != 0 {
      perform(#selector(snap), with: nil, afterDelay: 0.15)
      return
    }
    draggingBar = false
    guard let screen = panel.screen?.visibleFrame else { return }
    barAnchor = BarAnchor.nearest(to: panel.frame, in: screen)
    panel.setFrameTopLeftPoint(
      NSPoint(x: barAnchor.left(in: screen, width: panel.frame.width), y: screen.maxY))
  }
  func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool
  {
    guard canShowControls() else { return false }
    panel.orderFrontRegardless()
    return true
  }
  func applicationDockMenu(_ sender: NSApplication) -> NSMenu? {
    guard permissions == nil else { return nil }
    let menu = NSMenu()
    for (title, action) in [
      ("Show or hide", #selector(toggle)), ("Settings…", #selector(showSettings)),
      ("Stop", #selector(endSession)),
    ] {
      let entry = menu.addItem(withTitle: title, action: action, keyEquivalent: "")
      entry.target = self
    }
    return menu
  }
  @objc func showSettings() {
    showDashboard(.general)
  }
  @objc func endSession() { model.stop() }
  // Bind the action the user saw when opening the menu. A late Pause must
  // never resume capture if the session was suspended while the menu was open.
  @objc private func pauseDoppio() {
    guard model.canPause else { return }
    model.pause()
  }
  @objc private func resumeDoppio() {
    guard model.paused, !model.canPause, model.ready, canShowControls() else { return }
    panel.orderFrontRegardless()
    model.start(closePreferences: false)
  }
  @objc func suspend() {
    model.suspend("Session suspended")
  }
  private var controlsVisible: Bool { panel.isVisible || dashboard?.isVisible == true }
  @objc private func hide() {
    model.suspend()
    dashboard?.close()
    panel.orderOut(nil)
  }
  @objc private func show() {
    guard canShowControls() else { return }
    panel.orderFrontRegardless()
  }
  @objc func toggle() {
    if controlsVisible { hide() } else { show() }
  }
  func applicationWillTerminate(_ note: Notification) {
    accessMonitor?.invalidate()
    if connected { model.quit() }
  }
}

extension App: NSMenuDelegate {
  func makeStatusMenu() -> NSMenu {
    let menu = NSMenu(title: "Doppio")
    menu.autoenablesItems = false
    menu.delegate = self
    menuNeedsUpdate(menu)
    return menu
  }

  func menuNeedsUpdate(_ menu: NSMenu) {
    menu.removeAllItems()
    @discardableResult func add(
      _ title: String, _ symbol: String, _ action: Selector, key: String = ""
    ) -> NSMenuItem {
      let entry = menu.addItem(withTitle: title, action: action, keyEquivalent: key)
      entry.image = NSImage(systemSymbolName: symbol, accessibilityDescription: nil)
      entry.target = self
      return entry
    }

    let setupComplete = permissions == nil && model.desktopAccess.complete
    add("Settings…", "gearshape", #selector(showSettings), key: ",").isEnabled = setupComplete
    if setupComplete && model.canPause {
      add("Pause Doppio", "pause.fill", #selector(pauseDoppio))
    } else if setupComplete && model.paused {
      add("Resume Doppio", "play.fill", #selector(resumeDoppio)).isEnabled = model.ready
    }
    if setupComplete && controlsVisible {
      add("Hide Doppio", "eye.slash", #selector(hide))
    } else {
      add("Show Doppio", "eye", #selector(show))
    }
    menu.addItem(.separator())
    add("Quit Doppio", "power", #selector(NSApplication.terminate(_:)), key: "q").target = NSApp
  }

}

MainActor.assumeIsolated {
  let application = NSApplication.shared
  if CommandLine.arguments.contains("--audio-check"),
    let flag = CommandLine.arguments.firstIndex(of: "--diagnostic-owner"),
    flag + 1 < CommandLine.arguments.count
  {
    let owner = CommandLine.arguments[flag + 1]
    // A cancelled diagnostic must release its audio devices.
    Timer.scheduledTimer(withTimeInterval: 0.25, repeats: true) { timer in
      if !FileManager.default.fileExists(atPath: owner) {
        timer.invalidate()
        exit(1)
      }
    }
  }
  if CommandLine.arguments.contains("--audio-check") {
    AudioCheck.start()
    application.run()
    exit(0)
  }
  if CommandLine.arguments.count == 3 && CommandLine.arguments[1] == "--render-icon" {
    let view = DoppioAppIcon()
    if let image = ImageRenderer(content: view).cgImage,
      let data = NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:])
    {
      try! data.write(to: URL(fileURLWithPath: CommandLine.arguments[2]))
      exit(0)
    }
    exit(1)
  }
  application.setActivationPolicy(.regular)
  let delegate = App(model: Companion())
  application.delegate = delegate
  withExtendedLifetime(delegate) { application.run() }
}
