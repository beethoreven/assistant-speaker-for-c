// 控制台的「互動」頁。說話和哪些對話要念出來，有沒有人物都有用，所以放最上面；人物和聲音在下面。
import SwiftUI

struct InteractionPage: View {
    @State private var app = App.shared
    @State private var service = Service.shared
    @State private var modeling = Modeling.shared

    var body: some View {
        Board(title: "互動", subtitle: "說話、對話、人物與聲音") {
            if let state = service.state {
                Card("說話") {
                    ForEach(state.features.filter { $0.tab == "interaction" && $0.key != "avatar" }) { FeatureRow(feature: $0) }
                }
                SpokenSessions(speaking: state.speech.sessions ?? [])
                person
                VoiceCard(speech: state.speech)
            } else {
                ProgressView().frame(maxWidth: .infinity)
            }
        }
        .task { await modeling.refresh() }
    }

    private func flag(_ name: String, _ value: Bool) -> Binding<Bool> {
        Binding(get: { value }, set: { App.shared.send(name, ["on": $0]) })
    }

    private var person: some View {
        Card(title: "人物", note: "改名、刪除、個性和配的聲音都在「管理」裡。") {
            Button("做新的角色") { Dashboard.shared.page = .modeling }
        } content: {
            if let error = app.state.error { Label(error, systemImage: "exclamationmark.triangle.fill").foregroundStyle(.orange) }
            CharacterRows()
            Rectangle().fill(Look.shared.theme.track).frame(height: 1)
            Toggle("顯示人物", isOn: flag("visible", app.state.visible))
            Toggle("永遠在最上面", isOn: flag("on_top", app.state.on_top))
        }
    }
}

/// 只列開著的；關掉就從這裡消失，要加的從選單挑。
private struct SpokenSessions: View {
    let speaking: [String]
    @State private var app = App.shared

    private struct Item: Identifiable { let id, name, place: String }

    private var known: [Item] {
        let library = app.stage?.talk.library ?? []
        let connected = app.state.sessions.filter { session in !library.contains { $0.id == session.id } }.map { Item(id: $0.id, name: $0.name, place: $0.folder) }
        return connected + library.map { Item(id: $0.id, name: $0.name, place: $0.folder.isEmpty ? "未分類" : ($0.folder as NSString).lastPathComponent) }
    }

    var body: some View {
        let all = known
        let on = all.filter { speaking.contains($0.id) }
        let off = all.filter { !speaking.contains($0.id) }
        Card(title: "哪些對話要念出來", note: "只列開著的，關掉就會從這裡消失。在人物旁邊問的，回覆一定會說出來，不用另外打開；做到一半關掉的，那一次只有字幕。") {
            Menu("加一個對話") {
                ForEach(off.prefix(25)) { item in Button("\(item.name)　\(item.place)") { set(item.id, true) } }
            }
            .menuStyle(.borderlessButton).fixedSize().disabled(off.isEmpty)
        } content: {
            if on.isEmpty { Text("目前沒有。").foregroundStyle(Look.shared.theme.muted) }
            ForEach(on) { item in
                Toggle(isOn: Binding(get: { true }, set: { set(item.id, $0) })) {
                    HStack(spacing: 10) {
                        StatusDot(status: app.stage?.talk.status(item.id) ?? "asleep")
                        VStack(alignment: .leading, spacing: 1) {
                            Text(item.name).lineLimit(1)
                            Text(item.place).font(.caption).foregroundStyle(Look.shared.theme.muted)
                        }
                    }
                }
            }
        }
    }

    private func set(_ session: String, _ on: Bool) {
        Task { await Service.shared.act("/api/speak/session", ["session": session, "on": on]) }
    }
}

/// 角色清單，互動和建模兩頁共用。
struct CharacterRows: View {
    @State private var modeling = Modeling.shared
    @State private var app = App.shared
    @State private var editing: Persona?

    var body: some View {
        let characters = modeling.state?.characters ?? []
        Group {
            if characters.isEmpty { Text(modeling.state == nil ? "讀取中" : "還沒有角色。").foregroundStyle(Look.shared.theme.muted) }
            ForEach(characters) { character in
                HStack(spacing: 13) {
                    Portrait(path: character.portrait, size: 50)
                    VStack(alignment: .leading, spacing: 3) {
                        HStack(spacing: 8) {
                            Text(character.name).fontWeight(.semibold)
                            if app.state.avatar == character.id { Tag(text: "使用中") }
                        }
                        Text(voice(character.voice)).font(.caption).foregroundStyle(Look.shared.theme.muted)
                        if let tuning = modeling.tunings[character.id] { tuned(tuning) }
                    }
                    Spacer()
                    if app.state.avatar != character.id { Button("使用") { app.send("avatar", ["id": character.id]) } }
                    Button("管理…") { editing = character }
                }
            }
        }
        .sheet(item: $editing) { CharacterEditor(character: $0) }
    }

