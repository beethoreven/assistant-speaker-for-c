// 從安裝檔裝的 App 第一次打開：把語音助教掛到這台 Mac 上，選備份放在哪個 GitHub，再把備份拿回來。移除也在這裡。
// 真正做事的是 App 裡附的程式（Contents/Resources/backend）；開發時打包的 App 沒有附，這裡就什麼都不做。
import AppKit
import Security
import SwiftUI

@MainActor @Observable final class Setup: NSObject, NSWindowDelegate {
    static let shared = Setup()
    nonisolated static let stateFolder: URL = {
        // 跟主程式和背景服務同一個規則：先看 XDG_STATE_HOME，再看 HOME
        let variables = ProcessInfo.processInfo.environment
        let base = variables["XDG_STATE_HOME"].flatMap { $0.isEmpty ? nil : URL(fileURLWithPath: $0) }
        let home = variables["HOME"].map { URL(fileURLWithPath: $0) } ?? FileManager.default.homeDirectoryForCurrentUser
        return (base ?? home.appending(path: ".local/state")).appending(path: "assistant-speaker-for-c")
    }()
    /// 從備份拿回來時，被換掉的舊檔案。背景服務放的，沒有換過就沒有這個資料夾。
    nonisolated static let replaced = stateFolder.appending(path: "before-restore")
    /// 終端機版的安裝說明。
    nonisolated static let guide = URL(string: "https://code.claude.com/docs/en/setup")!
    nonisolated static let download = URL(string: "https://claude.com/download")!

    enum Step: Equatable { case arriving, locked(Claude), checking, features(String), ask, misplaced, working, place, connecting, ready, listing, choose(Restorable), restoring, done(String), failed(String) }
    /// 沒有能用的 Claude Code：沒裝，或裝了沒登入。
    enum Claude: String { case missing, signedOut = "signed_out" }
    var step = Step.ask
    /// 這次打開時等過檔案複製。
    @ObservationIgnored private var late = false
    /// 正在做的事不能中途換掉。
    var busy: Bool { [.working, .connecting, .restoring].contains(step) }
    /// 鎖住時控制台和對話都不能用，一打開就回到說明。
    private(set) var lock: Claude?
    /// 第一次裝：設定完要選功能，再帶到「建模」頁。
    private(set) var fresh = false
    let place = BackupPlace.shared
    private struct Connected: Decodable { let created: Bool; let owner, repo: String }
    /// 這台現在用的是別的地方的程式，例如開發用的 repo。
    private(set) var other = ""

    private struct Build: Decodable { let version, build: String }
    private struct Installed: Decodable { let program, build: String }

    private static let program = Bundle.main.resourceURL?.appending(path: "backend")
    /// 每次都重新讀：App 剛打開時，檔案可能還沒複製完。
    private static var packaged: Build? { program.flatMap { try? Data(contentsOf: $0.appending(path: "build.json")) }.flatMap { try? JSONDecoder().decode(Build.self, from: $0) } }
    private static var build: String? { packaged?.build }
    /// 固定的安裝位置；測試時可以換。
    private static let place = ProcessInfo.processInfo.environment["ASSISTANT_SPEAKER_FOR_C_APP"] ?? "/Applications/語音助教.app"
    private static let later = "setup-later"
    @ObservationIgnored private var window: NSWindow?
    /// 沒做成時，按「再試一次」要做的事：回到失敗的那一步，不用整個重來。
    @ObservationIgnored private(set) var again: () async -> Void = {}

    /// 從哪一台的備份拿回來。
    private var from = ""

    private func fail(_ problem: String, again: @escaping () async -> Void) {
        self.again = again
        step = .failed(problem)
    }

    private var installed: Installed? {
        (try? Data(contentsOf: Self.stateFolder.appending(path: "installed.json"))).flatMap { try? JSONDecoder().decode(Installed.self, from: $0) }
    }

    /// 這台用的就是這個 App 裡附的程式。
    private var mine: Bool { Self.build != nil && installed?.program == Self.program?.path }
    var canRemove: Bool { mine }
    /// 附了程式、但還沒設定：設定頁要有地方可以再打開。
    var waiting: Bool { Self.build != nil && !mine }

    /// 打開 App 時看要不要設定。更新過 App 就直接重做一次，不用再問。
    func check() {
        guard ProcessInfo.processInfo.environment["XDG_STATE_HOME"] == nil else { return }
        Task { if await arrived(), Self.build != nil, await claudeWorks() { begin() } }
    }

