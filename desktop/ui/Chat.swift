// 對 Claude 說話：先選分類，再選開新對話或既有的對話，最後輸入。
import AppKit
import SwiftUI

struct Conversation: Decodable, Identifiable, Hashable {
    let id: String
    let title: String
    let folder: String
    let starred: Bool
    let used: Double
    let live: Bool

    var name: String { title.isEmpty ? "（還沒有標題）" : title }
}

struct Category: Identifiable, Hashable {
    static let starred = "starred"
    static let none = "none"

    let id: String
    let name: String
    let icon: String
    let conversations: [Conversation]
    /// 新對話開在哪裡；不能開新對話的分類是空的。
    let folder: String?
}

extension QueueItem {
    /// 沒有送到的原因。
    var reason: String { problem.isEmpty && state == "unsure" ? "不確定有沒有送到" : problem }
}

@MainActor @Observable final class Talk {
    enum Target: Equatable {
        case new(folder: String)
        case existing(String)
    }

    enum Place: Equatable {
        case categories
        case list(String)
        case compose(Target, from: String)
    }

    var open = false
    var ask: AskItem?
    var text = ""
    var note = ""
    var focus = 0
    var place = Place.categories {
        didSet {
            note = ""
            sent = nil
            if case .list = place { App.shared.send("browse") } // 對話框可能已經開很久了
        }
    }
    var library: [Conversation] = [] {
        didSet {
            browsed = true
            left.formUnion(oldValue.map(\.id))
            left.subtract(library.map(\.id))
        }
    }
    /// 清單讀完過一次。在那之前找不到對話，不代表它不在了。
    private var browsed = false
    /// 原本在清單上，後來不見的：換掉、封存或刪掉了，說了也送不到。
    private var left: Set<String> = []
    /// Claude Code 已經信任的資料夾。還沒有對話的也要列出來，才能在那裡開新對話。
    private(set) var trusted: Set<String> = []
    /// 剛才開新對話送出的那句話。離開那個畫面就清掉：之後才開始或沒開成，都不能動到使用者現在的畫面。
    private var sent: String?

    /// 每次打開都重新讀，清單永遠是最新的。
    func prepare() {
        note = ""
        readFolders()
        App.shared.send("browse")
    }

    // MARK: 清單

    var categories: [Category] {
        let starred = library.filter(\.starred)
        var folders: [String] = []
        for conversation in library where !conversation.folder.isEmpty && !folders.contains(conversation.folder) { folders.append(conversation.folder) }
        folders += trusted.subtracting(folders).sorted { $0.localizedStandardCompare($1) == .orderedAscending }
        var found = starred.isEmpty ? [] : [Category(id: Category.starred, name: "釘選", icon: "pin.fill", conversations: starred, folder: nil)]
        found += folders.map { folder in
            Category(id: folder, name: (folder as NSString).lastPathComponent, icon: "folder", conversations: library.filter { $0.folder == folder }, folder: folder)
        }
        let loose = library.filter(\.folder.isEmpty)
        if !loose.isEmpty { found.append(Category(id: Category.none, name: "未分類", icon: "tray", conversations: loose, folder: nil)) }
        return found
    }

    func category(_ id: String) -> Category? { categories.first { $0.id == id } }

    func conversation(_ id: String) -> Conversation? { library.first { $0.id == id } }

    /// 接上的看對話自己回報的狀態；沒接上的只分得出有沒有人開著、還在不在。
    func status(_ id: String) -> String {
        if let session = App.shared.state.sessions.first(where: { $0.id == id }) { return session.status }
        if left.contains(id) { return "gone" }
        return conversation(id)?.live == true ? "elsewhere" : "asleep"
    }

    /// 不在任何對話裡的話：對話封存或刪掉了，或新對話還沒有開始。清單還沒讀完之前不判斷。
    var stranded: [QueueItem] {
        guard browsed else { return [] }
        let state = App.shared.state
        return state.queue.filter { item in
            (item.state == "waiting" || item.state == "unsure" || item.session.hasPrefix("new-")) && conversation(item.session) == nil && !state.sessions.contains { $0.id == item.session }
        }
    }

