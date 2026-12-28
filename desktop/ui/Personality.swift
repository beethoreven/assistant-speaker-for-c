// 角色的個性與聲音。改了馬上存，桌面上的人物會跟著變。
import AppKit
import SwiftUI

struct CharacterEditor: View {
    @Environment(\.dismiss) private var dismiss
    @State var character: Persona
    @State private var app = App.shared
    @State private var service = Service.shared
    @State private var modeling = Modeling.shared
    @State private var note = ""
    @State private var removing = false
    /// 最後一次存檔，結果是有沒有存成。
    @State private var saving: Task<Bool, Never>?
    @State private var exported = ""
    /// 按了重做，畫面還沒更新。
    @State private var sending = false

    private var faces: [String] { app.state.avatars.first { $0.id == character.id }?.faces ?? [] }
    private var current: Bool { app.state.avatar == character.id }
    private var tuning: Modeling.Tuning? { modeling.tunings[character.id] }
    private var asking: Bool { tuning?.running == true }
    private var second: ModelingState.Second? { modeling.state?.characters.first { $0.id == character.id }?.second }
    /// 補第二張圖之後的重做：正在做，或停下來了。
    private var making: ModelingState.Project? { modeling.state?.projects.first { $0.id == character.id && $0.step != "done" } }

    private var finished: ModelingState.Finished? { modeling.state?.projects.first { $0.id == character.id }?.finished }

    var body: some View {
        VStack(spacing: 0) {
            ScrollView {
                VStack(spacing: 16) {
                    Card {
                        HStack(spacing: 14) {
                            Portrait(path: character.portrait, size: 64)
                            VStack(alignment: .leading, spacing: 5) {
                                Text("名字").font(.caption).foregroundStyle(Look.shared.theme.muted)
                                TextField("名字", text: $character.name).field()
                            }
                        }
                        if !current {
                            LabeledContent("換成這個角色，才看得到調整的效果") { Button("換成\(character.name)") { app.send("avatar", ["id": character.id]) }.buttonStyle(.main) }
                        }
                    }
                    Card("個性") {
                        TextField("用一句話描述，例如：很冷淡，從來不笑，但其實很關心人", text: $character.description, axis: .vertical).lineLimit(2...5).field()
                        HStack {
                            Button("請 Claude 照描述調整") { tune() }.disabled(asking || character.description.trimmingCharacters(in: .whitespaces).isEmpty)
                            if asking { ProgressView().controlSize(.small) }
                            Text(note.isEmpty ? tuning?.note ?? "" : note).font(.callout).foregroundStyle(Look.shared.theme.muted)
                        }
                        slider("笑的程度", "不會笑", "愛笑", $character.style.smile, 0...1)
                        slider("表情的幅度", "冷淡", "誇張", $character.style.energy, 0.3...1.5)
                        slider("眼睛", "慵懶", "有精神", $character.style.eyes, 0.5...1.2)
                        slider("嘴角", "往下", "往上", $character.style.mouth, -0.8...0.6)
                        if character.style != Persona.Style() { Button("恢復預設") { character.style = Persona.Style() } }
                    }
                    Card("表情", note: "按表情的名字，人物會做出它原本的樣子給你看。覺得不適合這個角色，右邊可以改成別的，隨時能改回原本的。") {
                        ForEach(faces, id: \.self) { face in
                            HStack {
                                Button { app.send("face", ["name": face]) } label: { Label(face, systemImage: "play.fill") }.disabled(!current)
                                Spacer()
                                if face != "平常" {
                                    Picker("\(face)改成", selection: Binding(get: { character.replace[face] ?? face }, set: { character.replace[face] = $0 == face ? nil : $0 })) {
                                        Text("做「\(face)」（原本的）").tag(face)
                                        Divider()
                                        ForEach(faces.filter { $0 != face }, id: \.self) { Text("改成「\($0)」").tag($0) }
                                    }
                                    .labelsHidden().fixedSize()
                                }
                            }
                        }
                    }
                    if let second {
                        Card("重做和補圖", note: "用原本切好的圖重做一次，大約兩分鐘，不用切圖額度。名字、個性和聲音都留著，沒做成功的話角色還是原本的樣子。") {
                            if let making, making.working {
                                HStack { ProgressView().controlSize(.small); Text(making.message) }
                            } else {
                                if let finished { FinishedNote(id: character.id, finished: finished) }
                                if let making {
                                    Label("沒有重做成功，角色還是原本的樣子。\(making.message)", systemImage: "exclamationmark.triangle.fill").foregroundStyle(.orange)
                                    if making.step == "failed" { Button("再試一次") { redo() }.disabled(sending) }
                                } else {
                                    LabeledContent("程式更新過，換成新的做法") { Button("重做一次") { redo() }.disabled(sending) }
                                }
                                Text("補一張閉著眼睛和嘴巴的圖，眨眼和閉嘴就會照那張。").font(.callout).foregroundStyle(Look.shared.theme.muted)
                                SecondPicture(id: character.id, second: second)
                            }
                        }
                    }
                    if let speech = service.state?.speech {
                        Card("聲音", note: "換成這個角色時，會自動換成這個聲音。") {
                            LabeledContent("配的聲音") {
                                Picker("聲音", selection: $character.voice) {
                                    if !speech.voices.contains(where: { $0.id == character.voice }) { Text("還沒配，用目前選的").tag(character.voice) }
                                    ForEach(speech.voices) { Text("\($0.name)（\($0.note)）").tag($0.id) }
                                }
                                .labelsHidden().fixedSize()
                                Button("試聽") { Task { do { try await service.preview(character.voice) } catch { note = error.localizedDescription } } }.disabled(character.voice.isEmpty)
                            }
                        }
                    }
                }
                .padding(20)
            }
            Divider()
            HStack {
                Button("刪除這個角色…", role: .destructive) { removing = true }
                Button("匯出模型…") { export() }.help("存成一個檔案，連同個性、表情和配的聲音。對方匯入就能用；參考圖、畫風和金鑰都不在裡面")
                Text(exported).font(.callout).foregroundStyle(Look.shared.theme.muted).lineLimit(1).truncationMode(.middle)
                Spacer()
                Button("完成") { dismiss() }.buttonStyle(.main).keyboardShortcut(.defaultAction)
            }
            .padding(14)
        }
        .frame(width: 600, height: 680)
        .themed()
        .onChange(of: character) { save() }
        .onChange(of: tuning?.answer, initial: true) { _, answer in // 等的時候關掉又打開，也拿得到
            guard let answer else { return }
            character.style = answer.style
            character.replace = answer.replace
        }
        .task { await modeling.watch() } // 從「互動」頁也打得開，那一頁不會一直更新，所以重做的進度要自己看
        .onAppear { modeling.open = character.id }
        .onDisappear {
            let id = character.id
            Task { await modeling.closed(id) }
        }
        .confirmationDialog("刪除「\(character.name)」？", isPresented: $removing) {
            Button("移到垃圾桶", role: .destructive) { remove() }
        } message: { Text("角色檔和調好的個性會移到垃圾桶，後悔了可以從垃圾桶放回去。") }
    }

