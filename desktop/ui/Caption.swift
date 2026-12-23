// 人物下面的跑馬燈字幕：說到哪裡，字就捲到哪裡。
//
// 捲動交給系統的動畫引擎，一段話只設定一次，不會每一格都重畫。
import AppKit

@MainActor final class CaptionPanel {
    private static let widest: CGFloat = 380
    private static let height: CGFloat = 34
    private static let margin: CGFloat = 16
    private static let font = NSFont.systemFont(ofSize: 15, weight: .semibold)
    /// 沒有聲音時的閱讀速度（每秒幾個字）。
    private static let reading = 6.5

    private let panel: NSPanel
    private let text = CATextLayer()
    private let window = CALayer()
    private let edges = CAGradientLayer()
    private var width = widest
    /// 正在顯示的這段：寬度改變時要從同一個地方接著捲。
    private var current: (words: String, seconds: Double, since: CFTimeInterval)?
    private var hiding: DispatchWorkItem?
    private var reading: Task<Void, Never>?

    init() {
        panel = NSPanel(contentRect: NSRect(x: 0, y: 0, width: Self.widest, height: Self.height), styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: true)
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.ignoresMouseEvents = true
        panel.alphaValue = 0

        let view = NSView(frame: NSRect(x: 0, y: 0, width: Self.widest, height: Self.height))
        view.wantsLayer = true
        guard let layer = view.layer else { return }
        layer.backgroundColor = NSColor.black.withAlphaComponent(0.68).cgColor
        layer.cornerRadius = Self.height / 2
        layer.cornerCurve = .continuous
        layer.masksToBounds = true
        window.masksToBounds = true
        edges.startPoint = CGPoint(x: 0, y: 0.5) // 兩端淡出，字像是從邊緣滑進來
        edges.endPoint = CGPoint(x: 1, y: 0.5)
        edges.colors = [0, 1, 1, 0].map { NSColor.black.withAlphaComponent($0).cgColor }
        edges.locations = [0, 0.04, 0.96, 1]
        window.mask = edges
        text.anchorPoint = .zero
        text.contentsScale = 2
        text.actions = ["contents": NSNull(), "position": NSNull(), "bounds": NSNull()]
        window.addSublayer(text)
        layer.addSublayer(window)
        panel.contentView = view
        fit(Self.widest)
    }

    private func fit(_ width: CGFloat) {
        self.width = width
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        window.frame = CGRect(x: Self.margin, y: 0, width: width - Self.margin * 2, height: Self.height)
        edges.frame = window.bounds
        CATransaction.commit()
    }

    func attach(to window: NSWindow, visible: Bool) {
        panel.level = window.level
        panel.collectionBehavior = window.collectionBehavior
        if visible, panel.parent == nil {
            window.addChildWindow(panel, ordered: .above)
        } else if !visible, panel.parent != nil {
            window.removeChildWindow(panel)
            panel.orderOut(nil)
        }
    }

    /// 永遠對準人物的正中間；靠近螢幕邊緣時縮短，不往旁邊移。
    func place(under person: NSRect, in screen: NSRect) {
        let room = 2 * min(person.midX - screen.minX, screen.maxX - person.midX) - 12
        let wanted = min(max(room, person.width), Self.widest).rounded(.down)
        let below = person.minY - Self.height - 2
        let y = below < screen.minY + 2 ? max(person.minY, screen.minY) + 4 : below
        let frame = NSRect(x: person.midX - wanted / 2, y: y.rounded(), width: wanted, height: Self.height)
        guard panel.frame != frame else { return }
        panel.setFrame(frame, display: false)
        if wanted != width {
            fit(wanted)
            if let current { show(current.words, seconds: current.seconds, since: current.since) }
        }
    }

    /// 跟著聲音走：`seconds` 是這段聲音的長度。
    func say(_ words: String, seconds: Double) {
        reading?.cancel()
        show(words, seconds: seconds)
    }