    private func readFolders() {
        struct Config: Decodable {
            struct Project: Decodable { let hasTrustDialogAccepted: Bool? }
            let projects: [String: Project]?
        }
        let file = URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent(".claude.json")
        let config = (try? Data(contentsOf: file)).flatMap { try? JSONDecoder().decode(Config.self, from: $0) }
        trusted = Set((config?.projects ?? [:]).filter { $0.value.hasTrustDialogAccepted == true }.keys
            .filter { !$0.contains("/scratch-workspaces/") && !$0.contains("/worktrees/") && FileManager.default.fileExists(atPath: $0) })
    }

    // MARK: 送出

    /// 朗讀關著時不會有聲音，不能說成會用說的。
    private var how: String {
        Service.shared.state?.features.first { $0.key == "speak" }?.on == false ? "朗讀沒開，回覆只有字幕。" : "回覆會用說的。"
    }

    func compose(_ target: Target, from category: String) {
        place = .compose(target, from: category)
        focus += 1
    }

    func send() {
        let words = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !words.isEmpty, case .compose(let target, _) = place else { return }
        switch target {
        case .new(let folder):
            App.shared.send("start", ["folder": folder, "text": words])
            sent = words
            text = ""
            note = "正在打開 Claude……"
        case .existing(let id) where status(id) == "gone":
            note = Self.gone + "打好的字會留著。"
            App.shared.send("browse")
        case .existing(let id): // 先排進去，由主程式保管到確定送到為止
            App.shared.send("say", ["session": id, "text": words])
            text = ""
            note = ""
        }
    }

    static let gone = "這個對話已經換掉、封存或刪掉了，請回上一步重新選。"

    /// Claude 的視窗換了對話（例如 /clear）。正對著舊的那一個，就跟過去。
    func moved(from old: String, to new: String) {
        guard case .compose(.existing(old), let category) = place else { return }
        place = .compose(.existing(new), from: category)
        note = "Claude 那邊換了對話，接下來的話會送到換過去的那一個。"
    }

    /// 使用者在 Claude 送出，新對話開始了。是剛才寫的那一個，之後就對著它說。
    func began(_ id: String) {
        guard case .compose(let target, let category) = place, case .new = target,
              App.shared.state.queue.contains(where: { $0.session == id && $0.text == sent }) else { return }
        place = .compose(.existing(id), from: category)
        note = "新對話開始了，\(how)"
    }

    /// 沒送出去的話，還給使用者。已經離開那個畫面，或正在打別的，就不放回去，留在排隊裡。
    func giveBack(_ words: String) {
        if sent == words, text.isEmpty,
           let item = App.shared.state.queue.first(where: { $0.text == words && $0.session.hasPrefix("new-") && $0.state != "sending" }) {
            text = words
            App.shared.send("cancel", ["id": item.id])
        } else {
            note += "\n那句話留在選分類的那一頁。"
        }
        if sent == words { sent = nil }
    }
}

struct ChatView: View {
    @Bindable var talk: Talk
    @State private var app = App.shared

    var body: some View {
        if !app.state.connected {
            ConnectView()
        } else {
            switch talk.place {
            case .categories: CategoryList(talk: talk)
            case .list(let id): ConversationList(talk: talk, id: id)
            case .compose(let target, let category): Compose(talk: talk, target: target, category: category)
            }
        }
        if !talk.note.isEmpty {
            Text(talk.note).font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            DownloadLink(reason: talk.note)
        }
    }
}

/// 原因是打不開桌面版的，放一個可以按的連結：文字裡的網址按不了。
private struct DownloadLink: View {
    let reason: String

    var body: some View {
        if reason.contains(Setup.download.absoluteString) { Link("下載 Claude 桌面版", destination: Setup.download).font(.caption) }
    }
}

/// 對話框上面那一排：回上一步、標題、收起來。
private struct Bar<Badge: View>: View {
    let title: String
    var detail = ""
    var back: (() -> Void)?
    @ViewBuilder var badge: () -> Badge

    var body: some View {
        HStack(spacing: 8) {
            if let back {
                Button(action: back) { Image(systemName: "chevron.left").fontWeight(.semibold).frame(width: 22, height: 22).contentShape(Rectangle()) }
                    .buttonStyle(.plain).foregroundStyle(.tint).help("回上一步").accessibilityLabel("回上一步")
            }
            VStack(alignment: .leading, spacing: 1) {
                HStack(spacing: 7) {
                    Text(title).font(.headline).lineLimit(1)
                    badge()
                }
                if !detail.isEmpty { Text(detail).font(.caption).foregroundStyle(.secondary).lineLimit(1) }
            }
            Spacer(minLength: 4)
            Button { App.shared.stage?.closeChat() } label: { Image(systemName: "xmark").font(.caption.bold()).frame(width: 20, height: 20).contentShape(Rectangle()) }
                .buttonStyle(.plain).foregroundStyle(.secondary).help("收起來").accessibilityLabel("收起來")
        }
    }
}

