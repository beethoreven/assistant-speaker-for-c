// 控制台的「用量」與「Skill」兩頁。都是打開才讀。
import AppKit
import Charts
import SwiftUI
import UniformTypeIdentifiers

// MARK: - 用量

struct UsagePage: View {
    @State private var service = Service.shared
    @State private var period = "week"
    @State private var folder = ""
    @State private var usage: Usage?
    @State private var problem = ""
    @State private var round = 0

    private static let periods = [("today", "今天"), ("week", "這一週"), ("month", "近 30 天")]

    var body: some View {
        Board(title: "用量", subtitle: "占比照官方的百分比分配，1 代表整個上限") {
            Picker("期間", selection: $period) { ForEach(Self.periods, id: \.0) { Text($0.1).tag($0.0) } }.pickerStyle(.segmented).labelsHidden().fixedSize()
            Button("重新計算") { round += 1 }.disabled(usage == nil && problem.isEmpty)
        } content: {
            if !problem.isEmpty { Card { Label("算不出來：\(problem)", systemImage: "exclamationmark.triangle.fill").foregroundStyle(.orange) } }
            if let usage {
                summary(usage)
                charts(usage)
                sessions(usage)
                weeks(usage)
            } else if problem.isEmpty {
                Card { HStack { ProgressView().controlSize(.small); Text("計算中，第一次要十幾秒。") } }
            }
        }
        .task(id: "\(period) \(round)") { await load() }
    }

    private func load() async {
        usage = nil
        problem = ""
        do {
            let new = try await service.get("/api/usage?period=\(period)", Usage.self)
            if !new.sessions.contains(where: { $0.project == folder }) { folder = "" }
            usage = new
        } catch {
            if !Task.isCancelled { problem = error.localizedDescription }
        }
    }

