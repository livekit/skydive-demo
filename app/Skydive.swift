// Skydive.app: the demo from the menu bar. Start does what run.sh does, Stop undoes what Start did.
// Built by app/build.sh; logs go to out/app/.
import AppKit

let repo = Bundle.main.object(forInfoDictionaryKey: "SkyRepo") as? String ?? FileManager.default.currentDirectoryPath
let logDir = repo + "/out/app"
let python = repo + "/.venv/bin/python"
let given = ProcessInfo.processInfo.environment
let room = given["SKY_ROOM"] ?? "skydive"
let webPort = Int(given["SKY_WEB_PORT"] ?? "") ?? 8765
let env = given.merging([
    // An app opened from the Finder gets only /usr/bin:/bin:/usr/sbin:/sbin.
    "PATH": "\(repo)/.venv/bin:/opt/homebrew/bin:/usr/local/bin:\(NSHomeDirectory())/.local/bin:" + (given["PATH"] ?? "/usr/bin:/bin:/usr/sbin:/sbin"),
    "PYTHONUNBUFFERED": "1",
    "SKY_ROOM": room, "SKY_WEB_PORT": String(webPort),
    "LIVEKIT_URL": "ws://localhost:7880", "LIVEKIT_API_KEY": "devkey", "LIVEKIT_API_SECRET": "secret",
]) { $1 }
let panes = ["Screen Recording": "Privacy_ScreenCapture", "Accessibility": "Privacy_Accessibility",
             "Input Monitoring": "Privacy_ListenEvent"]
// The agent is dispatched only when a room is created, so start from a fresh room.
let deleteRoom = """
import asyncio, os
from livekit import api
async def main():
    async with api.LiveKitAPI("http://localhost:7880", "devkey", "secret") as lk:
        await lk.room.delete_room(api.DeleteRoomRequest(room=os.environ["SKY_ROOM"]))
asyncio.run(main())
"""

try? FileManager.default.createDirectory(atPath: logDir, withIntermediateDirectories: true)
let logFile = fopen(logDir + "/app.log", "a")

func log(_ line: String) {
    fputs("\(Date()) \(line)\n", logFile)
    fflush(logFile)
}

@discardableResult
func run(_ args: [String]) -> (code: Int32, out: String) {
    let p = Process(), out = Pipe()
    p.executableURL = URL(fileURLWithPath: "/usr/bin/env")
    p.arguments = args
    p.currentDirectoryURL = URL(fileURLWithPath: repo)
    p.environment = env
    p.standardInput = FileHandle.nullDevice
    p.standardOutput = out
    p.standardError = out
    try! p.run()
    let data = out.fileHandleForReading.readDataToEndOfFile()
    p.waitUntilExit()
    return (p.terminationStatus, String(decoding: data, as: UTF8.self))
}

@discardableResult
func sh(_ script: String) -> (code: Int32, out: String) { run(["/bin/sh", "-c", script]) }

// Pids matching pattern that run in this checkout (other checkouts run their own). The pattern sits on this
// shell's own command line, so it must not match itself: "sky[.]agent start".
func pidsHere(_ pattern: String) -> [String] {
    sh("for p in $(pgrep -f '\(pattern)'); do [ \"$(lsof -a -p $p -d cwd -Fn | sed -n 's/^n//p')\" = \"$(pwd -P)\" ] && echo $p; done")
        .out.split(separator: "\n").map(String.init)
}

// Starts args with its output in out/app/<name>.log. A guarded one runs under app/guard.py, which stops it
// once our end of its stdin closes: on Stop, on Quit, or when this app dies.
func spawn(_ name: String, _ args: [String], env extra: [String: String] = [:], guarded: Bool = false) -> Process {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/usr/bin/env")
    p.arguments = guarded ? [python, "app/guard.py"] + args : args
    p.currentDirectoryURL = URL(fileURLWithPath: repo)
    p.environment = env.merging(extra) { $1 }
    FileManager.default.createFile(atPath: "\(logDir)/\(name).log", contents: nil)
    let out = FileHandle(forWritingAtPath: "\(logDir)/\(name).log")
    p.standardOutput = out
    p.standardError = out
    p.standardInput = guarded ? Pipe() : FileHandle.nullDevice
    try! p.run()
    log("started \(name), pid \(p.processIdentifier): \(args.joined(separator: " "))")
    return p
}

func portOpen(_ port: Int) -> Bool {
    let fd = socket(AF_INET, SOCK_STREAM, 0)
    defer { close(fd) }
    var addr = sockaddr_in()
    addr.sin_family = sa_family_t(AF_INET)
    addr.sin_port = in_port_t(port).bigEndian
    addr.sin_addr.s_addr = inet_addr("127.0.0.1")
    return withUnsafePointer(to: &addr) {
        $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) }
    } == 0
}

func waitPort(_ port: Int) -> Bool {
    for _ in 0..<50 {
        if portOpen(port) { return true }
        usleep(100_000)
    }
    return false
}