extension Bar where Badge == EmptyView {
    init(title: String, back: (() -> Void)? = nil) {
        self.init(title: title, back: back) { EmptyView() }
    }
}

private struct Row<Trailing: View>: View {
    let icon: String
    let title: String
    var detail = ""
    let action: () -> Void
    @ViewBuilder var trailing: () -> Trailing
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 9) {
                Image(systemName: icon).foregroundStyle(.tint).frame(width: 18)
                VStack(alignment: .leading, spacing: 1) {
                    Text(title).font(.callout).lineLimit(1)
                    if !detail.isEmpty { Text(detail).font(.caption).foregroundStyle(.secondary).lineLimit(1) }
                }
                Spacer(minLength: 6)
                trailing()
            }
            .padding(.horizontal, 8).padding(.vertical, 6)
            .background(.primary.opacity(hovering ? 0.08 : 0), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovering = $0 }
    }
}

private struct Height: PreferenceKey {
    static let defaultValue: CGFloat = 0
    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) { value = max(value, nextValue()) }
}

/// 清單最多這麼高，超過就捲動；少的時候框跟著變矮。
private struct Scrolling<Content: View>: View {
    var limit: CGFloat = 330
    @ViewBuilder let content: () -> Content
    @State private var height: CGFloat = 60

    var body: some View {
        ScrollView {
            VStack(spacing: 1, content: content)
                .background(GeometryReader { area in Color.clear.preference(key: Height.self, value: area.size.height) })
        }
        .frame(height: min(height, limit))
        .onPreferenceChange(Height.self) { new in MainActor.assumeIsolated { height = new } }
    }
}

// MARK: - 第一步：分類

private struct CategoryList: View {
    let talk: Talk

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Bar(title: "要去哪個分類？")
            Scrolling {
                ForEach(talk.categories) { category in
                    Row(icon: category.icon, title: category.name) { talk.place = .list(category.id) } trailing: {
                        if let status = busiest(category) { StatusDot(status: status) }
                        Text("\(category.conversations.count)").font(.caption).monospacedDigit().foregroundStyle(.secondary)
                        Image(systemName: "chevron.right").font(.caption2.bold()).foregroundStyle(.tertiary)
                    }
                }
            }
            let stranded = talk.stranded
            if !stranded.isEmpty { Stranded(talk: talk, items: stranded) }
        }
    }

    /// 有對話在等使用者或正在忙時，在分類上就看得到。
    private func busiest(_ category: Category) -> String? {
        let all = Set(category.conversations.map { talk.status($0.id) })
        return ["waiting", "busy"].first(where: all.contains)
    }
}

/// 不在任何對話裡的話。只能從分類走到對話，所以要列在這裡，不然看不到也取消不了。
private struct Stranded: View {
    let talk: Talk
    let items: [QueueItem]

    var body: some View {
        Divider()
        VStack(alignment: .leading, spacing: 1) {
            Text("還沒送到的話").font(.callout)
            Text("新對話還沒有開始，或對話封存、刪掉了。在 Claude 改過內容才送出的，這裡認不出來，按「不送了」就好。")
                .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        }
        Scrolling(limit: 150) {
            ForEach(items) { item in
                HStack(spacing: 10) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text(line(item.text)).lineLimit(1)
                        if !item.reason.isEmpty { Text(item.reason).font(.caption2).foregroundStyle(.orange).lineLimit(1) }
                    }
                    .help(item.reason.isEmpty ? item.text : "\(item.text)\n\n\(item.reason)")
                    Spacer(minLength: 4)
                    Button("複製") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(item.text, forType: .string)
                        talk.note = "已複製，貼到要說的對話裡。"
                    }
                    Button("不送了") { App.shared.send("cancel", ["id": item.id]) }
                }
                .font(.caption).buttonStyle(.link)
            }
        }
    }
}

/// 換行都變成空白，在清單裡只佔一行。
private func line(_ text: String) -> String { text.split(whereSeparator: \.isNewline).joined(separator: " ") }

// MARK: - 第二步：開新對話或既有的對話

private struct ConversationList: View {
    let talk: Talk
    let id: String