    private func slider(_ name: String, _ low: String, _ high: String, _ value: Binding<Double>, _ range: ClosedRange<Double>) -> some View {
        LabeledContent(name) {
            Slider(value: value, in: range) { EmptyView() } minimumValueLabel: { Text(low).font(.caption).foregroundStyle(Look.shared.theme.muted) }
                maximumValueLabel: { Text(high).font(.caption).foregroundStyle(Look.shared.theme.muted) }.frame(width: 330)
        }
    }

    /// 拉桿會連續變動，停下來一下再存。
    private func save() {
        saving?.cancel()
        let now = character
        let task = Task<Bool, Never> {
            try? await Task.sleep(for: .milliseconds(300))
            guard !Task.isCancelled else { return true }
            do {
                try await service.post("/api/characters/save", ["id": now.id, "name": now.name, "description": now.description, "style": now.style.fields,
                                                                "replace": now.replace, "voice": now.voice])
                note = "" // 上一次沒存成的說明
                return true
            } catch is CancellationError {
                return true // 存到一半又改了，後面那一次會存
            } catch {
                note = error.localizedDescription
                return false
            }
        }
        saving = task
        modeling.saving = task
    }

    private func redo() {
        sending = true
        Task {
            await modeling.act("/api/modeling/retry", ["id": character.id])
            sending = false
        }
    }

    /// 剛改的可能還沒存，存完再匯出，對方拿到的才是現在看到的樣子。
    private func export() {
        exported = ""
        guard let place = modeling.place(for: character) else { return }
        Task {
            var saved = await saving?.value ?? true
            if !saved { // 上次沒存成就再試一次
                save()
                saved = await saving?.value ?? true
            }
            if saved { exported = await modeling.export(character, to: place) } else { exported = "剛改的沒存成，先不匯出" }
        }
    }

    private func tune() {
        note = ""
        Task { await modeling.tune(character.id, character.description, faces) }
    }

    private func remove() {
        saving?.cancel()
        let base = ProcessInfo.processInfo.environment["XDG_STATE_HOME"].flatMap { $0.isEmpty ? nil : $0 } ?? NSHomeDirectory() + "/.local/state"
        do {
            try FileManager.default.trashItem(at: URL(fileURLWithPath: base).appendingPathComponent("assistant-speaker-for-c/avatars/\(character.id)"), resultingItemURL: nil)
            app.send("reload")
            dismiss()
        } catch { note = "刪不掉：\(error.localizedDescription)" }
    }
}