func gpuReady() -> Bool { sh("curl -sf -m 3 \"$(cat out/fast/url)/health\"").code == 0 }

func ui(_ f: @escaping () -> Void) { DispatchQueue.main.async(execute: f) }

class App: NSObject, NSApplicationDelegate {
    let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
    let work = DispatchQueue(label: "work")
    var timer: DispatchSourceTimer?
    var signals: [DispatchSourceSignal] = []

    // On the work queue: what this app started. Stop ends exactly these.
    var server, agentStarter, gpu, page, client: Process?

    // On the main thread: what the menu shows.
    var mode: String?
    var note: String?
    var states: [(String, String)] = []
    var missing: [String] = []
    var shown = ""

    func applicationDidFinishLaunching(_ n: Notification) {
        item.button?.image = NSImage(size: NSSize(width: 18, height: 18), flipped: false) { _ in
            let canopy = NSBezierPath()
            canopy.appendArc(withCenter: NSPoint(x: 9, y: 10), radius: 7, startAngle: 0, endAngle: 180)
            canopy.fill()
            let lines = NSBezierPath()
            for x in [2.0, 9, 16] {
                lines.move(to: NSPoint(x: x, y: 10))
                lines.line(to: NSPoint(x: 9, y: 4))
            }
            lines.stroke()
            NSBezierPath(ovalIn: NSRect(x: 7.5, y: 1, width: 3, height: 3)).fill()
            return true
        }
        item.button?.image?.isTemplate = true
        // A crowded menu bar hides the icon behind the notch (Roy, 12-20): the Dock icon is always there.
        NSApp.setActivationPolicy(.regular)
        NSApp.applicationIconImage = NSImage(size: NSSize(width: 256, height: 256), flipped: false) { r in
            NSColor(calibratedRed: 0.11, green: 0.13, blue: 0.16, alpha: 1).setFill()
            NSBezierPath(roundedRect: r.insetBy(dx: 16, dy: 16), xRadius: 52, yRadius: 52).fill()
            NSColor.white.set()
            let canopy = NSBezierPath()
            canopy.appendArc(withCenter: NSPoint(x: 128, y: 140), radius: 70, startAngle: 0, endAngle: 180)
            canopy.fill()
            let lines = NSBezierPath()
            lines.lineWidth = 6
            for x in [58.0, 128, 198] {
                lines.move(to: NSPoint(x: x, y: 140))
                lines.line(to: NSPoint(x: 128, y: 78))
            }
            lines.stroke()
            NSBezierPath(ovalIn: NSRect(x: 113, y: 50, width: 30, height: 30)).fill()
            return true
        }
        render()
        log("Skydive up: repo \(repo), room \(room), voice page port \(webPort)")
        timer = DispatchSource.makeTimerSource(queue: work)
        timer!.schedule(deadline: .now(), repeating: 3)
        timer!.setEventHandler { [unowned self] in self.refresh() }
        timer!.resume()
        for s in [SIGINT, SIGTERM] {
            signal(s, SIG_IGN)
            let source = DispatchSource.makeSignalSource(signal: s, queue: .main)
            source.setEventHandler { NSApp.terminate(nil) }
            source.resume()
            signals.append(source)
        }
        let args = CommandLine.arguments
        if let i = args.firstIndex(of: "--start"), i + 1 < args.count { begin(args[i + 1]) }
    }