    var body: some View {
        let category = talk.category(id)
        VStack(alignment: .leading, spacing: 8) {
            Bar(title: category?.name ?? "分類", back: { talk.place = .categories })
            if let folder = category?.folder {
                Row(icon: "plus.bubble.fill", title: "開新對話") { talk.compose(.new(folder: folder), from: id) } trailing: { EmptyView() }
                Divider()
            }
            if let conversations = category?.conversations, !conversations.isEmpty {
                Scrolling {
                    ForEach(conversations) { conversation in
                        let status = talk.status(conversation.id)
                        Row(icon: conversation.starred ? "pin.fill" : "bubble.left", title: conversation.name,
                            detail: ["\(Show.ago(conversation.used / 1000))", StatusDot.look(status).1, waiting(conversation.id)].filter { !$0.isEmpty }.joined(separator: "　")) {
                            talk.compose(.existing(conversation.id), from: id)
                        } trailing: { StatusDot(status: status) }
                    }
                }
            } else {
                Text("這裡還沒有對話。").font(.callout).foregroundStyle(.secondary).padding(.horizontal, 8)
            }
        }
    }
}

/// 這個對話還有幾句在排隊，幾句要使用者決定。
@MainActor private func waiting(_ session: String) -> String {
    let items = App.shared.state.queue.filter { $0.session == session && $0.state != "delivered" }
    let unsure = items.filter { $0.state == "unsure" }.count
    let parts = [items.count > unsure ? "\(items.count - unsure) 句排隊中" : "", unsure > 0 ? "\(unsure) 句等你決定" : ""]
    return parts.filter { !$0.isEmpty }.joined(separator: "　")
}

/// 送出去的每一句到哪裡了。還沒送到的一定留著，連 App 重開都在。
private struct QueueList: View {
    let talk: Talk
    let session: String
    @State private var app = App.shared

    var body: some View {
        let items = app.state.queue.filter { $0.session == session }
        // 等使用者決定的一定要看得到
        let shown = items.enumerated().filter { $0.offset >= items.count - 6 || $0.element.state == "unsure" }.map { $0.element }
        if !items.isEmpty {
            VStack(alignment: .leading, spacing: 5) {
                ForEach(shown) { item in
                    HStack(spacing: 7) {
                        Image(systemName: icon(item)).foregroundStyle(color(item)).frame(width: 14)
                        // 要使用者決定再不再送的，看得到內容才能決定
                        if item.state == "unsure" { Text(item.text).lineLimit(6) } else { Text(short(item.text)).lineLimit(1) }
                        Spacer(minLength: 4)
                        Text(label(item)).foregroundStyle(color(item))
                        if item.state == "waiting" {
                            Button { app.send("cancel", ["id": item.id]) } label: { Image(systemName: "xmark").font(.caption2.bold()).contentShape(Rectangle()) }
                                .buttonStyle(.plain).foregroundStyle(.secondary).help("不送了").accessibilityLabel("不送了")
                        }
                    }
                    .font(.caption).help(item.text)
                    if item.state == "unsure" {
                        HStack(alignment: .firstTextBaseline, spacing: 10) {
                            Text(item.problem).foregroundStyle(.orange).fixedSize(horizontal: false, vertical: true)
                            Spacer(minLength: 4)
                            Button("再送一次") { app.send("again", ["id": item.id]) }
                            Button("不送了") { app.send("cancel", ["id": item.id]) }
                        }
                        .font(.caption).buttonStyle(.link)
                    }
                }
                if items.count > shown.count { Text("前面還有 \(items.count - shown.count) 句").font(.caption2).foregroundStyle(.secondary) }
                if let problem = items.first(where: { $0.state == "waiting" && !$0.problem.isEmpty })?.problem {
                    HStack(alignment: .firstTextBaseline) {
                        Text(problem).foregroundStyle(.orange).fixedSize(horizontal: false, vertical: true)
                        Button("再試一次") { app.send("retry", ["session": session]) }.buttonStyle(.link)
                    }
                    .font(.caption)
                    DownloadLink(reason: problem)
                }
                if items.contains(where: { $0.state == "waiting" && $0.problem.isEmpty }), let hint {
                    Text(hint).font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                }
            }
            .padding(9)
            .background(.primary.opacity(0.05), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        }
    }

    /// 對話沒接上時，怎麼讓它醒來。Claude 同時開著太多對話時，打開還不會醒，要在輸入框打字才會。
    private var hint: String? {
        switch talk.status(session) {
        case "asleep": "這個對話還沒醒，醒了就會自動送過去。沒有動靜時，在 Claude 打開它，在輸入框打一個字就會醒。"
        case "elsewhere": "這個對話在 Claude 裡開著，還沒接上。等一下還是沒接上的話，把 Claude 結束再重新打開一次。"
        case "gone": Talk.gone
        default: nil
        }
    }

    private func short(_ text: String) -> String {
        let text = line(text)
        return text.count > 10 ? text.prefix(10) + "……" : text
    }

    private func label(_ item: QueueItem) -> String {
        switch item.state {
        case "delivered": "已送達"
        case "sending": "正在送"
        case "unsure" where item.problem.isEmpty: "不確定有沒有送到"
        default: item.problem.isEmpty ? "排隊中" : "還沒送到"
        }
    }

    private func icon(_ item: QueueItem) -> String {
        switch item.state {
        case "delivered": "checkmark.circle.fill"
        case "sending": "paperplane.fill"
        case "unsure" where item.problem.isEmpty: "questionmark.circle.fill"
        default: item.problem.isEmpty ? "clock" : "exclamationmark.triangle.fill"
        }
    }

    private func color(_ item: QueueItem) -> Color {
        switch item.state {
        case "delivered": .green
        case "sending": .blue
        case "unsure": .orange
        default: item.problem.isEmpty ? .secondary : .orange
        }
    }
}

// MARK: - 第三步：說話

private struct Compose: View {
    @Bindable var talk: Talk
    let target: Talk.Target
    let category: String
    @FocusState private var typing: Bool