    /// App 的檔案到齊了沒。拖進「應用程式」要複製好幾分鐘，還沒複製完就打得開，那時少的可能正好是背景程式。
    /// 沒到齊就說明，等到齊了再往下做；一直沒到齊就請使用者重新拖一次。跟上次用的是同一份的不用看，核對一次要十幾秒。
    private func arrived() async -> Bool {
        if mine, installed?.build == Self.build { return true }
        if await Self.whole() { return true }
        open(at: .arriving)
        for _ in 0..<200 { // 每次 3 秒，加上核對的時間，至少等 10 分鐘
            try? await Task.sleep(for: .seconds(3))
            if await Self.whole() {
                late = true
                step = .checking
                close()
                return true
            }
        }
        fail("App 的檔案少了一些。請把語音助教結束，從安裝檔重新拖一次到「應用程式」，等複製完再打開。") { self.check() }
        open(at: step)
        return false
    }

    /// 簽章裡記著 App 該有的每一個檔案，少一個、內容不對都不會過。開發時打包的也有簽章。
    private nonisolated static func whole() async -> Bool {
        await Task.detached {
            var code: SecStaticCode?
            guard SecStaticCodeCreateWithPath(Bundle.main.bundleURL as CFURL, [], &code) == errSecSuccess, let code else { return false }
            return SecStaticCodeCheckValidity(code, [], nil) == errSecSuccess
        }.value
    }

    private func begin() {
        guard let build = Self.build else { return }
        if mine {
            if installed?.build != build {
                Task {
                    await install(quietly: true)
                    // 剛才說過會自己接著更新，做完要有交代
                    if late, step == .ready { open(at: .done("檔案複製完了，已經更新到 \(Self.packaged?.version ?? "")。")) }
                }
            }
        } else if UserDefaults.standard.string(forKey: Self.later) != build {
            open()
        }
    }

    /// 查不出來就放行：只有確定沒裝或沒登入才鎖。
    private func claudeWorks() async -> Bool {
        lock = Claude(rawValue: (try? await run("claude")) ?? "")
        if let lock { open(at: .locked(lock)) }
        return lock == nil
    }

    /// 使用者裝好、登入之後按的。
    func checkAgain() async {
        step = .checking
        guard await claudeWorks() else { return }
        close()
        begin()
    }

    /// 檔案還沒到齊、或鎖住時回傳 true，並把說明拿到最前面。
    func refuse() -> Bool {
        if step == .arriving {
            open(at: .arriving)
            return true
        }
        guard let lock else { return false }
        if step != .checking { open(at: .locked(lock)) }
        return true
    }

    /// 還沒選功能的先去選；都好了就關掉，沒有人物的帶到「建模」頁。
    func next(_ note: String = "") {
        guard !fresh else {
            fresh = false
            step = .features(note)
            return
        }
        close()
    }

    func finish() async {
        close()
        await Modeling.shared.refresh()
        if Modeling.shared.state?.characters.isEmpty == true { Dashboard.shared.open(.modeling) }
    }