    /// 沒有聲音時，照閱讀速度一句一句顯示。
    func read(_ words: String) {
        reading?.cancel()
        let sentences = Self.sentences(words)
        reading = Task { [weak self] in
            for sentence in sentences {
                let seconds = max(1.6, Double(sentence.count) / Self.reading)
                self?.show(sentence, seconds: seconds)
                try? await Task.sleep(for: .seconds(seconds + 0.5))
                if Task.isCancelled { return }
            }
            self?.quiet()
        }
    }

    func quiet() {
        reading?.cancel()
        hiding?.cancel()
        let work = DispatchWorkItem { [weak self] in
            self?.current = nil
            self?.fade(to: 0)
        }
        hiding = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.2, execute: work)
    }

    private func show(_ words: String, seconds: Double, since: CFTimeInterval = CACurrentMediaTime()) {
        let line = words.split(whereSeparator: \.isNewline).joined(separator: "　").trimmingCharacters(in: .whitespaces)
        guard !line.isEmpty else { return }
        hiding?.cancel()
        current = (words, seconds, since)
        let styled = NSAttributedString(string: line, attributes: [.font: Self.font, .foregroundColor: NSColor.white])
        let room = width - Self.margin * 2
        let measured = CTLineCreateWithAttributedString(styled)
        let length = ceil(CTLineGetTypographicBounds(measured, nil, nil, nil)) + 2
        let height = ceil(Self.font.ascender - Self.font.descender + Self.font.leading)
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        text.removeAnimation(forKey: "scroll")
        text.string = styled
        text.bounds = CGRect(x: 0, y: 0, width: length, height: height)
        let y = ((Self.height - height) / 2).rounded()
        let start = length <= room ? ((room - length) / 2).rounded() : 8
        text.position = CGPoint(x: start, y: y)
        if length > room {
            let scroll = Self.scroll(line, measured, room: room, width: length, start: start)
            text.position = CGPoint(x: scroll.last ?? start, y: y)
            let animation = CAKeyframeAnimation(keyPath: "position.x")
            animation.values = scroll
            animation.keyTimes = Self.times(line)
            animation.duration = seconds
            animation.beginTime = text.convertTime(since, from: nil)
            animation.calculationMode = .linear
            text.add(animation, forKey: "scroll")
        }
        CATransaction.commit()
        fade(to: 1)
    }

    private func fade(to alpha: CGFloat) {
        guard panel.alphaValue != alpha else { return }
        NSAnimationContext.runAnimationGroup { context in
            context.duration = 0.2
            panel.animator().alphaValue = alpha
        }
    }

    // MARK: 說到第幾個字

    /// 每個字大約要念多久：一個中文字算 1，英文字母比較短，標點是停頓。
    private static func weight(_ character: Character) -> Double {
        if "。！？!?；;：:".contains(character) { return 1.6 }
        if "，、,".contains(character) { return 0.9 }
        if character.isWhitespace || character.isPunctuation { return 0.25 }
        guard let first = character.unicodeScalars.first else { return 0 }
        return first.isASCII ? (character.isNumber ? 0.8 : 0.36) : 1
    }

    private static func times(_ line: String) -> [NSNumber] {
        let weights = line.map(weight)
        let total = max(weights.reduce(0, +), 0.001)
        var sum = 0.0
        return [0] + weights.map { sum += $0; return NSNumber(value: min(sum / total, 1)) }
    }

    /// 每念完一個字時整行的位置：正在念的字維持在中間，頭尾靠邊。
    private static func scroll(_ line: String, _ measured: CTLine, room: CGFloat, width: CGFloat, start: CGFloat) -> [CGFloat] {
        var index = 0
        let offsets = line.map { character -> CGFloat in
            index += character.utf16.count
            return CTLineGetOffsetForStringIndex(measured, index, nil)
        }
        return [start] + offsets.map { min(start, max(room - width - 8, room / 2 - $0)) }
    }

    private static func sentences(_ words: String) -> [String] {
        var found: [String] = []
        var current = ""
        for character in words {
            current.append(character)
            if character.isNewline || "。！？!?".contains(character) || current.count >= 80 {
                found.append(current)
                current = ""
            }
        }
        found.append(current)
        return found.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
    }
}
