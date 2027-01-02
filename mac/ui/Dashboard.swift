// 控制台視窗：總覽、Skill、用量、互動、建模、設定。
import AppKit
import SwiftUI

@MainActor @Observable final class Dashboard: NSObject, NSWindowDelegate {
    static let shared = Dashboard()
    var page = Page.overview
    @ObservationIgnored private var window: NSWindow?
    @ObservationIgnored private var resting: Set<Task<Void, Never>> = []
    /// 有沒有人可能在看：沒打開、縮到最小、藏起來、整個被蓋住都不算。
    var seen: Bool { window?.occlusionState.contains(.visible) == true }

    func open(_ page: Page? = nil) {
        if Setup.shared.refuse() { return }
        if let page { self.page = page }
        if window == nil {
            let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1040, height: 740),
                                  styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView], backing: .buffered, defer: false)
            window.title = "語音助教"
            window.titleVisibility = .hidden
            window.titlebarAppearsTransparent = true
            window.isMovableByWindowBackground = true
            window.isReleasedWhenClosed = false
            window.delegate = self
            window.contentMinSize = NSSize(width: 860, height: 560)
            let content = NSHostingController(rootView: DashboardView())
            content.sizingOptions = [.minSize]
            window.contentViewController = content
            window.setContentSize(NSSize(width: 1040, height: 740))
            window.center()
            window.setFrameAutosaveName("dashboard")
            self.window = window
        }
        NSApp.activate()
        window?.makeKeyAndOrderFront(nil)
    }

    /// 關掉就整個放掉，沒在看的時候不佔記憶體，也不再更新。
    func windowWillClose(_ notification: Notification) {
        window?.contentViewController = nil
        window = nil
    }

    func windowDidChangeOcclusionState(_ notification: Notification) { if seen { wake() } }

    /// 多久更新一次（秒）：說話、備份中每秒；沒在看，或停在用不到這些資料的頁就放慢。連不上時照常試，恢復了才看得到。
    static func pace(busy: Bool, seen: Bool, page: Page, offline: Bool) -> Int {
        if busy { return 1 }
        return seen && (offline || page == .overview || page == .interaction) ? 5 : 60
    }

    /// 該不該重新看各專案有沒有改過。要比對每個專案，所以一分鐘一次，沒在看、正在備份時不看。
    static func due(since checked: ContinuousClock.Instant, now: ContinuousClock.Instant = .now, running: Bool, seen: Bool) -> Bool {
        seen && !running && now - checked >= .seconds(60)
    }

    /// 等到下次該更新的時候。換頁、從縮小回來時會提早結束，視窗關掉也是。
    func rest(_ seconds: Int) async {
        let nap = Task { _ = try? await Task.sleep(for: .seconds(seconds)) }
        resting.insert(nap)
        await withTaskCancellationHandler { await nap.value } onCancel: { nap.cancel() }
        resting.remove(nap)
    }

    func wake() { resting.forEach { $0.cancel() } }
}

enum Page: String, CaseIterable, Identifiable {
    case overview = "總覽", skills = "Skill", usage = "用量", interaction = "互動", modeling = "建模", settings = "設定"
    var id: Self { self }

    init?(name: String) {
        guard let page = Self.allCases.first(where: { "\($0)" == name }) else { return nil }
        self = page
    }

    var icon: String {
        switch self {
        case .overview: "square.grid.2x2.fill"
        case .skills: "puzzlepiece.extension.fill"
        case .usage: "chart.bar.xaxis"
        case .interaction: "person.wave.2.fill"
        case .modeling: "person.crop.rectangle.badge.plus.fill"
        case .settings: "gearshape.fill"
        }
    }
}

private struct DashboardView: View {
    @State private var dashboard = Dashboard.shared
    @State private var service = Service.shared
    @State private var look = Look.shared

