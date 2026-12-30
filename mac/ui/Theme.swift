// 控制台的風格與共用元件。每一頁只用這裡的元件，換風格時整個控制台一起變。
//
// 配色與版面參考公開的樣板：柔光、深夜參考 Horizon UI（MIT），極簡參考 shadcn/ui（MIT）。
import AppKit
import SwiftUI

/// 使用者可以自己調的五個顏色，其他的都從這裡算出來。
struct Palette: Codable, Equatable {
    var main, second, background, card, text: UInt32

    @MainActor static let parts: [(name: String, use: String, path: WritableKeyPath<Palette, UInt32>)] = [
        ("主色", "按鈕、開關", \.main), ("副色", "漸層尾端", \.second), ("背景", "最底下", \.background), ("卡片", "卡片和側欄", \.card), ("文字", "字的顏色", \.text),
    ]

    /// 字疊在卡片上看不看得清楚。4.5 是一般內文的標準，大字和粗字 3 就夠。
    var readable: Bool { Tone.contrast(text, card) >= 4 && Tone.contrast(text, background) >= 4 }
}

/// 顏色的計算。
enum Tone {
    static func parts(_ value: UInt32) -> [Double] { [16, 8, 0].map { Double(value >> $0 & 255) / 255 } }

    static func color(_ value: UInt32) -> Color {
        let part = parts(value)
        return Color(red: part[0], green: part[1], blue: part[2])
    }

    static func value(_ color: Color) -> UInt32? {
        guard let color = NSColor(color).usingColorSpace(.sRGB) else { return nil }
        return [color.redComponent, color.greenComponent, color.blueComponent].reduce(0) { $0 << 8 | UInt32((min(max($1, 0), 1) * 255).rounded()) }
    }

    /// 從 a 往 b 靠近多少。
    static func mix(_ a: UInt32, _ b: UInt32, _ share: Double) -> UInt32 {
        zip(parts(a), parts(b)).reduce(0) { $0 << 8 | UInt32((($1.0 + ($1.1 - $1.0) * share) * 255).rounded()) }
    }

    static func light(_ value: UInt32) -> Double {
        let linear = parts(value).map { $0 <= 0.04045 ? $0 / 12.92 : pow(($0 + 0.055) / 1.055, 2.4) }
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
    }

    static func contrast(_ a: UInt32, _ b: UInt32) -> Double {
        let (high, low) = (max(light(a), light(b)), min(light(a), light(b)))
        return (high + 0.05) / (low + 0.05)
    }
}

struct Theme: Identifiable, Equatable {
    static let custom = "custom"

    let id, name: String
    let palette: Palette
    /// 圓角、陰影、框線和光暈是範本的特色，自己配色時沿用。
    let radius, shadowRadius: CGFloat
    let shadow, edge, glow: Double

    static let all: [Theme] = [
        Theme(id: "soft", name: "柔光", palette: Palette(main: 0x868CFF, second: 0x4318FF, background: 0xF1F4FE, card: 0xFFFFFF, text: 0x1B254B),
              radius: 20, shadowRadius: 18, shadow: 0.13, edge: 0, glow: 0),
        Theme(id: "night", name: "深夜", palette: Palette(main: 0x9F87FF, second: 0x5B34FF, background: 0x0B1437, card: 0x111C44, text: 0xFFFFFF),
              radius: 20, shadowRadius: 14, shadow: 0.25, edge: 0.05, glow: 0),
        Theme(id: "plain", name: "極簡", palette: Palette(main: 0x18181B, second: 0x18181B, background: 0xFFFFFF, card: 0xFFFFFF, text: 0x09090B),
              radius: 12, shadowRadius: 3, shadow: 0.05, edge: 0.11, glow: 0),
        Theme(id: "energy", name: "能量", palette: Palette(main: 0x5CE1FF, second: 0x1D7BF0, background: 0x060E1C, card: 0x0B1830, text: 0xE8F7FF),
              radius: 14, shadowRadius: 16, shadow: 0.2, edge: 0.22, glow: 0.55),
    ]

    func recolored(_ palette: Palette) -> Theme {
        Theme(id: Self.custom, name: "自訂", palette: palette, radius: radius, shadowRadius: shadowRadius, shadow: shadow, edge: edge, glow: glow)
    }