    private var title: String {
        switch target {
        case .new: "開新對話"
        case .existing(let id): talk.conversation(id)?.name ?? App.shared.state.sessions.first { $0.id == id }?.name ?? "對話"
        }
    }

    private var place: String {
        switch target {
        case .new(let folder): (folder as NSString).lastPathComponent
        case .existing(let id): [talk.conversation(id).map { ($0.folder as NSString).lastPathComponent } ?? "", StatusDot.look(talk.status(id)).1]
            .filter { !$0.isEmpty }.joined(separator: "　")
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            Bar(title: title, detail: place, back: { talk.place = .list(category) }) {
                if case .existing(let id) = target { WarningView(session: id) } else { WarningView(session: nil) }
            }
            HStack(alignment: .bottom, spacing: 8) {
                TextField("要跟 Claude 說什麼？", text: $talk.text, axis: .vertical)
                    .textFieldStyle(.plain)
                    .lineLimit(1...6)
                    .focused($typing)
                    .onSubmit { talk.send() }
                    .padding(.horizontal, 10).padding(.vertical, 7)
                    .background(.background.opacity(0.7), in: RoundedRectangle(cornerRadius: 11, style: .continuous))
                    .overlay(RoundedRectangle(cornerRadius: 11, style: .continuous).strokeBorder(.primary.opacity(0.14)))
                Button { talk.send() } label: { Image(systemName: "arrow.up.circle.fill").font(.system(size: 25)) }
                    .buttonStyle(.plain).foregroundStyle(.tint).help("送出").accessibilityLabel("送出")
                    .disabled(talk.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
            if case .existing(let id) = target {
                QueueList(talk: talk, session: id)
                Button("在 Claude 裡打開") { App.shared.send("reveal", ["session": id]) }.buttonStyle(.link).font(.caption)
            }
        }
        .onAppear { typing = true }
        .onChange(of: talk.focus) { typing = true }
    }
}

// MARK: - 還沒打開「跟人物對話」

private struct ConnectView: View {
    @State private var working = false

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            Bar(title: "跟 Claude 說話")
            Text("要先打開「跟人物對話」。它會在 Claude 的全域設定加上一個外掛和一個 hook，讓你在這裡說話、回答 Claude 的問題；隨時可以在控制台的「互動」關掉。")
                .font(.callout).fixedSize(horizontal: false, vertical: true)
            HStack {
                Spacer()
                Button("打開") {
                    working = true
                    Task {
                        await Service.shared.act("/api/feature", ["key": "avatar_chat", "on": true])
                        App.shared.send("browse")
                        working = false
                        if !Service.shared.toast.isEmpty { App.shared.stage?.note(Service.shared.toast) }
                    }
                }
                .buttonStyle(.borderedProminent).disabled(working)
            }
        }
    }
}