    @ViewBuilder private func summary(_ usage: Usage) -> some View {
        LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 14), count: 3), spacing: 14) {
            Tile(icon: "sum", label: usage.sync.machines.isEmpty ? "這台電腦合計" : "所有電腦合計", value: Show.tokens(usage.total.tokens), note: "token")
            Tile(icon: "calendar", label: "占一週上限", value: Show.ratio(usage.total.share.week))
            Tile(icon: "flame.fill", label: "最忙的 5 小時", value: Show.ratio(usage.total.peak))
        }
        if let promotion = usage.promotion {
            Text("\(promotion.name)進行中（到 \(Show.moment(promotion.end))），這期間的用量只算 \(promotion.factor.formatted())，占比已經折算。").font(.callout).foregroundStyle(Look.shared.theme.muted)
        }
        Text(sync(usage)).font(.callout).foregroundStyle(Look.shared.theme.muted)
    }

    /// 別台電腦的用量拿到哪裡了。
    private func sync(_ usage: Usage) -> String {
        if !usage.sync.on { return "「用量在幾台電腦之間同步」是關的，只看得到這台。還有別台也在用 Claude 的話，它用掉的會算到這台的對話上；到總覽打開，每台都要開。" }
        var said = usage.sync.machines.map { "\($0.name) 最後一次用量：\(Show.moment($0.last))。" }
        if said.isEmpty { said = ["還沒有別台電腦的用量。另一台也要打開同步，它每小時傳一次。"] }
        if !usage.sync.problem.isEmpty { said.append("這次沒有同步成功，先用上次的：\(usage.sync.problem)") }
        return said.joined()
    }

    private struct Bar: Identifiable { let id: String; let value: Double }

    /// 每天花了多少（照 API 價目折算，只用來比較大小）、哪個專案用最多。
    private func charts(_ usage: Usage) -> some View {
        var days: [String: Double] = [:], projects: [String: Double] = [:]
        for session in usage.sessions {
            projects[session.project, default: 0] += session.share.week ?? 0
            if session.detail.days.isEmpty { days[Show.day(session.last), default: 0] += session.cost }
            for day in session.detail.days { days[day.name, default: 0] += day.cost }
        }
        if usage.elsewhere >= 0.001 { projects["別處"] = usage.elsewhere }
        let daily = days.sorted { $0.key < $1.key }.map { Bar(id: String($0.key.suffix(5)), value: $0.value) }
        let top = projects.sorted { $0.value > $1.value }.prefix(6)
        let theme = Look.shared.theme
        return LazyVGrid(columns: [GridItem(.adaptive(minimum: 330), spacing: 16, alignment: .top)], spacing: 16) {
            Card("每天的用量", note: "照 API 價目折算成美元，只用來比較大小，不是要付的錢。") {
                Chart(daily) { bar in
                    BarMark(x: .value("日期", bar.id), y: .value("美元", bar.value), width: .ratio(0.55)).foregroundStyle(theme.gradient).cornerRadius(5)
                }
                .chartYAxis { AxisMarks(position: .leading) { AxisGridLine().foregroundStyle(theme.track); AxisValueLabel().foregroundStyle(theme.muted) } }
                .chartXAxis { AxisMarks { AxisValueLabel().foregroundStyle(theme.muted) } }
                .frame(height: 170)
            }
            Card("哪個專案用最多", note: usage.elsewhere >= 0.001 ? "占一週上限。「別處」是這裡沒有紀錄的用量，例如 Claude 的聊天。" : "占一週上限") {
                ForEach(Array(top), id: \.key) { name, share in
                    VStack(spacing: 6) {
                        HStack { Text(name).font(.callout).lineLimit(1); Spacer(); Text(Show.ratio(share)).font(.callout.weight(.semibold)).monospacedDigit() }
                        Meter(value: share / max(top.first?.value ?? 1, 0.0001))
                    }
                }
            }
        }
    }

    private func sessions(_ usage: Usage) -> some View {
        let shown = usage.sessions.filter { folder.isEmpty || $0.project == folder }
        return Card(title: "每個對話", note: "\(shown.count) 個") {
            Picker("資料夾", selection: $folder) {
                Text("全部資料夾").tag("")
                ForEach(Set(usage.sessions.map(\.project)).sorted(), id: \.self) { Text($0).tag($0) }
            }
            .labelsHidden().fixedSize()
        } content: {
            if shown.isEmpty { Text("這段期間沒有用量。").foregroundStyle(Look.shared.theme.muted) }
            ForEach(shown) { session in
                DisclosureGroup {
                    Breakdown(title: "誰用掉的", parts: session.detail.sources)
                    Breakdown(title: "用在哪一種 token", parts: session.detail.kinds)
                    Breakdown(title: "哪個模型", parts: session.detail.models)
                    if session.detail.days.count > 1 { Breakdown(title: "哪一天", parts: session.detail.days) }
                    Text("共 \(session.calls.formatted()) 次呼叫，照 API 價目折算約 \(session.cost, specifier: "%.2f") 美元。").font(.caption).foregroundStyle(Look.shared.theme.muted)
                } label: {
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(session.title).lineLimit(1)
                            Text("\(session.project)　\(usage.sync.machines.isEmpty ? "" : (session.machine.isEmpty ? usage.sync.here : session.machine) + "　")\(Show.day(session.last))").font(.caption).foregroundStyle(Look.shared.theme.muted)
                        }
                        Spacer()
                        Number(name: "token", value: Show.tokens(session.tokens))
                        Number(name: "最忙 5 小時", value: Show.ratio(session.peak))
                        Number(name: "一週", value: Show.ratio(session.share.week))
                    }
                }
            }
        }
    }

    private func weeks(_ usage: Usage) -> some View {
        Card("每週總結", note: "額度重設時結算上一週，永久保留。") {
            ResetTime(reset: usage.reset) { round += 1 }
            Rectangle().fill(Look.shared.theme.track).frame(height: 1)
            if usage.weeks.isEmpty {
                Text(usage.weekly_on ? "還沒有結束的一週可以存。" : "「每週用量總結」是關的，到總覽打開就會開始存。").foregroundStyle(Look.shared.theme.muted)
            }
            ForEach(usage.weeks) { week in
                DisclosureGroup {
                    Breakdown(title: "哪個資料夾", parts: week.folders)
                    Text("用最多的對話").font(.caption.bold()).foregroundStyle(Look.shared.theme.muted)
                    ForEach(Array(week.sessions.prefix(8).enumerated()), id: \.offset) { _, session in
                        HStack {
                            Text("\(session.project)：\(session.title)").lineLimit(1)
                            Spacer()
                            Text(Show.tokens(session.tokens)).monospacedDigit()
                            Text(Show.ratio(session.share_max)).monospacedDigit().frame(width: 70, alignment: .trailing)
                        }
                        .font(.callout)
                    }
                } label: {
                    HStack {
                        Text("\(week.start.prefix(10)) 到 \(week.end.prefix(10))")
                        Spacer()
                        Number(name: "token", value: Show.tokens(week.tokens))
                        Number(name: "最忙 5 小時", value: Show.ratio(week.peak_max))
                        Number(name: "一週", value: Show.ratio(week.share_max))
                    }
                }
            }
        }
    }
}