    func open(at first: Step? = nil) {
        let service = ProcessInfo.processInfo.environment["HOME"].flatMap { NSDictionary(contentsOfFile: "\($0)/Library/LaunchAgents/com.assistant-speaker-for-c.dashboard.plist") }
        other = service?["WorkingDirectory"] as? String ?? ""
        if !busy { step = first ?? (Bundle.main.bundlePath == Self.place ? .ask : .misplaced) }
        if window == nil {
            let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 520, height: 430), styleMask: [.titled, .closable, .fullSizeContentView], backing: .buffered, defer: false)
            window.title = "設定語音助教"
            window.titleVisibility = .hidden
            window.titlebarAppearsTransparent = true
            window.isReleasedWhenClosed = false
            window.delegate = self
            // App 啟動時還不能成為前景，一般視窗會被別的蓋住；沒設定好之前功能都是舊的，要一直看得到
            window.level = .floating
            window.contentViewController = NSHostingController(rootView: SetupView())
            window.center()
            self.window = window
        }
        NSApp.activate()
        window?.makeKeyAndOrderFront(nil)
        window?.orderFrontRegardless()
    }

    func close() { window?.close() }

    func postpone() {
        UserDefaults.standard.set(Self.build, forKey: Self.later)
        close()
    }

    func windowWillClose(_ notification: Notification) { window = nil }

    /// 執行 App 裡附的程式，回傳它說的話。
    private func run(_ command: String) async throws -> String {
        guard let program = Self.program else { return "" }
        return try await Self.python(program, ["-m", "assistant_speaker_for_c.app_setup", command])
    }

    /// 金鑰檔防護的開關。用這台正在用的那一份程式，跟 Claude Code 設定檔裡登記的是同一份。
    func credential(_ arguments: [String]) async throws -> String {
        guard let program = installed.map({ URL(fileURLWithPath: $0.program) }) ?? Self.program else { throw ServiceError(errorDescription: "找不到語音助教的程式，重新裝一次再試。") }
        return try await Self.python(program, ["-m", "assistant_speaker_for_c.credentialctl"] + arguments)
    }

    private nonisolated static func python(_ program: URL, _ arguments: [String]) async throws -> String {
        try await Task.detached {
            let process = Process(), pipe = Pipe()
            process.executableURL = program.appending(path: ".venv/bin/python")
            process.arguments = arguments
            process.currentDirectoryURL = program
            process.standardOutput = pipe
            process.standardError = pipe
            try process.run()
            let text = String(decoding: pipe.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
            process.waitUntilExit()
            guard process.terminationStatus == 0 else { throw ServiceError(errorDescription: text) }
            return text
        }.value
    }

    func install(quietly: Bool = false) async {
        step = .working
        do {
            fresh = try await run("fresh") == "yes" || fresh // 要在安裝之前問，裝完就不是第一次了；沒裝成再試一次的，還是第一次
            _ = try await run("install")
            guard await answers() else { throw ServiceError(errorDescription: "背景服務裝好了，但一直連不上。\(Service.shared.offline ?? "") 還是不行的話，重新登入 Mac 再試一次。") }
            await place.refresh()
            step = place.state?.place == nil ? .place : .ready
            if quietly, place.state != nil, step == .place, Service.shared.on("backup") { open(at: .place) } // 從還不能選位置的版本更新上來的，不問的話備份會一直失敗
        } catch {
            fail((quietly ? "更新後重新設定失敗：" : "") + error.localizedDescription) { await self.install() }
            if quietly { open(at: step) } // 自己開始做的，沒有人在看，要跳出來說
        }
    }

    private func answers() async -> Bool {
        for _ in 0..<60 {
            await Service.shared.refresh()
            if Service.shared.offline == nil { return true }
            try? await Task.sleep(for: .milliseconds(500))
        }
        return false
    }

    /// 把備份位置定下來。以前備份過的可以接著拿回來，新建的就不用。
    func connect() async {
        step = .connecting
        do {
            let done = try JSONDecoder().decode(Connected.self, from: await Service.shared.post("/api/github/connect", [:]))
            await place.refresh()
            await Service.shared.refresh()
            guard done.created else { return step = .ready }
            let note = "已經在你的 GitHub 建立私人的 \(done.owner)/\(done.repo)，之後每天中午自動備份。"
            fresh ? next(note) : (step = .done(note))
        } catch { fail(error.localizedDescription) { await self.connect() } }
    }

    /// 先列出會新增、會改到什麼，使用者看過才真的拿回來。`from` 是使用者選的那一台，空的是自動選。
    func list(from: String = "") async {
        self.from = from
        step = .listing
        do {
            let chosen = from.addingPercentEncoding(withAllowedCharacters: .alphanumerics) ?? ""
            let found = try await Service.shared.get("/api/restore?from=\(chosen)", Restorable.self)
            if step == .listing { (self.from, step) = (found.from, .choose(found)) } // 等的時候可能又去做別的了
        } catch {
            if step == .listing { fail(error.localizedDescription) { await self.list(from: self.from) } }
        }
    }

    /// 人物、設定、紀錄和 Claude Code 的設定都從 GitHub 上的備份拿回來。`replace` 是這台已經有、但要換成備份的。
    func restore(settings: Bool, replace: Set<String>) async {
        step = .restoring
        await Modeling.shared.refresh()
        // 備份和還原共用一個結果，不等它做完的話，會把那次備份的結果當成還原的結果
        guard Modeling.shared.state?.backup.running != true else {
            fail("正在備份，等它做完再按一次。") { await self.list(from: self.from) }
            return
        }
        do { try await Service.shared.post("/api/restore", ["settings": settings, "replace": Array(replace), "from": from]) } catch {
            fail(error.localizedDescription) { await self.list(from: self.from) }
            return
        }
        await Modeling.shared.refresh()
        var silent = 0
        while Modeling.shared.state?.backup.running == true, silent < 30 {
            try? await Task.sleep(for: .seconds(1))
            await Modeling.shared.refresh()
            silent = Modeling.shared.problem.isEmpty ? 0 : silent + 1 // 背景服務停掉時不能一直等下去
        }
        guard let backup = Modeling.shared.state?.backup, Modeling.shared.problem.isEmpty, !backup.result.isEmpty else {
            fail(Modeling.shared.problem.isEmpty ? "沒有拿回來，請再試一次。" : Modeling.shared.problem) { await self.list(from: self.from) }
            return
        }
        if backup.ok {
            fresh = false // 功能照備份裡的，不用再選
            step = .done(backup.result)
        } else {
            fail(backup.result) { await self.list(from: self.from) }
        }
        await Service.shared.refresh()
    }

    /// 從這台電腦移除：先拿掉掛在 Claude Code 和系統上的，再把 App（和資料）丟進垃圾桶。
    func remove(dataToo: Bool) async {
        do { _ = try await run("uninstall") } catch { return Service.shared.say("移除失敗：\(error.localizedDescription)") }
        // 到這裡已經拿掉了，之後沒做成的只是檔案沒刪掉：一樣沒做成不影響下一樣，最後照樣結束
        var left: [String] = []
        for place in dataToo ? [Bundle.main.bundleURL, Self.stateFolder] : [Bundle.main.bundleURL] {
            do { try FileManager.default.trashItem(at: place, resultingItemURL: nil) } catch { left.append("\(place.path)\n（\(error.localizedDescription)）") }
        }
        if dataToo, let name = Bundle.main.bundleIdentifier { UserDefaults.standard.removePersistentDomain(forName: name) }
        if !left.isEmpty { // App 馬上就要結束，要用會停住等使用者按的視窗
            let alert = NSAlert()
            alert.messageText = "已經從 Claude Code 拿掉了，但是下面的沒刪掉，請自己刪"
            alert.informativeText = left.joined(separator: "\n\n")
            NSApp.activate()
            _ = alert.runModal()
        }
        App.shared.send("quit")
    }
}

