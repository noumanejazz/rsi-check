// RSI Alert menu bar icon (macOS). Built and installed by ../menubar.sh; see README.
//   Left click:               status, interval, lid-closed server mode on/off, logs, quit (the menu).
//   Right click / Ctrl-click: start the RSI alerts (install.sh with the chosen interval, 5 min by default) or stop
//                             everything (uninstall.sh: the RSI job and lid-closed server mode).
//   RSIMenu --askpass:       sudo's password dialog (SUDO_ASKPASS) when server-mode.sh runs from the menu.
// The repo folder and the PATH for the scripts come from Info.plist (RSIAlertDir, RSIAlertPath), written by menubar.sh.
import AppKit

let rsiLabel = "com.chnoumanejaz.rsialert"
let lidwatchLabel = "com.chnoumanejaz.lidwatch"
let defaultIntervalSeconds = 300                     // 5 min until an interval is chosen in the menu
let intervalChoices = [60, 120, 300, 600, 900, 1800, 3600]
let maxAlertLines = 15

func describe(seconds s: Int) -> String {
    if s == 86400 { return "1 day" }
    if s % 3600 == 0 { return "\(s / 3600) h" }
    if s % 60 == 0 { return "\(s / 60) min" }
    return "\(s) sec"
}

/// True when launchd has the job loaded in this user's GUI session (same check as the shell scripts).
func launchdLoaded(_ label: String) -> Bool {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/bin/launchctl")
    p.arguments = ["print", "gui/\(getuid())/\(label)"]
    p.standardOutput = FileHandle.nullDevice
    p.standardError = FileHandle.nullDevice
    do { try p.run() } catch { return false }
    p.waitUntilExit()
    return p.terminationStatus == 0
}

/// A lid exists when the power-management root domain reports AppleClamshellState (MacBooks only).
func macHasLid() -> Bool {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/usr/sbin/ioreg")
    p.arguments = ["-r", "-k", "AppleClamshellState", "-d", "1"]
    let pipe = Pipe()
    p.standardOutput = pipe
    p.standardError = FileHandle.nullDevice
    do { try p.run() } catch { return false }
    let data = pipe.fileHandleForReading.readDataToEndOfFile()
    p.waitUntilExit()
    return String(decoding: data, as: UTF8.self).contains("AppleClamshellState")
}

func timestamp() -> String {
    let f = DateFormatter()
    f.dateFormat = "yyyy-MM-dd HH:mm:ss"
    return f.string(from: Date())
}

final class Controller: NSObject, NSApplicationDelegate {
    let dir: String
    let childPath: String
    let hasLid: Bool
    let statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    var busy: String?
    var alertsOn = false
    var serverOn = false
    var runningInterval: Int?
    var timer: Timer?

    override init() {
        let info = Bundle.main.infoDictionary ?? [:]
        dir = info["RSIAlertDir"] as? String ?? ""
        childPath = info["RSIAlertPath"] as? String ?? "/usr/bin:/bin:/usr/sbin:/sbin"
        hasLid = macHasLid()
        super.init()
    }