    var body: some View {
        HStack(spacing: 0) {
            sidebar
            VStack(spacing: 0) {
                if let offline = service.offline { OfflineBar(message: offline) }
                switch dashboard.page {
                case .overview: OverviewPage()
                case .skills: SkillsPage()
                case .usage: UsagePage()
                case .interaction: InteractionPage()
                case .modeling: ModelingPage()
                case .settings: SettingsPage()
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .ignoresSafeArea()
        .overlay(alignment: .bottom) {
            if !service.toast.isEmpty {
                Text(service.toast).font(.callout.weight(.medium)).foregroundStyle(look.theme.onAccent).padding(.horizontal, 18).padding(.vertical, 10)
                    .background(look.theme.gradient, in: Capsule()).shadow(color: .black.opacity(0.2), radius: 10, y: 4)
                    .padding(.bottom, 20).transition(.move(edge: .bottom).combined(with: .opacity))
            }
        }
        .animation(.snappy, value: service.toast)
        .onChange(of: service.on("usage"), initial: true) { if !service.on("usage"), dashboard.page == .usage { dashboard.page = .overview } }
        .themed()
        .task { // 視窗關掉就會停
            App.shared.send("browse")
            await service.refresh()
            await service.checkProjects()
            var backingUp = false, checked = ContinuousClock.now
            while !Task.isCancelled {
                let running = service.state?.backup.job.running ?? false
                if (backingUp && !running) || Dashboard.due(since: checked, running: running, seen: dashboard.seen) { // 剛備份完就重新看一次；視窗一直開著，也要看得到後來的改動
                    await service.checkProjects()
                    checked = .now
                }
                backingUp = running
                await dashboard.rest(Dashboard.pace(busy: running || service.state?.speech.speaking == true, seen: dashboard.seen, page: dashboard.page, offline: service.offline != nil))
                await service.refresh()
            }
        }
        .onChange(of: dashboard.page) { dashboard.wake() }
    }

    private var sidebar: some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 10) {
                Orb().frame(width: 28, height: 28)
                VStack(alignment: .leading, spacing: 0) {
                    Text("語音助教").font(.system(size: 16, weight: .bold))
                    Text("版本 \(App.shared.state.version)").font(.caption2).foregroundStyle(look.theme.muted)
                }
            }
            .padding(.top, 48).padding(.bottom, 18).padding(.horizontal, 8)
            ForEach(Page.allCases.filter { $0 != .usage || service.on("usage") }) { page in
                let on = dashboard.page == page
                Button { dashboard.page = page } label: {
                    HStack(spacing: 11) {
                        Image(systemName: page.icon).font(.system(size: 14, weight: .semibold)).frame(width: 20)
                        Text(page.rawValue).fontWeight(on ? .semibold : .regular)
                        Spacer()
                    }
                    .foregroundStyle(on ? look.theme.onAccent : look.theme.muted)
                    .padding(.horizontal, 12).padding(.vertical, 9)
                    .background(on ? AnyShapeStyle(look.theme.gradient) : AnyShapeStyle(.clear), in: RoundedRectangle(cornerRadius: min(look.theme.radius, 12), style: .continuous))
                    .shadow(color: on ? look.theme.glowColor : .clear, radius: 8)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain).accessibilityAddTraits(on ? .isSelected : [])
            }
            Spacer()
        }
        .padding(.horizontal, 14).padding(.bottom, 18)
        .frame(width: 196)
        .frame(maxHeight: .infinity)
        .background(look.theme.sidebar)
        .overlay(alignment: .trailing) { Rectangle().fill(look.theme.dark ? .white.opacity(0.06) : .black.opacity(0.06)).frame(width: 1) }
    }
}

private struct OfflineBar: View {
    let message: String
    @State private var working = false

    var body: some View {
        HStack {
            Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange)
            Text(message).font(.callout)
            Spacer()
            Button("重新啟動背景服務") {
                working = true
                Task { await Service.shared.restart(); working = false }
            }
            .disabled(working)
        }
        .padding(14)
        .background(.orange.opacity(0.14))
    }
}

// MARK: - 功能開關

struct FeatureRow: View {
    let feature: Feature

    private static let icons = ["langcheck": "character.book.closed.fill", "handoff": "arrow.triangle.2.circlepath", "speak": "speaker.wave.2.fill",
                                "step_announce": "list.number", "avatar_chat": "bubble.left.and.bubble.right.fill", "backup": "externaldrive.fill",
                                "global_backup": "clock.arrow.circlepath", "records_backup": "tray.and.arrow.up.fill", "usage": "chart.bar.xaxis", "token_weekly": "calendar", "auto_block_credential": "lock.shield.fill"]