    func applicationDockMenu(_ sender: NSApplication) -> NSMenu? { item.menu?.copy() as? NSMenu }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        // Blocking is fine now that nothing needs the main thread. A later reply through the main queue never
        // arrives when terminate runs from a block on that queue, as the signal handlers' does.
        work.sync { stop() }
        log("quit")
        return .terminateNow
    }

    func begin(_ mode: String) { work.async { self.start(mode); self.refresh() } }
    @objc func startDesktop() { begin("desktop") }
    @objc func startBrowser() { begin("browser") }
    @objc func stopAll() { work.async { self.stop(); self.refresh() } }
    @objc func openPage() { NSWorkspace.shared.open(URL(string: "http://localhost:\(webPort)")!) }
    @objc func showLogs() { NSWorkspace.shared.open(URL(fileURLWithPath: logDir)) }
    @objc func openPane(_ sender: NSMenuItem) {
        NSWorkspace.shared.open(URL(string: "x-apple.systempreferences:com.apple.preference.security?" + panes[sender.representedObject as! String]!)!)
    }
    @objc func quit() { NSApp.terminate(nil) }

    func tell(_ text: String?) {
        if let text { log(text) }
        ui { self.note = text; self.render() }
    }

    func start(_ mode: String) {
        guard client == nil else { return }
        if portOpen(webPort) { return tell("Port \(webPort) is taken: is ./run.sh running?") }
        if mode == "desktop" {
            // Without all three permissions the computer cannot see, act or notice a takeover.
            let check = run([python, "-m", "sky.desktop", "--check"])
            log("desktop check:\n" + check.out)
            let missing = check.out.split(separator: "\n").filter { $0.hasSuffix("MISSING") }
                .map { $0.dropLast("MISSING".count).trimmingCharacters(in: .whitespaces) }
            ui { self.missing = missing }
            if check.code != 0 { return tell(missing.isEmpty ? "The desktop check failed: see logs" : "Desktop mode needs permissions") }
        }
        tell(nil)
        log("start \(mode)")
        if !portOpen(7880) { server = spawn("server", ["livekit-server", "--dev"]) }
        if sh("pgrep -f 'sky[.]agent start'").code != 0 {
            agentStarter = spawn("agent", ["scripts/await_keys_and_start_agent.sh"], env: ["SKY_BRAIN": "text"])
        }
        if !gpuReady() && pidsHere("modal_fast/serve[.]py").isEmpty { gpu = spawn("gpu", ["scripts/fast_up.sh"]) }
        if waitPort(7880) { run([python, "-c", deleteRoom]) }
        page = spawn("page", [python, "-m", "web.server"], guarded: true)
        client = spawn("client", [python, "-m", "sky.client", "--backend", mode, "--room", room,
                                  "--start-url", "https://www.google.com", "--log", "out/app/client.jsonl"]
                       + (given["SKY_CLIENT_ARGS"]?.split(separator: " ").map(String.init) ?? []), guarded: true)
        ui { self.mode = mode; self.render() }
        if given["SKY_OPEN_PAGE"] != "0" && waitPort(webPort) { ui { self.openPage() } }
    }

    func stop() {
        log("stop")
        for p in [client, page] { (p?.standardInput as? Pipe)?.fileHandleForWriting.closeFile() }
        client?.waitUntilExit()
        page?.waitUntilExit()
        client = nil
        page = nil
        if let p = gpu {
            if p.isRunning { p.terminate() }
            log("fast_down: " + sh("scripts/fast_down.sh").out)
            gpu = nil
        }
        if let p = agentStarter {
            if p.isRunning { p.terminate() }
            let pids = pidsHere("sky[.]agent start")
            if !pids.isEmpty { log("stopping agent \(pids)"); sh("kill " + pids.joined(separator: " ")) }
            agentStarter = nil
        }
        if let p = server {
            p.terminate()
            p.waitUntilExit()
            server = nil
        }
        log("stopped")
        ui { self.mode = nil; self.render() }
    }

    func refresh() {
        let computerUp = client?.isRunning == true
        let states = [
            ("Server", portOpen(7880) ? "ready" : server?.isRunning == true ? "warming" : "off"),
            ("Agent", agentStarter?.isRunning == true ? "warming" : sh("pgrep -f 'sky[.]agent start'").code == 0 ? "ready" : "off"),
            ("Voice page", page?.isRunning != true ? "off" : portOpen(webPort) ? "ready" : "warming"),
            ("Computer", !computerUp ? "off" : (try? String(contentsOfFile: logDir + "/client.log", encoding: .utf8))?
                .contains("computer ready") == true ? "ready" : "warming"),
            ("GPU", gpuReady() ? "ready" : gpu?.isRunning == true || !pidsHere("modal_fast/serve[.]py").isEmpty ? "warming" : "off"),
        ]
        ui { self.states = states; self.render() }
    }

    func render() {
        let menu = NSMenu()
        menu.autoenablesItems = false
        @discardableResult
        func add(_ title: String, _ action: Selector? = nil, on: Bool = true) -> NSMenuItem {
            let i = menu.addItem(withTitle: title, action: action, keyEquivalent: "")
            i.target = self
            i.isEnabled = action != nil && on
            return i
        }
        add(mode.map { "Sky is running (\($0))" } ?? "Sky is stopped")
        if let note { add(note) }
        menu.addItem(.separator())
        add("Start (Desktop)", #selector(startDesktop), on: mode == nil)
        add("Start (Browser)", #selector(startBrowser), on: mode == nil)
        add("Stop", #selector(stopAll), on: mode != nil)
        menu.addItem(.separator())
        for (name, state) in states { add("\(name): \(state)") }
        if !missing.isEmpty {
            menu.addItem(.separator())
            add("Desktop mode needs these for Skydive:")
            for m in missing { add("Allow \(m)…", #selector(openPane)).representedObject = m }
            add("then quit and reopen Skydive")
        }
        menu.addItem(.separator())
        add("Open voice page", #selector(openPage), on: mode != nil)
        add("Show logs", #selector(showLogs))
        add("Quit Skydive", #selector(quit))
        let line = menu.items.map(\.title).filter { !$0.isEmpty }.joined(separator: " | ")
        guard line != shown else { return }
        shown = line
        log("menu: " + line)
        item.menu = menu
        item.button?.appearsDisabled = mode == nil
    }
}

let app = NSApplication.shared
let delegate = App()
app.delegate = delegate
app.run()