private struct SetupView: View {
    @State private var settings = true
    @State private var replace: Set<String> = []
    @State private var setup = Setup.shared
    @State private var look = Look.shared

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack(spacing: 12) {
                Orb().frame(width: 36, height: 36)
                Text("設定語音助教").font(.system(size: 22, weight: .bold))
            }
            content
            Spacer(minLength: 0)
            HStack { Spacer(); buttons }
        }
        .padding(28).padding(.top, 14)
        .frame(width: 520, height: 430)
        .themed()
    }

    @ViewBuilder private var content: some View {
        switch setup.step {
        case .arriving:
            HStack(spacing: 10) { ProgressView().controlSize(.small); Text("App 的檔案還沒複製完") }
            Text("還在複製到「應用程式」，通常要幾分鐘。複製完會自己接著更新，不用重新打開。").foregroundStyle(look.theme.muted).fixedSize(horizontal: false, vertical: true)
        case .locked(let reason): LockedView(reason: reason)
        case .checking:
            HStack(spacing: 10) { ProgressView().controlSize(.small); Text("正在檢查 Claude Code…") }
        case .features(let note): FeaturesView(note: note)
        case .misplaced:
            Label("請先把 App 拖進「應用程式」資料夾，再從那裡打開。", systemImage: "arrow.right.circle.fill")
        case .ask:
            Text("按下「開始設定」之後，會在這台 Mac 上做這幾件事：")
            VStack(alignment: .leading, spacing: 10) {
                row("puzzlepiece.extension.fill", "把語音助教的 skill 連結到 Claude Code")
                row("link", "在 Claude Code 的全域設定加上三個 hook，原本的設定檔會先備份")
                row("gearshape.2.fill", "裝好背景服務，登入時自動啟動")
                row("externaldrive.fill", "裝好每天中午的備份排程，要打開開關才會真的備份")
            }
            if !setup.other.isEmpty {
                Text("這台現在用的是 \(setup.other)，設定後會改用這個 App 裡的。").font(.callout).foregroundStyle(look.theme.muted).fixedSize(horizontal: false, vertical: true)
            }
        case .working:
            HStack(spacing: 10) { ProgressView().controlSize(.small); Text("正在設定…") }
        case .place: PlaceView()
        case .connecting:
            HStack(spacing: 10) { ProgressView().controlSize(.small); Text("正在準備你的備份位置…") }
        case .ready:
            Label("設定好了，重新打開 Claude 之後生效。", systemImage: "checkmark.circle.fill").foregroundStyle(.green)
            Text("以前備份過的話，可以一次拿回來：人物、語音助教的設定和紀錄，還有自己寫的 skill、全域 CLAUDE.md 和 Claude 的記憶。會先列出來給你看，再決定要不要做。").fixedSize(horizontal: false, vertical: true)
            Text("微軟語音、Claude API 和 Hugging Face 的金鑰沒有備份，不在這台的話要重新填。看起來有金鑰的檔案也沒有備份。").font(.callout).foregroundStyle(look.theme.muted).fixedSize(horizontal: false, vertical: true)
        case .listing:
            HStack(spacing: 10) { ProgressView().controlSize(.small); Text("正在看備份裡有什麼…") }
        case .choose(let found):
            RestoreList(found: found, settings: $settings, replace: $replace) { key in
                settings = true
                replace = []
                Task { await setup.list(from: key) }
            }
        case .restoring:
            HStack(spacing: 10) { ProgressView().controlSize(.small); Text("正在從 GitHub 拿回來。要重新下載本機聲音的話會久一點…") }
        case .done(let result):
            Label("完成了", systemImage: "checkmark.circle.fill").foregroundStyle(.green)
            Text(result).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
        case .failed(let problem):
            Label("沒有成功", systemImage: "exclamationmark.triangle.fill").foregroundStyle(.orange)
            ScrollView { Text(problem).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading) }
        }
    }

    @ViewBuilder private var buttons: some View {
        switch setup.step {
        case .locked: Button("再檢查一次") { Task { await setup.checkAgain() } }.buttonStyle(.main)
        case .features: Button("開始使用") { Task { await setup.finish() } }.buttonStyle(.main)
        case .misplaced: Button("知道了") { setup.close() }.buttonStyle(.main)
        case .ask:
            Button("先不要") { setup.postpone() }.buttonStyle(Pill())
            Button("開始設定") { Task { await setup.install() } }.buttonStyle(.main)
        case .arriving, .checking, .working, .restoring, .connecting, .listing: EmptyView()
        case .place:
            Button("先不要備份") { setup.next() }.buttonStyle(Pill())
            if let state = setup.place.state, !state.login.isEmpty, state.problem.isEmpty, !state.job.running {
                Button(state.create ? "建立並開始備份" : "用這個") { Task { await setup.connect() } }.buttonStyle(.main)
            }
        case .choose(let found):
            Button("不用") { setup.next() }.buttonStyle(Pill())
            Button("拿回來") { Task { await setup.restore(settings: settings, replace: replace) } }.buttonStyle(.main).disabled(found.nothing)
        case .ready:
            Button("不用，直接開始") { setup.next() }.buttonStyle(Pill())
            Button("從備份拿回來") { settings = true; replace = []; Task { await setup.list() } }.buttonStyle(.main)
        case .done: Button("完成") { setup.next() }.buttonStyle(.main)
        case .failed:
            Button("關閉") { setup.close() }.buttonStyle(Pill())
            Button("再試一次") { Task { await setup.again() } }.buttonStyle(.main)
        }
    }

    private func row(_ icon: String, _ text: String) -> some View {
        HStack(spacing: 10) { Image(systemName: icon).foregroundStyle(look.theme.gradient).frame(width: 22); Text(text) }
    }
}