/// 每週額度什麼時候重設。查到過官方時間就以官方的為準，沒有才讓使用者自己填。
private struct ResetTime: View {
    let reset: Usage.Reset
    let changed: () -> Void
    @State private var weekday = 0
    @State private var time = Date()

    private static let clock = Date.VerbatimFormatStyle(format: "\(hour: .twoDigits(clock: .twentyFourHour, hourCycle: .zeroBased)):\(minute: .twoDigits)", timeZone: .current, calendar: .current)
    private var filled: String { time.formatted(Self.clock) }

    var body: some View {
        LabeledContent("額度重設的時間") {
            if reset.source == "official" {
                Text("\(Show.weekdays[reset.weekday]) \(reset.time)（官方的時間）").foregroundStyle(Look.shared.theme.muted)
            } else {
                if reset.source == "unknown" { Text("還不知道，先從星期一算").font(.caption).foregroundStyle(.orange) }
                Picker("星期", selection: $weekday) { ForEach(Show.weekdays.indices, id: \.self) { Text(Show.weekdays[$0]).tag($0) } }.labelsHidden().fixedSize()
                DatePicker("時間", selection: $time, displayedComponents: .hourAndMinute).labelsHidden().fixedSize()
                Button("儲存") {
                    Task { await Service.shared.act("/api/usage/reset", ["weekday": weekday, "time": filled], done: "已記住額度重設的時間"); changed() }
                }
                .disabled(reset.source == "own" && weekday == reset.weekday && filled == reset.time)
            }
        }
        .help("在 Claude 的用量畫面看得到每週額度什麼時候重設")
        .onAppear {
            weekday = reset.weekday
            let parts = reset.time.split(separator: ":").compactMap { Int($0) }
            time = Calendar.current.date(bySettingHour: parts.first ?? 0, minute: parts.last ?? 0, second: 0, of: Date()) ?? Date()
        }
    }
}

private struct Number: View {
    let name, value: String

    var body: some View {
        VStack(alignment: .trailing, spacing: 1) {
            Text(value).monospacedDigit()
            Text(name).font(.caption2).foregroundStyle(Look.shared.theme.muted)
        }
        .frame(width: 78, alignment: .trailing)
    }
}

private struct Breakdown: View {
    let title: String
    let parts: [Part]

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(title).font(.caption.bold()).foregroundStyle(Look.shared.theme.muted)
            ForEach(parts.filter { $0.cost > 0 }) { part in
                HStack {
                    Text(part.name).lineLimit(1).frame(maxWidth: .infinity, alignment: .leading)
                    Meter(value: part.part).frame(width: 130)
                    Text(part.tokens.map(Show.tokens) ?? "").monospacedDigit().frame(width: 62, alignment: .trailing)
                    Text(Show.ratio(part.part)).monospacedDigit().frame(width: 74, alignment: .trailing)
                }
                .font(.callout)
            }
        }
        .padding(.vertical, 3)
    }
}

// MARK: - Skill

struct SkillsPage: View {
    @State private var service = Service.shared
    @State private var data: Skills?
    @State private var problem = ""
    @State private var search = ""
    @State private var group = ""
    @State private var sub = ""
    @State private var selected: Set<String> = []
    @State private var saving = false
    @State private var arranging = false
    /// 正要放進新分類的 skill。
    @State private var filing: Skill?

    private var groups: [Skills.Category] {
        let unsorted = data?.skills.contains { ($0.sub ?? "").isEmpty } == true
        return (data?.categories ?? []) + (unsorted ? [.init(name: "未分類", subs: [])] : [])
    }

    private var shown: [Skill] {
        (data?.skills ?? []).filter { skill in
            (group.isEmpty || skill.group == group) && (sub.isEmpty || skill.sub == sub)
                && (search.isEmpty || skill.name.localizedCaseInsensitiveContains(search) || skill.description.localizedCaseInsensitiveContains(search))
        }
    }

