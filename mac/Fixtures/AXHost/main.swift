import AppKit
import XCTest

// Standalone test identity for the per-app consent dialog. Only the bundled
// test and its disposable child are eligible. No command or path arguments.
let app = NSApplication.shared
app.setActivationPolicy(.regular)
app.finishLaunching()
app.activate()
let fixture = Bundle.main.bundleURL.appendingPathComponent("Contents/Helpers/Doppio AX Fixture.app")
let plugin = Bundle.main.builtInPlugInsURL!.appendingPathComponent("DoppioTests.xctest")
guard Bundle(url: fixture)?.bundleIdentifier == "org.doppio.tests.AXFixture",
  let tests = Bundle(url: plugin)
else { exit(2) }
try tests.loadAndReturnError()
guard let suite = NSClassFromString("DoppioTests.AXScanLiveTests") as? XCTestCase.Type else {
  exit(3)
}
setenv("DOPPIO_AX_FIXTURE", fixture.path, 1)
setenv(
  "DOPPIO_AX_PROMPT", CommandLine.arguments.contains("--request-fixture-access") ? "1" : "0", 1)
let selected = XCTestSuite(forTestCaseClass: suite).tests.filter {
  $0.name.contains("testDisposableProcess")
}
guard selected.count == 1, let test = selected.first else { exit(4) }
test.run()
if let result = test.testRun, result.executionCount == 1, result.hasSucceeded, result.skipCount == 0
{
  if ProcessInfo.processInfo.environment["DOPPIO_DUPLEX_CLIPS"] != nil {
    guard let duplex = NSClassFromString("DoppioTests.DuplexLiveTests") as? XCTestCase.Type
    else { exit(6) }
    let trial = XCTestSuite(forTestCaseClass: duplex)
    trial.run()
    guard let run = trial.testRun, run.executionCount > 0, run.hasSucceeded, run.skipCount == 0
    else { exit(7) }
  }
  print("AX fixture verified")
  exit(0)
}
print("AX fixture not verified")
exit(1)
