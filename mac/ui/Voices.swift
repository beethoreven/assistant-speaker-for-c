// 管理聲音：選單上留哪些聲音，由使用者自己加、自己刪。
import SwiftUI

private extension Voice {
    /// 還沒下載，不能試聽。
    var waits: Bool { !(download ?? "").isEmpty }
}

struct VoiceManager: View {
    @Environment(\.dismiss) private var dismiss
    @State private var service = Service.shared
    @State private var choices: VoiceChoices?
    @State private var problem = ""
    @State private var search = ""
    /// 正在處理的聲音：處理完之前不能再按一次。
    @State private var working: String?
    /// 加一就重新讀清單。
    @State private var round = 0
    /// 正在下載的聲音，沒有就是空的。
    @State private var fetching = ""

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text("管理聲音").font(.headline)
                Spacer()
                TextField("搜尋名字或特色", text: $search).field().frame(width: 220)
            }
            .padding(14)
            Divider()
            if let choices {
                List {
                    Section("選單上的聲音（\(choices.voices.count) 個）") {
                        ForEach(matching(choices.voices)) { voice in
                            row(voice) {
                                Button("刪除", role: .destructive) { change(voice, adding: false) }
                                    .disabled(working != nil || choices.voices.count == 1)
                                    .help(choices.voices.count == 1 ? "至少要留一個" : "從選單拿掉，之後可以再加回來")
                            }
                        }
                    }
                    Section("可以加的聲音（\(choices.offered.count) 個）") {
                        if choices.offered.isEmpty { Text("全部都在選單上了。").foregroundStyle(Look.shared.theme.muted) }
                        ForEach(matching(choices.offered)) { voice in
                            row(voice) {
                                if fetching == voice.name { ProgressView().controlSize(.small) }
                                Button(voice.waits ? "下載並加入" : "加入") { change(voice, adding: true) }.disabled(working != nil || (!fetching.isEmpty && voice.waits))
                            }
                        }
                    }
                }
                .listStyle(.inset).scrollContentBackground(.hidden)
            } else if problem.isEmpty {
                ProgressView("正在問微軟有哪些聲音…").frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ContentUnavailableView("讀不到聲音清單", systemImage: "exclamationmark.triangle", description: Text(problem))
            }
            Divider()
            HStack(alignment: .firstTextBaseline) {
                Text(message).font(.callout).foregroundStyle(Look.shared.theme.muted).fixedSize(horizontal: false, vertical: true)
                Spacer()
                Button("完成") { dismiss() }.buttonStyle(.main).keyboardShortcut(.defaultAction)
            }
            .padding(14)
        }
        .frame(width: 600, height: 560)
        .themed()
        .task(id: round) { await load() }
    }

    private func load() async {
        var missed = 0
        repeat { // 下載中才一直看，下載完就停
            do {
                show(try await service.get("/api/voices", VoiceChoices.self))
                missed = 0
            } catch is CancellationError {
                return
            } catch {
                if fetching.isEmpty { problem = error.localizedDescription } else { missed += 1 }
                if missed == 5 { // 偶爾一次沒讀到，下載還在做。一直讀不到才停
                    problem = "看不到「\(fetching)」下載到哪裡了，過一會兒再打開這個視窗看看。（\(error.localizedDescription)）"
                    fetching = ""
                }
            }
            if fetching.isEmpty { break }
            try? await Task.sleep(for: .seconds(2))
        } while !Task.isCancelled
        await service.refresh()
    }

    private func show(_ now: VoiceChoices) {
        let was = fetching
        choices = now
        fetching = now.job?.running == true ? now.job?.name ?? "" : ""
        if let failed = now.job?.error, !failed.isEmpty {
            problem = failed
        } else if !was.isEmpty, fetching.isEmpty, !now.voices.contains(where: { $0.name == was }) {
            problem = "「\(was)」下載中斷了，請再按一次。" // 背景服務重新啟動過
        }
    }

    /// 先講剛才做的事有沒有成功，再來是試聽失敗的原因，最後才是清單本身的說明。
    private var message: String {
        if !fetching.isEmpty { return "正在下載「\(fetching)」，完成後會自動出現在選單上，可以先關掉這個視窗。" }
        if choices != nil, !problem.isEmpty { return problem }
        if let failed = service.state?.speech.problem, !failed.isEmpty { return failed }
        return choices?.note ?? ""
    }

    private func matching(_ voices: [Voice]) -> [Voice] {
        search.isEmpty ? voices : voices.filter { "\($0.name) \($0.note) \($0.group)".localizedCaseInsensitiveContains(search) }
    }

    private func row(_ voice: Voice, @ViewBuilder action: () -> some View) -> some View {
        HStack {
            VStack(alignment: .leading, spacing: 1) {
                HStack(spacing: 6) {
                    Text(voice.name)
                    if voice.id == service.state?.speech.voice {
                        Tag(text: "使用中")
                    }
                }
                Text([voice.note, voice.group, voice.waits ? "要先下載\(voice.download ?? "")" : ""].filter { !$0.isEmpty }.joined(separator: "　")).font(.caption).foregroundStyle(Look.shared.theme.muted)
            }
            Spacer()
            Button("試聽") { preview(voice) }.disabled(voice.waits).help(voice.waits ? "下載之後才能試聽" : "")
            action()
        }
        .padding(.vertical, 2)
    }

    private func preview(_ voice: Voice) {
        problem = ""
        Task {
            do { try await service.preview(voice.id) } catch { problem = error.localizedDescription }
        }
    }

    private func change(_ voice: Voice, adding: Bool) {
        problem = ""
        working = voice.id
        Task {
            do {
                struct Answer: Decodable { let installing: Bool? }
                let data = try await service.post(adding ? "/api/speak/voice/add" : "/api/speak/voice/remove", ["voice": voice.id])
                if (try? JSONDecoder().decode(Answer.self, from: data))?.installing == true { // 在背景下載，還沒真的加進去
                    fetching = voice.name
                    working = nil
                    round += 1
                    return
                }
                // 直接在畫面上移過去：重新問一次微軟要等好幾秒
                choices?.voices.removeAll { $0.id == voice.id }
                choices?.offered.removeAll { $0.id == voice.id }
                if adding { choices?.voices.append(voice) } else { choices?.offered.insert(voice, at: 0) }
            } catch {
                problem = error.localizedDescription
            }
            await service.refresh()
            working = nil
        }
    }
}
