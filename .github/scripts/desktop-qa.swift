import AppKit
import CoreGraphics
import Foundation

guard ProcessInfo.processInfo.environment["GITHUB_ACTIONS"] == "true", CommandLine.arguments.count == 3,
      let pid = Int32(CommandLine.arguments[1]), let app = NSRunningApplication(processIdentifier: pid),
      app.bundleIdentifier == "com.tntlikely.panwatch.desktop" else { exit(2) }
if CommandLine.arguments[2] == "quit" {
    exit(app.terminate() ? 0 : 4)
}
guard CGPreflightPostEventAccess() else { print("no-input-permission"); exit(0) }
let credentials = readLine()!.split(separator: " ")
guard credentials.count == 2 else { exit(3) }
_ = app.activate(options: [.activateAllWindows])
Thread.sleep(forTimeInterval: 0.5)
guard app.isActive else { print("app-inactive"); exit(0) }
func key(_ code: CGKeyCode) {
    for down in [true, false] {
        let event = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: down)!
        event.postToPid(pid)
        Thread.sleep(forTimeInterval: 0.04)
    }
}
let codes = Array("asdfhgzxcv-bqweryt-123465=97-80]ou[ip-lj-k-nm")
func type(_ string: Substring) {
    for letter in string { key(CGKeyCode(codes.firstIndex(of: letter)!)) }
}
type(credentials[0])
key(48)
type(credentials[1])
key(36)
print("native-input-delivered")