private struct LockedView: View {
    let reason: Setup.Claude

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Label(reason == .missing ? "這台還沒有 Claude Code" : "Claude Code 還沒有登入", systemImage: "lock.fill").font(.headline)
            Text("語音助教要跟 Claude Code 一起用，只有 Claude 的聊天不行。弄好之前，這裡的功能都不能用。").foregroundStyle(Look.shared.theme.muted)
            if reason == .missing {
                Text("下面兩種挑一種就好：")
                Text("1. 桌面版：安裝 Claude，登入之後打開「Code」頁，隨便說一句話。")
                Link("下載 Claude 桌面版", destination: Setup.download)
                Text("2. 終端機：照官方說明安裝，打開終端機輸入 `claude`，照畫面登入。")
                Link("Claude Code 安裝說明", destination: Setup.guide)
            } else {
                Text("1. 打開「終端機」，輸入 `claude auth login`，照畫面在瀏覽器登入。")
                Text("2. 只用桌面版的話，打開 Claude 登入，到「Code」頁隨便說一句話。")
            }
        }
        .fixedSize(horizontal: false, vertical: true)
    }
}

private struct FeaturesView: View {
    let note: String
    @State private var service = Service.shared
    @State private var place = BackupPlace.shared

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                if !note.isEmpty { Label(note, systemImage: "checkmark.circle.fill").foregroundStyle(.green).fixedSize(horizontal: false, vertical: true) }
                Text("你的專案放在哪個資料夾？").font(.headline)
                CodebasePicker()
                Text("還想用哪些功能？").font(.headline).padding(.top, 4)
                Text("小助手已經開好了。下面的要用再開，之後在「總覽」隨時可以改。").font(.callout).foregroundStyle(Look.shared.theme.muted)
                ForEach(service.state?.features.filter { $0.tab == "overview" && $0.parent.isEmpty } ?? []) { feature in
                    FeatureRow(feature: feature).disabled(feature.key == "backup" && place.state?.place == nil)
                }
                if !service.toast.isEmpty { Text(service.toast).font(.callout).foregroundStyle(.orange) }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}