    // 以下都從五個顏色算出來
    var dark: Bool { Tone.light(palette.card) < 0.35 }
    var text: Color { Tone.color(palette.text) }
    var card: Color { Tone.color(palette.card) }
    var sidebar: Color { Tone.color(Tone.mix(palette.card, palette.text, edge > 0.1 && !dark ? 0.02 : 0)) }
    var background: [Color] { [Tone.color(palette.background), Tone.color(Tone.mix(palette.background, palette.main, 0.035))] }
    /// 次要的字：往卡片的顏色淡掉，再帶一點主色。
    var muted: Color { Tone.color(Tone.mix(Tone.mix(palette.text, palette.card, 0.42), palette.main, 0.10)) }
    var track: Color { Tone.color(Tone.mix(Tone.mix(palette.card, palette.text, 0.10), palette.main, 0.06)) }
    var border: Color { glow > 0 ? Tone.color(palette.main).opacity(edge) : Tone.color(palette.text).opacity(edge) }
    var accent: [Color] { [Tone.color(palette.main), Tone.color(palette.second)] }
    /// 疊在主色上面的字：主色夠深用白的，太亮就用深色的。
    var onAccent: Color {
        Tone.contrast(0xFFFFFF, Tone.mix(palette.main, palette.second, 0.6)) >= 3 ? .white : Tone.color(0x03101F)
    }
    var shadowColor: Color { dark ? .black.opacity(shadow) : Tone.color(Tone.mix(palette.text, palette.main, 0.4)).opacity(shadow) }
    var glowColor: Color { Tone.color(palette.main).opacity(glow) }
    var gradient: LinearGradient { LinearGradient(colors: accent, startPoint: .topLeading, endPoint: .bottomTrailing) }
}

@MainActor @Observable final class Look {
    static let shared = Look()

    private struct Saved: Codable {
        var chosen: String
        /// 自訂的配色，以及它是從哪個範本改來的。
        var base: String?
        var palette: Palette?
    }

    private(set) var theme: Theme
    /// 使用者自己配的；換回範本時還留著。
    private(set) var own: Theme?
    private var base: Theme

    /// 跟其他設定一起放在狀態資料夾，才能一起備份。
    private static let file = Setup.stateFolder.appending(path: "look.json")

    private init() {
        // 0.1.0 以前存在系統的偏好設定裡，第一次打開時搬過來
        let old = UserDefaults.standard.data(forKey: "look")
        let data = (try? Data(contentsOf: Self.file)) ?? old
        let saved = Self.read(data)
        (theme, own, base) = Self.themes(saved)
        self.saved = saved
        if data != nil, data == old { save() }
    }

    func reload() {
        saved = Self.read(try? Data(contentsOf: Self.file))
        (theme, own, base) = Self.themes(saved)
    }

    private static func read(_ data: Data?) -> Saved {
        data.flatMap { try? JSONDecoder().decode(Saved.self, from: $0) } ?? Saved(chosen: "")
    }

    private static func themes(_ saved: Saved) -> (theme: Theme, own: Theme?, base: Theme) {
        let template = { (id: String?) in Theme.all.first { $0.id == id } ?? Theme.all[0] }
        let own = saved.palette.map { template(saved.base).recolored($0) }
        return saved.chosen == Theme.custom ? (own ?? Theme.all[0], own, template(saved.base)) : (template(saved.chosen), own, template(saved.chosen))
    }

    private var saved: Saved

    func choose(_ new: Theme) {
        theme = new
        base = Theme.all.first { $0.id == (new.id == Theme.custom ? saved.base : new.id) } ?? Theme.all[0]
        saved.chosen = new.id
        save()
    }

    /// 改其中一個顏色：從目前看到的樣子改起，存成自訂。
    func change(_ part: WritableKeyPath<Palette, UInt32>, to color: Color) {
        guard let value = Tone.value(color), theme.palette[keyPath: part] != value else { return }
        var palette = theme.palette
        palette[keyPath: part] = value
        let new = base.recolored(palette)
        own = new
        theme = new
        saved = Saved(chosen: Theme.custom, base: base.id, palette: palette)
        save()
    }

    /// 自訂的配色回到原本範本的顏色。
    func reset() { choose(base) }

    private func save() {
        guard let data = try? JSONEncoder().encode(saved) else { return }
        try? FileManager.default.createDirectory(at: Setup.stateFolder, withIntermediateDirectories: true)
        try? data.write(to: Self.file, options: .atomic)
    }
}

extension View {
    /// 套用目前的風格。每個視窗、每張跳出來的面板最外層都要用一次。
    @MainActor func themed() -> some View { modifier(Themed()) }

    /// 輸入框的外觀。
    @MainActor func field() -> some View { modifier(Field()) }
}

private struct Themed: ViewModifier {
    @State private var look = Look.shared

    func body(content: Content) -> some View {
        let theme = look.theme
        content
            .foregroundStyle(theme.text, theme.muted)
            .tint(theme.accent.last)
            .labeledContentStyle(RowStyle())
            .toggleStyle(SwitchStyle())
            .disclosureGroupStyle(FoldStyle())
            .buttonStyle(Pill())
            .background(LinearGradient(colors: theme.background, startPoint: .top, endPoint: .bottom).ignoresSafeArea())
            .preferredColorScheme(theme.dark ? .dark : .light)
    }
}