    /// The interval every start uses: the one last chosen in the menu, 5 min until then.
    var preferredInterval: Int {
        get {
            let v = UserDefaults.standard.integer(forKey: "intervalSeconds")
            return v > 0 ? v : defaultIntervalSeconds
        }
        set { UserDefaults.standard.set(newValue, forKey: "intervalSeconds") }
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        guard !dir.isEmpty, FileManager.default.fileExists(atPath: dir + "/install.sh") else {
            showAlert("RSI Alert menu bar icon", "The rsi-alert folder was not found (\(dir)).\n"
                      + "Run ./menubar.sh on again from the repo folder.")
            exit(0)   // 0, so launchd does not restart it in a loop
        }
        if let button = statusItem.button {
            button.target = self
            button.action = #selector(clicked(_:))
            button.sendAction(on: [.leftMouseUp, .rightMouseUp])
        }
        refresh()
        // Picks up changes made from Terminal (./install.sh, ./uninstall.sh, ./server-mode.sh).
        timer = Timer.scheduledTimer(withTimeInterval: 10, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.refresh() }
        }
    }

    // MARK: state and icon

    func refresh() {
        alertsOn = launchdLoaded(rsiLabel)
        serverOn = launchdLoaded(lidwatchLabel)
            || FileManager.default.fileExists(atPath: dir + "/.server-mode-backup")
        runningInterval = alertsOn ? installedInterval() : nil
        updateIcon()
    }

    func installedInterval() -> Int? {
        let path = NSHomeDirectory() + "/Library/LaunchAgents/\(rsiLabel).plist"
        return (NSDictionary(contentsOfFile: path)?["StartInterval"] as? NSNumber)?.intValue
    }

    func updateIcon() {
        guard let button = statusItem.button else { return }
        let symbol: String
        var tip: String
        if let b = busy {
            symbol = "hourglass"
            tip = b
        } else if alertsOn {
            symbol = serverOn ? "chart.line.uptrend.xyaxis.circle.fill" : "chart.line.uptrend.xyaxis"
            tip = "RSI alerts running every \(describe(seconds: runningInterval ?? preferredInterval))."
            tip += serverOn ? " Right-click to stop (server mode too)." : " Right-click to stop."
        } else {
            symbol = "chart.line.flattrend.xyaxis"
            tip = "RSI alerts stopped. Right-click to start every \(describe(seconds: preferredInterval))."
        }
        if hasLid { tip += "\nServer mode: " + (serverOn ? "on" : "off") }
        tip += "\nClick for the menu."
        if let image = NSImage(systemSymbolName: symbol, accessibilityDescription: "RSI Alert") {
            image.isTemplate = true
            button.image = image
            button.title = ""
        } else {
            button.image = nil
            button.title = alertsOn ? "RSI ✓" : "RSI"
        }
        button.appearsDisabled = busy == nil && !alertsOn
        button.toolTip = tip
    }

    // MARK: clicks and menu

    @objc func clicked(_ sender: NSStatusBarButton) {
        let event = NSApp.currentEvent
        if event?.type == .rightMouseUp || event?.modifierFlags.contains(.control) == true {
            toggleAlerts()
        } else {
            showMenu()
        }
    }

    func showMenu() {
        refresh()
        statusItem.menu = buildMenu()
        statusItem.button?.performClick(nil)
        statusItem.menu = nil   // so the next right click toggles instead of opening the menu
    }

    func buildMenu() -> NSMenu {
        let menu = NSMenu()
        menu.autoenablesItems = false
        let idle = busy == nil

        let state = alertsOn
            ? "RSI alerts: running every \(describe(seconds: runningInterval ?? preferredInterval))"
            : "RSI alerts: stopped"
        menu.addItem(info(state))
        if hasLid {
            menu.addItem(info("Server mode: " + (serverOn ? "on (stays awake with the lid closed)" : "off")))
        }
        if let b = busy { menu.addItem(info(b)) }
        menu.addItem(.separator())

        menu.addItem(action(alertsOn ? "Stop RSI Alerts" + (serverOn ? " and Server Mode" : "") : "Start RSI Alerts",
                            #selector(toggleAlerts), enabled: idle))
        let intervalItem = NSMenuItem(title: "Interval (used for every start)", action: nil, keyEquivalent: "")
        let sub = NSMenu()
        sub.autoenablesItems = false
        let current = preferredInterval
        if !intervalChoices.contains(current) {
            let item = info("Every \(describe(seconds: current))")
            item.state = .on
            sub.addItem(item)
        }
        for seconds in intervalChoices {
            let item = action("Every \(describe(seconds: seconds))", #selector(chooseInterval(_:)), enabled: idle)
            item.tag = seconds
            item.state = seconds == current ? .on : .off
            sub.addItem(item)
        }
        intervalItem.submenu = sub
        menu.addItem(intervalItem)

        if hasLid {
            menu.addItem(.separator())
            menu.addItem(action(serverOn ? "Turn Server Mode Off…" : "Turn Server Mode On…",
                                #selector(toggleServerMode), enabled: idle))
        }

        menu.addItem(.separator())
        menu.addItem(action("Open RSI Log", #selector(openRSILog), enabled: true))
        if hasLid { menu.addItem(action("Open Server Mode Log", #selector(openLidLog), enabled: true)) }
        menu.addItem(action("Open Menu Bar Log", #selector(openMenuLog), enabled: true))
        menu.addItem(.separator())
        menu.addItem(action("Quit Menu Bar Icon (back at next login)", #selector(quit), enabled: true))
        return menu
    }

    func info(_ title: String) -> NSMenuItem {
        let item = NSMenuItem(title: title, action: nil, keyEquivalent: "")
        item.isEnabled = false
        return item
    }

    func action(_ title: String, _ selector: Selector, enabled: Bool) -> NSMenuItem {
        let item = NSMenuItem(title: title, action: selector, keyEquivalent: "")
        item.target = self
        item.isEnabled = enabled
        return item
    }

    // MARK: actions

    @objc func toggleAlerts() {
        guard busy == nil else { return }
        refresh()
        if alertsOn {
            // Full uninstall: also turns server mode off, which asks for the password when it was on.
            let text = serverOn ? "Stopping RSI alerts and server mode…" : "Stopping RSI alerts…"
            runScript("uninstall.sh", [], busy: text, askpass: true) { code, out in
                if code != 0 {
                    self.showAlert(self.alertsOn ? "Could not stop the RSI alerts"
                                                 : "RSI alerts stopped, but server mode was not turned off", out)
                }
            }
        } else {
            startAlerts(preferredInterval)
        }
    }

    func startAlerts(_ seconds: Int) {
        let text = "Starting RSI alerts every \(describe(seconds: seconds)) (dry run + test push)…"
        runScript("install.sh", [String(seconds)], busy: text, askpass: false) { code, out in
            if code != 0 { self.showAlert("Could not start the RSI alerts", out) }
        }
    }

    @objc func chooseInterval(_ sender: NSMenuItem) {
        guard busy == nil else { return }
        preferredInterval = sender.tag
        refresh()
        if alertsOn && runningInterval != sender.tag { startAlerts(sender.tag) }   // install.sh replaces the job
    }

    @objc func toggleServerMode() {
        guard busy == nil else { return }
        refresh()
        let turnOn = !serverOn
        let text = turnOn ? "Turning server mode on…" : "Turning server mode off…"
        runScript("server-mode.sh", [turnOn ? "on" : "off"], busy: text, askpass: true) { code, out in
            if code != 0 {
                self.showAlert(turnOn ? "Server mode was not turned on" : "Server mode was not turned off", out)
            } else if out.contains("WARNING") {
                let warnings = out.split(separator: "\n").drop { !$0.hasPrefix("WARNING") }.joined(separator: "\n")
                self.showAlert("Server mode is on, with warnings", warnings)
            }
        }
    }

    @objc func openRSILog() { openFile("rsi_alert.log") }
    @objc func openLidLog() { openFile("lidwatch.log") }
    @objc func openMenuLog() { openFile("menubar.log") }
    @objc func quit() { exit(0) }

    func openFile(_ name: String) {
        let path = dir + "/" + name
        if FileManager.default.fileExists(atPath: path) {
            NSWorkspace.shared.open(URL(fileURLWithPath: path))
        } else {
            showAlert("No log yet", "\(path) does not exist yet.")
        }
    }

    // MARK: running the scripts

    /// Runs `bash <repo>/<script> args` in the background with the icon in its busy state, then calls `done` on the
    /// main thread with the exit code and the combined output. Stdin is /dev/null, so nothing waits for input.
    func runScript(_ script: String, _ args: [String], busy text: String, askpass: Bool,
                   done: @escaping (Int32, String) -> Void) {
        busy = text
        updateIcon()
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/bash")
        p.arguments = [dir + "/" + script] + args
        p.currentDirectoryURL = URL(fileURLWithPath: dir)
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = childPath
        if askpass, let helper = Bundle.main.path(forResource: "askpass", ofType: nil) {
            env["SUDO_ASKPASS"] = helper   // server-mode.sh then runs sudo -A: password in a dialog
        }
        p.environment = env
        p.standardInput = FileHandle.nullDevice
        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = pipe
        let command = ([script] + args).joined(separator: " ")
        do {
            try p.run()
        } catch {
            busy = nil
            refresh()
            showAlert("Could not run \(script)", error.localizedDescription)
            return
        }
        let reader = pipe.fileHandleForReading
        DispatchQueue.global(qos: .userInitiated).async {
            let data = reader.readDataToEndOfFile()   // read before waiting, so a full pipe cannot block the script
            p.waitUntilExit()
            let output = String(decoding: data, as: UTF8.self)
            let code = p.terminationStatus
            Task { @MainActor in
                print("[\(timestamp())] \(command) -> exit \(code)\n\(output)")
                fflush(stdout)
                self.busy = nil
                self.refresh()
                done(code, output)
            }
        }
    }

    func showAlert(_ title: String, _ text: String) {
        let tail = text.split(separator: "\n", omittingEmptySubsequences: false)
            .suffix(maxAlertLines).joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = tail.isEmpty ? "(no output)" : tail
        alert.alertStyle = .warning
        alert.runModal()
    }
}

/// sudo's askpass helper: show a password dialog, print the password for sudo, exit 1 on Cancel.
func runAskpass() -> Never {
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    app.activate(ignoringOtherApps: true)
    let alert = NSAlert()
    alert.messageText = "RSI Alert needs your Mac password"
    alert.informativeText = "Lid-closed server mode changes power settings (pmset) and its sudo rule. "
        + "The password goes only to sudo and is not stored."
    alert.addButton(withTitle: "OK")
    alert.addButton(withTitle: "Cancel")
    let field = NSSecureTextField(frame: NSRect(x: 0, y: 0, width: 260, height: 24))
    alert.accessoryView = field
    alert.window.initialFirstResponder = field
    alert.window.level = .floating
    guard alert.runModal() == .alertFirstButtonReturn else { exit(1) }
    FileHandle.standardOutput.write(Data((field.stringValue + "\n").utf8))
    exit(0)
}

if CommandLine.arguments.dropFirst().first == "--askpass" {
    runAskpass()
}
let app = NSApplication.shared
let controller = Controller()
app.delegate = controller
app.setActivationPolicy(.accessory)
app.run()