// MARK: - 設定頁的兩塊

struct RestoreCard: View {
    @State private var setup = Setup.shared
    @State private var place = BackupPlace.shared
    @State private var service = Service.shared

    var body: some View {
        Card("備份位置", note: "全部的備份都放在你自己 GitHub 的私人 repo，只有你看得到。你填的金鑰不會備份，換電腦要重新填；skill、記憶裡看起來有金鑰的檔案會跳過。") {
            LabeledContent(place.state?.place.map { "\($0.owner)：\($0.repo)" } ?? (place.problem.isEmpty ? "還沒選" : place.problem)) {
                Button(place.state?.place == nil ? "選擇…" : "更換…") { setup.open(at: .place) }
            }
        }
        .task(id: service.offline == nil) { await place.refresh() }
        Card("從備份拿回來", note: "人物、語音助教的設定和紀錄，還有自己寫的 skill、全域 CLAUDE.md 和 Claude 的記憶。會先列出來給你看，原本的會另外留一份。") {
            HStack {
                Button("看看有什麼可以拿回來…") { setup.open(at: .listing); Task { await setup.list() } }.disabled(setup.busy)
                if setup.waiting { Button("設定語音助教…") { setup.open() } }
            }
            if FileManager.default.fileExists(atPath: Setup.replaced.path) {
                LabeledContent("換掉之前的舊檔案，確定不需要可以自己刪。") { Button("打開資料夾") { NSWorkspace.shared.open(Setup.replaced) } }
            }
        }
    }
}

struct RemoveCard: View {
    @State private var asking = false
    @State private var modeling = Modeling.shared
    @State private var service = Service.shared

    /// 移除資料之後，從備份也拿不回來的。
    private var lost: String {
        var parts: [String] = []
        if let pending = modeling.state?.backup.pending, !pending.isEmpty { parts.append("還沒備份：\(pending.joined(separator: "、"))。") }
        if service.state?.features.first(where: { $0.key == "records_backup" })?.on != true {
            parts.append("交接紀錄、待辦和用量紀錄沒有備份（總覽的「備份交接與用量紀錄」是關的）。")
        }
        return parts.joined(separator: "\n")
    }

    var body: some View {
        Card("從這台電腦移除", note: "拿掉 Claude Code 裡的 skill 和 hook、背景服務和排程，再把 App 移到垃圾桶。金鑰會留著。") {
            Button("移除語音助教…", role: .destructive) { asking = true }.disabled(modeling.state == nil)
            if !lost.isEmpty { Text(lost).font(.callout).foregroundStyle(.orange) }
            Text("用 GitHub 登入過的話，登入會留在這台電腦上。不要的話，到 GitHub 設定的「Authorized OAuth Apps」撤銷「GitHub CLI」；其他電腦上用它登入的，可能也要重新登入。")
                .font(.callout).foregroundStyle(Look.shared.theme.muted).fixedSize(horizontal: false, vertical: true)
            Link("打開 GitHub 的設定", destination: URL(string: "https://github.com/settings/applications")!).font(.callout)
        }
        .task(id: service.offline == nil) { await modeling.refresh() } // 服務恢復連線時要再查一次，不然按鈕會一直不能按
        .confirmationDialog("移除語音助教？", isPresented: $asking) {
            Button("移除，資料留著", role: .destructive) { Task { await Setup.shared.remove(dataToo: false) } }
            Button("移除，資料也移到垃圾桶", role: .destructive) { Task { await Setup.shared.remove(dataToo: true) } }
        } message: {
            Text(lost.isEmpty ? "人物、設定和紀錄都備份好了，重新安裝之後可以拿回來。" : lost)
        }
    }
}