private struct Field: ViewModifier {
    func body(content: Content) -> some View {
        let theme = Look.shared.theme
        content.textFieldStyle(.plain).padding(.horizontal, 11).padding(.vertical, 8)
            .background(theme.track.opacity(theme.dark ? 0.6 : 0.45), in: RoundedRectangle(cornerRadius: min(theme.radius, 12), style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: min(theme.radius, 12), style: .continuous).strokeBorder(theme.border))
    }
}

// MARK: - 版面

/// 一頁：標題固定在最上面，內容在標題下面自己捲動，不會蓋到標題。
struct Board<Actions: View, Content: View>: View {
    let title: String
    var subtitle = ""
    @ViewBuilder var actions: () -> Actions
    @ViewBuilder var content: () -> Content

    var body: some View {
        let theme = Look.shared.theme
        VStack(spacing: 0) {
            HStack(alignment: .center) {
                VStack(alignment: .leading, spacing: 3) {
                    Text(title).font(.system(size: 26, weight: .bold))
                    if !subtitle.isEmpty { Text(subtitle).font(.callout).foregroundStyle(theme.muted).lineLimit(1) }
                }
                Spacer()
                actions()
            }
            .padding(.horizontal, 26).padding(.top, 24).padding(.bottom, 14)
            Rectangle().fill(theme.dark ? .white.opacity(0.07) : .black.opacity(0.06)).frame(height: 1)
            ScrollView {
                VStack(alignment: .leading, spacing: 16, content: content).padding(26).frame(maxWidth: .infinity, alignment: .leading)
            }
            .scrollBounceBehavior(.basedOnSize)
        }
    }
}

extension Board where Actions == EmptyView {
    init(title: String, subtitle: String = "", @ViewBuilder content: @escaping () -> Content) {
        self.init(title: title, subtitle: subtitle, actions: { EmptyView() }, content: content)
    }
}

struct Card<Trailing: View, Content: View>: View {
    var title = ""
    var note = ""
    @ViewBuilder var trailing: () -> Trailing
    @ViewBuilder var content: () -> Content

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            if !title.isEmpty {
                HStack(alignment: .firstTextBaseline) {
                    VStack(alignment: .leading, spacing: 3) {
                        Text(title).font(.headline)
                        if !note.isEmpty { Text(note).font(.caption).foregroundStyle(Look.shared.theme.muted).fixedSize(horizontal: false, vertical: true) }
                    }
                    Spacer(minLength: 8)
                    trailing()
                }
            }
            content()
        }
        .padding(18)
        .frame(maxWidth: .infinity, alignment: .leading)
        .modifier(Surface())
    }
}

extension Card where Trailing == EmptyView {
    init(_ title: String = "", note: String = "", @ViewBuilder content: @escaping () -> Content) {
        self.init(title: title, note: note, trailing: { EmptyView() }, content: content)
    }
}

struct Surface: ViewModifier {
    func body(content: Content) -> some View {
        let theme = Look.shared.theme
        let shape = RoundedRectangle(cornerRadius: theme.radius, style: .continuous)
        content.background(theme.card, in: shape).overlay(shape.strokeBorder(theme.border)).shadow(color: theme.shadowColor, radius: theme.shadowRadius, y: 4)
    }
}

/// 上面一排的重點數字。
struct Tile: View {
    let icon, label, value: String
    var note = ""
    var alert = false

    var body: some View {
        HStack(spacing: 11) {
            IconBadge(icon: icon, on: true, alert: alert, size: 36)
            VStack(alignment: .leading, spacing: 2) {
                Text(label).font(.caption).foregroundStyle(Look.shared.theme.muted)
                Text(value).font(.system(size: 19, weight: .bold)).monospacedDigit().lineLimit(1).minimumScaleFactor(0.7)
                if !note.isEmpty { Text(note).font(.caption2).foregroundStyle(alert ? .orange : Look.shared.theme.muted).lineLimit(1) }
            }
            Spacer(minLength: 0)
        }
        .padding(13)
        .frame(maxHeight: .infinity)
        .modifier(Surface())
    }
}

struct IconBadge: View {
    let icon: String
    var on = true
    var alert = false
    var size: CGFloat = 40

    var body: some View {
        let theme = Look.shared.theme
        Image(systemName: icon).font(.system(size: size * 0.42, weight: .semibold))
            .foregroundStyle(alert ? AnyShapeStyle(.white) : on ? AnyShapeStyle(theme.onAccent) : AnyShapeStyle(theme.muted))
            .frame(width: size, height: size)
            .background(alert ? AnyShapeStyle(Color.orange.gradient) : on ? AnyShapeStyle(theme.gradient) : AnyShapeStyle(theme.track),
                        in: RoundedRectangle(cornerRadius: size * 0.32, style: .continuous))
            .shadow(color: on ? theme.glowColor : .clear, radius: 7)
    }
}

