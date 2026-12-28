import SwiftUI

struct ShareLineModel: Equatable {
    let text: String
    let hover: String
    let stale: Bool
}

struct AccountBlockModel: Identifiable, Equatable {
    let id: String
    let name: String?
    let resetText: String?
    let flagWords: [String]
    let headerHover: String
    let missingLines: [String]
    let meters: [MeterRowModel]
    let share: ShareLineModel?

    var hasHeader: Bool { name != nil || resetText != nil || !flagWords.isEmpty }
    var isEmpty: Bool { !hasHeader && missingLines.isEmpty && meters.isEmpty && share == nil }

    static let flagText: [String: (word: String, hover: String)] = [
        "using_credits": ("credits", "Using credits"),
        "reset_available": ("reset ready", "Limit reset available"),
    ]

    static func localPart(_ email: String) -> String {
        email.split(separator: "@", maxSplits: 1).first.map(String.init) ?? email
    }

    static func make(account a: Feed.Account, feed: Feed, settings: AppSettings, time: DisplayTime, own: Bool) -> AccountBlockModel {
        let flags = a.flags.compactMap { flagText[$0] }
        var hover = [a.identity] + flags.map(\.hover)
        if let w = a.warning { hover.append(w) }

        var seen = Set<String>()
        let missing = a.missingPeople.filter { seen.insert($0).inserted }.map { "\($0): not reported yet (update jusage)" }
            + (a.silentPeople ?? []).map { "\($0.user): no report since \(Fmt.monthDay($0.since))" }

        return AccountBlockModel(
            id: a.key,
            name: settings.isItemShown(.accountName) ? a.label : nil,
            resetText: settings.isItemShown(.accountReset) ? "Resets \(a.weeklyReset.map(time.clock) ?? "—")" : nil,
            flagWords: settings.isItemShown(.accountNotices) ? flags.map(\.word) : [],
            headerHover: hover.joined(separator: "\n"),
            missingLines: settings.isItemShown(.notReporting) ? missing : [],
            meters: MeterRowModel.ordered(a.meters).filter { settings.isMeterShown($0.id) }.map {
                MeterRowModel.make(meter: $0, account: a, feed: feed, settings: settings, time: time, own: own)
            }.filter { !$0.isEmpty },
            share: settings.isItemShown(.sessionShare)
                ? a.sessionShare.map { share($0, staleAfter: feed.rules.staleAfterS, time: time) } : nil)
    }

    static func share(_ s: Feed.SessionShare, staleAfter: TimeInterval, time: DisplayTime) -> ShareLineModel {
        func pct(_ v: Double?) -> String { v.map { "\(Int($0.rounded()))%" } ?? "—" }
        let now = s.current.map { "\(pct($0)) of the week" } ?? "—"
        let text = "This session: \(now) · last: \(pct(s.last))"
        var hover = ["Median of the last 7 sessions: \(pct(s.median7))"]
        hover += s.list.map { "\(time.clock($0.start))  \(pct($0.pct))" }
        let fresh = freshness(readAt: s.asOf, error: nil, resetsAt: nil, now: time.now, staleAfter: staleAfter)
        if let why = time.staleHover(fresh, readAt: s.asOf) { hover.append(why) }
        return ShareLineModel(text: text, hover: hover.joined(separator: "\n"), stale: fresh.isStale)
    }
}

struct AccountBlock: View {
    let model: AccountBlockModel
    let palette: Palette

    var body: some View {
        VStack(alignment: .leading, spacing: Layout.lineGap) {
            if model.hasHeader {
                HStack(spacing: 6) {
                    if let name = model.name {
                        Text(name).font(Layout.body.weight(.semibold)).foregroundColor(palette.ink)
                            .lineLimit(1).truncationMode(.middle)
                            .help(model.headerHover)
                    }
                    Spacer(minLength: 6)
                    ForEach(model.flagWords, id: \.self) { w in
                        Text(w).font(Layout.small).foregroundColor(palette.state(.amber)).help(model.headerHover)
                    }
                    if let resetText = model.resetText {
                        Text(resetText).font(Layout.small.monospacedDigit()).foregroundColor(palette.muted)
                            .lineLimit(1).fixedSize()
                    }
                }
            }
            ForEach(model.meters) { MeterRow(model: $0, palette: palette) }
            ForEach(model.missingLines, id: \.self) { line in
                Text(line).font(Layout.small).foregroundColor(palette.muted)
            }
            if let share = model.share {
                Text(share.text).font(Layout.small).foregroundColor(share.stale ? palette.grey : palette.muted)
                    .help(share.hover)
            }
        }
    }
}