    var body: some View {
        Board(title: "Skill", subtitle: data.map { "共 \($0.skills.count) 個，勾選後可以存成安裝包，按分類可以換" } ?? "讀取中") {
            Button("整理分類…") { arranging = true }.disabled(data == nil)
            Button(selected.isEmpty ? "儲存安裝包" : "儲存安裝包（\(selected.count) 個）") { save() }.buttonStyle(.main).disabled(selected.isEmpty || saving)
        } content: {
            HStack(spacing: 10) {
                TextField("搜尋名稱或說明", text: $search).field()
                Picker("分類", selection: $group) {
                    Text("全部").tag("")
                    ForEach(groups, id: \.name) { Text($0.name).tag($0.name) }
                }
                .labelsHidden().fixedSize().onChange(of: group) { sub = "" }
                if let subs = groups.first(where: { $0.name == group })?.subs, !subs.isEmpty {
                    Picker("細分", selection: $sub) {
                        Text("全部").tag("")
                        ForEach(subs, id: \.self) { Text($0).tag($0) }
                    }
                    .labelsHidden().fixedSize()
                }
            }
            if let sync = data?.sync, sync.on { synced(sync) }
            if !problem.isEmpty {
                Card { Label("讀不到 skill 清單：\(problem)", systemImage: "exclamationmark.triangle.fill").foregroundStyle(.orange) }
            } else if data != nil, shown.isEmpty {
                Card { Text("沒有符合的 skill。").foregroundStyle(Look.shared.theme.muted) }
            }
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 320), spacing: 16, alignment: .top)], spacing: 16) { ForEach(shown) { row($0) } }
        }
        .task { await load() }
        .task(id: data?.sync.running) { // 正在跟另一台同步：看到做完，拿到新的分類馬上換
            while data?.sync.running == true, !Task.isCancelled {
                try? await Task.sleep(for: .seconds(1))
                if !arranging { await load() }
            }
        }
        .sheet(isPresented: $arranging) { CategoryEditor(groups: data?.editable ?? []) { Task { await load() } } }
        .sheet(item: $filing) { skill in NewCategory(skill: skill, groups: data?.categories.map(\.name) ?? []) { file(skill, $0, $1) } }
    }

    private func load() async {
        do {
            data = try await service.get("/api/skills", Skills.self)
            problem = ""
            if !group.isEmpty, !groups.contains(where: { $0.name == group }) { group = "" } // 正在看的分類被改名或刪掉
            if !sub.isEmpty, groups.first(where: { $0.name == group })?.subs.contains(sub) != true { sub = "" }
        } catch is CancellationError {
        } catch { problem = error.localizedDescription }
    }

    private func file(_ skill: Skill, _ group: String, _ sub: String) { act("category", ["skill": skill.name, "group": group, "sub": sub]) }

    private func act(_ action: String, _ body: [String: Any] = [:]) {
        Task {
            await service.act("/api/skills/\(action)", body)
            await load()
        }
    }

    /// 分類名稱最長 30 個字，放在按鈕上會把問題擠掉。
    private func brief(_ name: String) -> String { name.count > 8 ? name.prefix(7) + "…" : name }

    /// 分類跟其他電腦同步的樣子：拿到什麼、有沒有要選的、上次是什麼時候。
    @ViewBuilder private func synced(_ sync: Skills.Sync) -> some View {
        if sync.news != nil || !sync.apart.isEmpty {
            Card {
                if let news = sync.news {
                    HStack(alignment: .top) {
                        VStack(alignment: .leading, spacing: 4) {
                            Label("從你的另一台電腦拿到新的分類", systemImage: "arrow.triangle.2.circlepath.circle.fill").foregroundStyle(.green)
                            ForEach(news.changes, id: \.self) { Text("• \($0)") }
                            Text(Show.moment(news.time)).font(.caption).foregroundStyle(Look.shared.theme.muted)
                        }
                        Spacer()
                        Button("知道了") { act("seen") }
                    }
                }
                ForEach(sync.apart) { item in
                    HStack {
                        Label("「\(item.skill)」兩台放的地方不一樣，要用哪一個？", systemImage: "questionmark.circle.fill").foregroundStyle(.orange)
                        Spacer()
                        Button("這台的「\(brief(item.here))」") { act("choose", ["skill": item.skill, "use": "here"]) }.help(item.here)
                        Button("另一台的「\(brief(item.there))」") { act("choose", ["skill": item.skill, "use": "there"]) }.help(item.there)
                    }
                }
            }
        }
        HStack(spacing: 6) {
            if sync.running { ProgressView().controlSize(.mini) }
            Text(sync.running ? "正在跟你的其他電腦同步分類" : !sync.problem.isEmpty ? "分類還沒同步，下次打開這頁會再試。（\(sync.problem)）"
                : sync.time.map { "分類會跟你的其他電腦同步，上次同步：\(Show.ago($0))" } ?? "分類會跟你的其他電腦同步")
        }
        .font(.caption).foregroundStyle(Look.shared.theme.muted)
    }

    /// 分類標籤，按下去就能換。
    private func category(_ skill: Skill) -> some View {
        let name = [skill.sub, skill.group].compactMap { $0 }.first { !$0.isEmpty } ?? "未分類"
        return Menu {
            ForEach(data?.categories ?? [], id: \.name) { group in
                if !group.subs.isEmpty {
                    Section(group.name) {
                        ForEach(group.subs, id: \.self) { sub in
                            Toggle(sub, isOn: Binding(get: { skill.group == group.name && skill.sub == sub }, set: { _ in file(skill, group.name, sub) }))
                        }
                    }
                }
            }
            Divider()
            Button("新的分類…") { filing = skill }
            if !(skill.sub ?? "").isEmpty { Button("變回未分類") { file(skill, "", "") } }
        } label: { Tag(text: name) }
            .toggleStyle(.automatic) // 選單裡要用系統的勾選，不然控制台的開關外觀會被拆成好幾列
            .menuStyle(.button).buttonStyle(.plain).menuIndicator(.hidden).fixedSize().accessibilityLabel("\(skill.name) 的分類：\(name)")
    }

    private static let icons = ["開發": "hammer.fill", "測試": "checkmark.seal.fill", "除錯": "ant.fill", "建置": "shippingbox.fill", "功能": "sparkles",
                                "文件": "doc.text.fill", "語音助教": "person.wave.2.fill", "參考別人": "books.vertical.fill", "外面抓的": "arrow.down.circle.fill"]

    private func row(_ skill: Skill) -> some View {
        let picked = selected.contains(skill.name)
        return Card {
            HStack(alignment: .top, spacing: 12) {
                IconBadge(icon: Self.icons[skill.sub ?? ""] ?? "puzzlepiece.extension.fill", size: 38)
                VStack(alignment: .leading, spacing: 4) {
                    Text(skill.name).fontWeight(.semibold).lineLimit(1)
                    category(skill)
                }
                Spacer(minLength: 4)
                Button { if picked { selected.remove(skill.name) } else { selected.insert(skill.name) } } label: {
                    Image(systemName: picked ? "checkmark.circle.fill" : "circle").font(.title3).foregroundStyle(picked ? AnyShapeStyle(Look.shared.theme.gradient) : AnyShapeStyle(Look.shared.theme.muted))
                }
                .buttonStyle(.plain).accessibilityLabel("選取 \(skill.name)").accessibilityAddTraits(picked ? .isSelected : [])
            }
            if skill.description != skill.short, !skill.description.isEmpty {
                DisclosureGroup {
                    Text(skill.description).font(.callout).foregroundStyle(Look.shared.theme.muted).textSelection(.enabled)
                } label: { Text(skill.short).font(.callout).foregroundStyle(Look.shared.theme.muted).lineLimit(3).multilineTextAlignment(.leading) }
            } else {
                Text(skill.short).font(.callout).foregroundStyle(Look.shared.theme.muted)
            }
            Text("\(skill.files) 個檔案，\(Show.size(skill.size))，更新於 \(Show.ago(skill.updated))").font(.caption2).foregroundStyle(Look.shared.theme.muted)
        }
    }

    private func save() {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = selected.count == 1 ? "\(selected.first ?? "skill").zip" : "skills.zip"
        panel.allowedContentTypes = [.zip]
        guard panel.runModal() == .OK, let url = panel.url else { return }
        saving = true
        Task {
            do {
                try await service.post("/api/skills/package", ["names": selected.sorted()]).write(to: url)
                service.say("已儲存 \(url.lastPathComponent)")
            } catch {
                service.say("打包失敗：\(error.localizedDescription)")
            }
            saving = false
        }
    }
}
