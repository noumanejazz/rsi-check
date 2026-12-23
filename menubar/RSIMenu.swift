// RSI Alert menu bar icon (macOS). Built and installed by ../menubar.sh, which ./start.sh runs; see README.
// One job: a click runs ./stop.sh when the website is running, ./start.sh when it is not. Nothing else.
//   Left click:               toggle (the icon is dimmed while the website is off).
//   Right click / Ctrl-click: a single "Quit" item (this icon only; the website is not touched).
// The repo folder and the PATH for the scripts come from Info.plist (RSIAlertDir, RSIAlertPath), written by menubar.sh.
import AppKit

let webLabel = "com.chnoumanejaz.rsiweb"

/// True when launchd has the website loaded in this user's GUI session (the same check start.sh and stop.sh use).
func websiteLoaded() -> Bool {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/bin/launchctl")
    p.arguments = ["print", "gui/\(getuid())/\(webLabel)"]
    p.standardOutput = FileHandle.nullDevice
    p.standardError = FileHandle.nullDevice
    do { try p.run() } catch { return false }
    p.waitUntilExit()
    return p.terminationStatus == 0
}

final class Controller: NSObject, NSApplicationDelegate {
    let dir: String
    let childPath: String
    let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    var running = false
    var busy = false
    var timer: Timer?

    override init() {
        let info = Bundle.main.infoDictionary ?? [:]
        dir = info["RSIAlertDir"] as? String ?? ""
        childPath = info["RSIAlertPath"] as? String ?? "/usr/bin:/bin:/usr/sbin:/sbin"
        super.init()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        if let button = item.button {
            button.target = self
            button.action = #selector(clicked(_:))
            button.sendAction(on: [.leftMouseUp, .rightMouseUp])
        }
        refresh()
        timer = Timer.scheduledTimer(withTimeInterval: 3, repeats: true) { [weak self] _ in self?.refresh() }
    }

    func refresh() {
        if !busy { running = websiteLoaded() }
        draw()
    }

    func draw() {
        guard let button = item.button else { return }
        let name = busy ? "ellipsis.circle" : "chart.line.uptrend.xyaxis"
        let image = NSImage(systemSymbolName: name, accessibilityDescription: "RSI Alert")
        image?.isTemplate = true
        button.image = image
        if image == nil { button.title = "RSI" }   // no SF Symbols: plain text still works
        button.appearsDisabled = !running && !busy
        let words = busy ? (running ? "Stopping RSI Alert..." : "Starting RSI Alert...")
                         : (running ? "RSI Alert is running. Click to stop it" : "RSI Alert is off. Click to start it")
        button.toolTip = words
        button.setAccessibilityLabel(words)
    }

    @objc func clicked(_ sender: NSStatusBarButton) {
        let event = NSApp.currentEvent
        if event?.type == .rightMouseUp || event?.modifierFlags.contains(.control) == true {
            let menu = NSMenu()
            menu.addItem(withTitle: "Quit", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "")
            item.menu = menu
            item.button?.performClick(nil)
            item.menu = nil
            return
        }
        toggle()
    }

    func toggle() {
        if busy { return }
        let script = running ? "stop.sh" : "start.sh"
        busy = true
        draw()
        DispatchQueue.global().async {
            let (status, output) = self.run(script)
            DispatchQueue.main.async {
                self.busy = false
                self.refresh()
                if status != 0 { self.failed(script, output) }
            }
        }
    }

    /// Runs the repo's script like Terminal would, but with no terminal: the scripts then never wait for a password.
    func run(_ script: String) -> (Int32, String) {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/bash")
        p.arguments = ["\(dir)/\(script)"]
        p.currentDirectoryURL = URL(fileURLWithPath: dir)
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = childPath
        p.environment = env
        p.standardInput = FileHandle.nullDevice
        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = pipe
        do { try p.run() } catch { return (127, "could not run \(script): \(error.localizedDescription)") }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        return (p.terminationStatus, String(decoding: data, as: UTF8.self))
    }

    func failed(_ script: String, _ output: String) {
        let lines = output.split(separator: "\n").suffix(6).joined(separator: "\n")
        let alert = NSAlert()
        alert.messageText = "./\(script) did not finish"
        alert.informativeText = (lines.isEmpty ? "No output." : lines) + "\n\nRun ./\(script) in Terminal to see everything."
        alert.alertStyle = .warning
        NSApp.activate(ignoringOtherApps: true)
        alert.runModal()
    }
}

let app = NSApplication.shared
let controller = Controller()
app.delegate = controller
app.setActivationPolicy(.accessory)
app.run()