    /// 請 Claude 調個性，等的時候關掉面板的話，做到哪裡、結果是什麼寫在這裡，打開「管理」看過才不見。
    @ViewBuilder private func tuned(_ tuning: Modeling.Tuning) -> some View {
        if tuning.running {
            HStack(spacing: 6) { ProgressView().controlSize(.mini); Text("Claude 正在調整個性").font(.caption).foregroundStyle(Look.shared.theme.muted) }
        } else {
            Text(tuning.ok ? "Claude 調好個性了：\(tuning.note)" : "個性沒有調成：\(tuning.note)").font(.caption).foregroundStyle(tuning.ok ? Color.green : Color.orange)
        }
    }

    private func voice(_ id: String) -> String {
        guard !id.isEmpty else { return "還沒配聲音，用目前選的" }
        return "聲音：\(Service.shared.state?.speech.voices.first { $0.id == id }?.name ?? "已經不在選單上")"
    }
}

private struct VoiceCard: View {
    let speech: Speech
    @State private var managing = false
    @State private var service = Service.shared

    private var groups: [(String, [Voice])] {
        var order: [String] = []
        for voice in speech.voices where !order.contains(voice.group) { order.append(voice.group) }
        return order.map { group in (group, speech.voices.filter { $0.group == group }) }
    }

    var body: some View {
        Card(title: "聲音", note: "選單上有 \(speech.voices.count) 個聲音") {
            if speech.can_manage == true { Button("管理聲音…") { managing = true }.sheet(isPresented: $managing) { VoiceManager() } }
        } content: {
            LabeledContent("目前的聲音") {
                Picker("聲音", selection: Binding(get: { speech.voice }, set: { id in
                    Task { await service.act("/api/speak/voice", ["voice": id], done: "聲音已換成\(speech.voices.first { $0.id == id }?.name ?? "")") }
                })) {
                    ForEach(groups, id: \.0) { group, voices in
                        Section(group) { ForEach(voices) { Text("\($0.name)（\($0.note)）").tag($0.id) } }
                    }
                }
                .labelsHidden().fixedSize()
                Button("試聽") {
                    Task {
                        do { try await service.preview(speech.voice); service.say("開始試聽") } catch { service.say(error.localizedDescription) }
                    }
                }
                .buttonStyle(.main)
                if speech.speaking { Button("停止") { Task { await service.act("/api/speak/stop", [:], done: "已停止朗讀") } } }
            }
            if !service.voiceFailure.isEmpty {
                HStack {
                    Label(service.voiceFailure, systemImage: "exclamationmark.triangle.fill").foregroundStyle(.orange).font(.callout)
                    Spacer()
                    Button("知道了") { service.dismissVoiceFailure() }
                }
            }
            if let saved = speech.sample {
                VStack(alignment: .leading, spacing: 6) {
                    HStack {
                        Text("試聽時念的內容")
                        Spacer()
                        if !(service.sample ?? saved).isEmpty { Button("用預設範例") { service.sample = "" }.buttonStyle(.link).font(.caption) }
                    }
                    // 只要動過就以正在打的為準，畫面更新不會蓋掉
                    TextField("留空就念預設範例；按「試聽」後會記住", text: Binding(get: { service.sample ?? saved }, set: { service.sample = $0 }), axis: .vertical).lineLimit(2...8).field()
                }
            }
            let rate = Int(speech.rate.replacingOccurrences(of: "%", with: "").replacingOccurrences(of: "+", with: "")) ?? 0
            LabeledContent("語速") {
                Text(speech.rate).monospacedDigit()
                Stepper("語速", value: Binding(get: { rate }, set: { value in
                    Task { await service.act("/api/speak/rate", ["rate": "\(value >= 0 ? "+" : "")\(value)%"]) }
                }), in: -50...100, step: 10).labelsHidden()
            }
            LabeledContent("句子間停頓") {
                Text("\(speech.pause) 毫秒").monospacedDigit()
                Stepper("句子間停頓", value: Binding(get: { speech.pause }, set: { value in
                    Task { await service.act("/api/speak/pause", ["pause": String(value)]) }
                }), in: 0...2000, step: 50).labelsHidden()
            }
            if !speech.problem.isEmpty { Label(speech.problem, systemImage: "exclamationmark.triangle.fill").foregroundStyle(.orange).font(.callout) }
            if !speech.text.isEmpty {
                DisclosureGroup(speech.speaking ? "正在念（\(speech.heard)）" : "上一次念的內容，\(Show.ago(speech.time))") {
                    Text(speech.text).font(.callout).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
                }
            }
        }
    }
}
