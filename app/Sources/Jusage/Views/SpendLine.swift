import SwiftUI

struct SpendLineModel: Equatable {
    let text: String
    let hover: String
    let stale: Bool

    static let apiRate = "API-rate equivalent: what these tokens would cost at Anthropic's API prices. Not your bill."

    static func make(today: Feed.Spend, week: Feed.Spend, asOf: Date, staleAfter: TimeInterval,
                     settings: AppSettings, time: DisplayTime) -> SpendLineModel? {
        let todayParts = [
            settings.isItemShown(.tokensToday) ? "\(Fmt.tokens(today.tokens ?? 0)) tokens" : nil,
            settings.isItemShown(.costToday) ? "\(Fmt.usd(today.usd ?? 0)) API-rate" : nil,
        ].compactMap { $0 }
        let parts = [
            todayParts.isEmpty ? nil : "Today \(todayParts.joined(separator: " · "))",
            settings.isItemShown(.costWeek) ? "7d \(Fmt.usd(week.usd ?? 0))" : nil,
        ].compactMap { $0 }
        guard !parts.isEmpty else { return nil }
        let text = parts.joined(separator: "   ")
        var hover = [apiRate]
        let unpriced = (today.unpriced ?? 0)
        if unpriced > 0 { hover.append("\(unpriced) calls on unpriced models, not in $") }
        let fresh = freshness(readAt: asOf, error: nil, resetsAt: nil, now: time.now, staleAfter: staleAfter)
        if let why = time.staleHover(fresh, readAt: asOf) { hover.append(why) }
        return SpendLineModel(text: text, hover: hover.joined(separator: "\n"), stale: fresh.isStale)
    }
}

struct SpendLine: View {
    let model: SpendLineModel
    let palette: Palette

    var body: some View {
        Text(model.text).font(Layout.small.monospacedDigit())
            .foregroundColor(model.stale ? palette.grey : palette.muted)
            .lineLimit(1).minimumScaleFactor(0.8)
            .help(model.hover)
    }
}