struct Tag: View {
    let text: String
    var color: Color?

    var body: some View {
        let shade = color ?? Look.shared.theme.accent[Look.shared.theme.dark ? 0 : 1]
        Text(text).font(.caption.weight(.medium)).foregroundStyle(shade).padding(.horizontal, 8).padding(.vertical, 3).background(shade.opacity(0.14), in: Capsule())
    }
}

/// 比例條。
struct Meter: View {
    let value: Double

    var body: some View {
        let theme = Look.shared.theme
        GeometryReader { area in
            ZStack(alignment: .leading) {
                Capsule().fill(theme.track)
                Capsule().fill(theme.gradient).frame(width: max(value > 0 ? 6 : 0, area.size.width * min(max(value, 0), 1)))
            }
        }
        .frame(height: 7)
        .accessibilityHidden(true)
    }
}

// MARK: - 元件的外觀

private struct RowStyle: LabeledContentStyle {
    func makeBody(configuration: Configuration) -> some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 2) { configuration.label }
            Spacer(minLength: 10)
            configuration.content
        }
    }
}

private struct SwitchStyle: ToggleStyle {
    func makeBody(configuration: Configuration) -> some View { Switch(configuration: configuration) }

    private struct Switch: View {
        let configuration: ToggleStyleConfiguration
        @Environment(\.isEnabled) private var enabled

        var body: some View {
            let theme = Look.shared.theme
            HStack(spacing: 12) {
                configuration.label
                Spacer(minLength: 10)
                Button { configuration.isOn.toggle() } label: {
                    Capsule().fill(configuration.isOn ? AnyShapeStyle(theme.gradient) : AnyShapeStyle(theme.track)).frame(width: 40, height: 23)
                        .overlay(alignment: configuration.isOn ? .trailing : .leading) { Circle().fill(.white).shadow(color: .black.opacity(0.2), radius: 1.5, y: 1).padding(2.5) }
                        .shadow(color: configuration.isOn ? theme.glowColor : .clear, radius: 6)
                        .contentShape(Capsule())
                }
                .buttonStyle(.plain)
            }
            .opacity(enabled ? 1 : 0.45)
            .animation(.snappy(duration: 0.18), value: configuration.isOn)
            .accessibilityRepresentation { Toggle(isOn: configuration.$isOn) { configuration.label }.toggleStyle(.switch) }
        }
    }
}

private struct FoldStyle: DisclosureGroupStyle {
    func makeBody(configuration: Configuration) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Button { withAnimation(.snappy(duration: 0.2)) { configuration.isExpanded.toggle() } } label: {
                HStack {
                    configuration.label
                    Spacer(minLength: 6)
                    Image(systemName: "chevron.right").font(.caption.bold()).foregroundStyle(Look.shared.theme.muted).rotationEffect(.degrees(configuration.isExpanded ? 90 : 0))
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            if configuration.isExpanded { configuration.content }
        }
    }
}

struct Pill: ButtonStyle {
    enum Kind { case quiet, main, danger }
    var kind = Kind.quiet
    /// 放在一行字旁邊的。
    var small = false

    func makeBody(configuration: Configuration) -> some View { Label(kind: kind, small: small, configuration: configuration) }

    private struct Label: View {
        let kind: Kind
        let small: Bool
        let configuration: ButtonStyleConfiguration
        @Environment(\.isEnabled) private var enabled
        @State private var hovering = false

        var body: some View {
            let theme = Look.shared.theme
            let danger = kind == .danger || configuration.role == .destructive
            configuration.label.font((small ? Font.caption : .callout).weight(.medium)).lineLimit(1)
                .foregroundStyle(kind == .main ? theme.onAccent : danger ? .red : theme.text)
                .padding(.horizontal, small ? 10 : 13).padding(.vertical, small ? 3 : 6.5)
                .background(kind == .main ? AnyShapeStyle(theme.gradient) : AnyShapeStyle(danger ? Color.red.opacity(0.12) : theme.track.opacity(theme.dark ? 0.9 : 0.75)), in: Capsule())
                .overlay(Capsule().fill(.white.opacity(hovering ? (theme.dark ? 0.08 : 0.25) : 0)).allowsHitTesting(false))
                .shadow(color: kind == .main ? theme.glowColor : .clear, radius: 7)
                .opacity(enabled ? (configuration.isPressed ? 0.7 : 1) : 0.4)
                .contentShape(Capsule())
                .onHover { hovering = $0 && enabled }
        }
    }
}

extension ButtonStyle where Self == Pill {
    static var main: Pill { Pill(kind: .main) }
}