    private var what: String {
        (feature.locked.isEmpty ? "" : "要先打開「\(feature.locked)」。") + feature.what
            + (feature.skills.isEmpty ? "" : "。連同 \(feature.skills.map { "/\u{2060}\($0)" }.joined(separator: "、")) 一起開關")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            toggle
            if feature.isGuard, feature.on { GuardTimer(until: feature.open_until ?? 0) }
        }
    }

    private var toggle: some View {
        Toggle(isOn: Binding(get: { feature.on }, set: { on in
            if feature.isGuard, !on { Task { await Service.shared.credential("off") }; return }
            Task { await Service.shared.act("/api/feature", ["key": feature.key, "on": on], done: "\(feature.name)已\(on ? "開啟" : "關閉")" + (feature.isGuard ? "。已經開著的對話如果沒有生效，重開一次。" : "")) }
        })) {
            HStack(spacing: 12) {
                IconBadge(icon: Self.icons[feature.key] ?? "gearshape.fill", on: feature.on, size: 36)
                VStack(alignment: .leading, spacing: 2) {
                    Text(feature.name).fontWeight(.medium)
                    Text(what).font(.caption).foregroundStyle(Look.shared.theme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .disabled(!feature.locked.isEmpty)
        .padding(.leading, feature.parent.isEmpty || feature.parent == "avatar" ? 0 : 22)
        .help(feature.last_run.map { "上次執行 \(Show.ago($0))" } ?? "還沒執行過")
    }
}

/// 金鑰檔防護開著時，開關下面那一列：暫時開放多久，或開放到幾點。
private struct GuardTimer: View {
    let until: Double
    @State private var time = "60"
    @State private var hours = false
    @State private var working = false

    var body: some View {
        HStack(spacing: 8) {
            if until > 0 {
                Text("暫時開放到 \(Show.moment(until))，Claude 要打開金鑰檔時會先問你。").foregroundStyle(.orange).fixedSize(horizontal: false, vertical: true)
                Button("提早結束") { run("close") }
            } else {
                TextField("時間", text: $time).field().frame(width: 52).onSubmit(open)
                Picker("單位", selection: $hours) { Text("分鐘").tag(false); Text("小時").tag(true) }.pickerStyle(.segmented).labelsHidden().fixedSize()
                Button("暫時開放", action: open)
            }
        }
        .font(.callout)
        .disabled(working)
        .padding(.leading, 48)
    }

    private func open() { run("open", time.trimmingCharacters(in: .whitespaces) + (hours ? "h" : "m")) }

    private func run(_ command: String, _ time: String? = nil) {
        working = true
        Task {
            if let time { await Service.shared.credential(command, time) } else { await Service.shared.credential(command) }
            working = false
        }
    }
}

// MARK: - 總覽

private struct OverviewPage: View {
    @State private var service = Service.shared
    @State private var names = ""
    @State private var finishing: (group: TodoGroup, index: Int)?

    var body: some View {
        Board(title: "總覽", subtitle: summary) {
            if let state = service.state {
                tiles(state)
                if !state.errors.isEmpty {
                    Card("最近一天的錯誤") {
                        ForEach(Array(state.errors.enumerated()), id: \.offset) { Text($1).font(.system(.caption, design: .monospaced)).textSelection(.enabled) }
                    }
                }
                Card("功能開關", note: "會自己執行的功能。說話和人物的開關在「互動」。") {
                    LazyVGrid(columns: [GridItem(.adaptive(minimum: 300), spacing: 26, alignment: .top)], spacing: 18) {
                        let listed = state.features.filter { $0.tab == "overview" }
                        ForEach(listed.filter(\.parent.isEmpty)) { top in // 底下的開關跟上一層放在一起
                            VStack(alignment: .leading, spacing: 14) { ForEach(family(of: top, in: listed)) { FeatureRow(feature: $0) } }
                        }
                    }
                }
                HStack(alignment: .top, spacing: 16) { // 左右各自往下排，長短不同也不會空一塊
                    if service.on("backup") {
                        VStack(spacing: 16) {
                            global(state.backup)
                            projects(state.backup)
                        }
                    }
                    if service.on("handoff") {
                        VStack(spacing: 16) {
                            todos(state.todos)
                            today(state.today)
                        }
                    }
                }
            } else {
                ProgressView().frame(maxWidth: .infinity)
            }
        }
        .confirmationDialog("把這項標記完成？", isPresented: Binding(get: { finishing != nil }, set: { if !$0 { finishing = nil } }), presenting: finishing) { item in
            Button("標記完成") {
                Task {
                    await service.act("/api/todo/done", ["folder": item.group.folder, "index": item.index, "text": item.group.items[item.index]], done: "已標記完成")
                }
            }
        } message: { Text($0.group.items[$0.index].prefix(160)) }
    }

    private func family(of top: Feature, in listed: [Feature]) -> [Feature] {
        [top] + listed.filter { $0.parent == top.key }.flatMap { family(of: $0, in: listed) }
    }

    private var changed: [String] { service.check?.projects.filter { $0.state == "changed" }.map(\.name) ?? [] }

    private var summary: String {
        guard let state = service.state else { return "讀取中" }
        var problems: [String] = []
        if !state.errors.isEmpty { problems.append("\(state.errors.count) 筆錯誤") }
        if service.on("backup"), !state.backup.last.isEmpty, !state.backup.ok { problems.append("上次備份沒有成功") }
        if !changed.isEmpty { problems.append("\(changed.count) 個專案改過還沒備份") }
        return problems.isEmpty ? "一切正常" : "要注意：" + problems.joined(separator: "、")
    }

    private func tiles(_ state: ServerState) -> some View {
        let last = state.features.first { $0.key == "global_backup" }?.last_run
        let todos = state.todos.reduce(0) { $0 + $1.items.count }
        let backup = service.on("backup"), handoff = service.on("handoff")
        return LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 14), count: backup ? 3 + (handoff ? 1 : 0) : 3), spacing: 14) {
            Tile(icon: "switch.2", label: "開著的功能", value: "\(state.features.filter(\.on).count) / \(state.features.count)")
            if backup {
                Tile(icon: "externaldrive.fill", label: "全域備份", value: Show.ago(last), alert: !state.backup.last.isEmpty && !state.backup.ok)
                Tile(icon: "folder.fill", label: "專案備份", value: service.check == nil ? "檢查中" : changed.isEmpty ? "都是最新" : "\(changed.count) 個有改動", alert: !changed.isEmpty)
            }
            if handoff { Tile(icon: "checklist", label: "待辦", value: "\(todos) 項") }
        }
    }

    /// 開關關著的話，排程有裝也不會備份。
    private func daily(_ scheduled: Bool) -> String {
        if !service.on("global_backup") { return "每天的自動備份沒有打開，要用的話到上面的「功能開關」打開「全域備份」。" }
        return scheduled ? "每天中午 12:00 自動備份，有變更才推上 GitHub。" : "還沒設定每天的自動備份。"
    }

    private func global(_ backup: Backup) -> some View {
        Card(title: "全域備份", note: daily(backup.scheduled)) {
            Button("立刻備份") { Task { await service.act("/api/backup", ["what": "global"], done: "開始備份全域設定") } }.disabled(backup.job.running)
        } content: {
            Label(backup.last.isEmpty ? "還沒備份過。" : backup.last, systemImage: backup.ok ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                .font(.callout).foregroundStyle(backup.ok ? Color.green : .orange)
            if backup.job.running { HStack { ProgressView().controlSize(.small); Text("正在備份：\(backup.job.what)") } }
            if !backup.job.running, !backup.job.result.isEmpty { Text(backup.job.result).font(.callout).textSelection(.enabled) }
            if !backup.skipped.isEmpty {
                DisclosureGroup {
                    ForEach(backup.skipped, id: \.self) { Text($0).font(.caption).textSelection(.enabled) }
                } label: { Text("\(backup.skipped.count) 個檔案因為疑似祕密或本機資訊沒有備份").font(.callout) }
            }
        }
    }

    private func projects(_ backup: Backup) -> some View {
        Card(title: "專案備份", note: service.check.map { "剛才檢查過 \($0.projects.count) 個專案，花了 \(String(format: "%.1f", $0.seconds)) 秒。" } ?? "正在檢查有沒有改動。") {
            if !changed.isEmpty {
                Button("備份有改動的 \(changed.count) 個") { back(changed) }.buttonStyle(.main).disabled(backup.job.running)
            }
        } content: {
            Text("備份的是 CLAUDE.md、自己寫的 skill 和 hook；沒有用 git 的專案，整個資料夾都會備份。").font(.caption).foregroundStyle(Look.shared.theme.muted).fixedSize(horizontal: false, vertical: true)
            let fine = backup.projects.filter { state($0) == "same" }
            ForEach(backup.projects.filter { state($0) != "same" }) { row($0, busy: backup.job.running) } // 要處理的才攤開
            if !fine.isEmpty {
                DisclosureGroup {
                    ForEach(fine) { row($0, busy: backup.job.running) }
                } label: { Label("\(fine.count) 個都是最新的", systemImage: "checkmark.circle.fill").font(.callout).foregroundStyle(.green) }
            }
            HStack {
                TextField("其他專案名稱，用空白分隔", text: $names).field()
                Button("備份") {
                    let list = names.split { $0.isWhitespace || ",，、".contains($0) }.map(String.init)
                    names = ""
                    back(list)
                }
                .disabled(names.trimmingCharacters(in: .whitespaces).isEmpty || backup.job.running)
            }
        }
    }

    private func state(_ project: Backup.Project) -> String? { service.check?.projects.first { $0.name == project.name }?.state }

    private func row(_ project: Backup.Project, busy: Bool) -> some View {
        let check = service.check?.projects.first { $0.name == project.name }
        return HStack(spacing: 10) {
            Circle().fill(check?.state == "changed" ? .orange : check?.state == "same" ? .green : .gray).frame(width: 8, height: 8)
            VStack(alignment: .leading, spacing: 1) {
                Text(project.name).font(.callout.weight(.medium)).lineLimit(1)
                Text(describe(project, check)).font(.caption).foregroundStyle(check?.state == "changed" ? .orange : Look.shared.theme.muted).lineLimit(1)
            }
            Spacer()
            if check?.state == "changed" { Button("備份") { back([project.name]) }.disabled(busy) }
        }
    }

    private func describe(_ project: Backup.Project, _ check: BackupCheck.Item?) -> String {
        switch check?.state {
        case "changed": "有改動：\(check?.files.joined(separator: "、") ?? "")"
        case "gone": "找不到這個專案資料夾"
        case "same": "最新，上次備份 \(Show.ago(project.time))"
        default: "上次備份 \(Show.ago(project.time))"
        }
    }

    private func back(_ names: [String]) {
        Task { await service.act("/api/backup", ["what": "projects", "names": names], done: "開始備份 \(names.joined(separator: "、"))") }
    }

    private func todos(_ groups: [TodoGroup]) -> some View {
        Card("待辦") {
            if groups.isEmpty { Text("沒有待辦，全部清空了。").foregroundStyle(Look.shared.theme.muted) }
            ForEach(groups) { group in
                Text(group.project).font(.caption.bold()).foregroundStyle(Look.shared.theme.muted)
                ForEach(Array(group.items.enumerated()), id: \.offset) { index, text in
                    HStack(alignment: .firstTextBaseline, spacing: 9) {
                        Button { finishing = (group, index) } label: { Image(systemName: "circle").foregroundStyle(Look.shared.theme.muted) }.buttonStyle(.plain).help("標記完成")
                        Text(text).font(.callout).lineLimit(4).help(text).textSelection(.enabled)
                    }
                }
            }
        }
    }

    private func today(_ items: [Today]) -> some View {
        Card("今天的工作") {
            if items.isEmpty { Text("今天還沒有工作紀錄。").foregroundStyle(Look.shared.theme.muted) }
            ForEach(items.reversed()) { item in
                VStack(alignment: .leading, spacing: 3) {
                    HStack { Text(item.project).font(.callout.weight(.medium)); Spacer(); Text(Show.ago(item.time)).font(.caption).foregroundStyle(Look.shared.theme.muted) }
                    if !item.summary.isEmpty { Text(item.summary).font(.caption).foregroundStyle(Look.shared.theme.muted).lineLimit(3).help(item.summary) }
                }
            }
        }
    }
}
