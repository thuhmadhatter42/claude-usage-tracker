import SwiftUI

/// S19: one meter line (R-71..R-75). The model holds every number and sentence; the view only draws it.
enum FillTone: Equatable {
    case state(PaceState)
    /// Stale, reset passed, or no pace colour from the engine (RULINGS 3, 9): fills grey, shadow hidden.
    case grey
}

struct MeterRowModel: Equatable, Identifiable {
    let id: String
    /// The meter's name in Anthropic's words, only when Labels is on (R-72).
    let label: String?
    /// Fractions of the bar, 0...1.
    let used: Double
    /// The dark fill to the forecast landing; nil = not drawn.
    let shadow: Double?
    /// The white line at time gone; nil once the reset has passed (R-42).
    let line: Double?
    let tone: FillTone
    let pctText: String
    let countdown: String
    /// "Runs out Sat 09:06", amber, own meters only (R-73).
    let runsOut: String?
    let agent: String?
    let agentGrey: Bool
    let hover: String
    let voiceOver: String
    /// A red % glows (house kit glow, R-160).
    let glows: Bool

    /// Session first, then Weekly, then the per-model weeklies in the feed's order (R-71).
    static func ordered(_ meters: [Feed.Meter]) -> [Feed.Meter] {
        func rank(_ m: Feed.Meter) -> Int { m.id == "session" ? 0 : m.id == "weekly" ? 1 : 2 }
        return meters.enumerated().sorted { (rank($0.element), $0.offset) < (rank($1.element), $1.offset) }.map(\.element)
    }

    static func sourceName(_ source: String) -> String {
        switch source {
        case "service": return "Anthropic"
        case "statusline": return "Claude Code"
        case "last_good": return "the last good reading"
        default: return source
        }
    }

    static func make(meter m: Feed.Meter, account a: Feed.Account, feed: Feed, settings: AppSettings,
                     time: DisplayTime, own: Bool) -> MeterRowModel {
        let fresh = feed.freshness(of: m, in: a, now: time.now)
        let resetPassed = (m.resetsAt.map { $0 <= time.now } ?? false) || m.pace.resetDue
        let tone: FillTone = (fresh.isStale ? nil : m.pace.state).map { .state($0) } ?? .grey
        let coloured = tone != .grey

        let used = min(max(m.pct / 100, 0), 1)
        var shadow: Double? = nil
        if coloured, m.pace.forecast, let landing = m.pace.landing, landing > m.pct { shadow = min(landing, 100) / 100 }
        let line: Double? = resetPassed ? nil : min(max(m.pace.e, 0), 1)

        var runsOut: String? = nil
        if own, coloured, settings.warnRunsOut, let r = m.pace.runsOut, m.resetsAt.map({ r < $0 }) ?? true { runsOut = "Runs out \(time.clock(r))" }

        let shown = own && !resetPassed && settings.isSectionShown(.agents)
            ? feed.agentLines(account: a, meter: m).compactMap { l in
                Fmt.agentShare(points: l.points, label: l.label).map { (line: l, text: $0) } }
            : []
        let agentOld = shown.filter { time.age(of: $0.line.asOf) >= feed.rules.staleAfterS }

        let pct = TitleModel.pctText(m.pct)
        var hover = ["\(m.name) \u{00B7} \(pct) used"]
        if coloured, !resetPassed, let r = m.pace.runsOut, m.resetsAt.map({ r < $0 }) ?? false, let resetsAt = m.resetsAt {
            hover.append("Runs out \(time.clock(r)), \(Fmt.countdown(resetsAt.timeIntervalSince(r))) before reset")
        }
        if resetPassed {
            hover.append("Reset passed; resetting\u{2026}")
        } else if let at = m.resetsAt {
            hover.append("Resets \(time.clock(at))")
        }
        hover += shown.map(\.text)
        hover += agentOld.map { "\($0.line.label) read \(Fmt.age(time.age(of: $0.line.asOf)))" }
        if fresh.isStale { hover.append("Last read \(Fmt.age(time.age(of: m.readAt)))") }

        let stateWord: String
        switch tone {
        case .state(let s): stateWord = s.rawValue
        case .grey: stateWord = "grey, not current"
        }
        let resetWord = resetPassed ? ", reset due" : (m.resetsAt.map { ", resets \(time.clock($0))" } ?? "")
        let agentWords = shown.map { s in
            s.line.points >= 1 ? ", about \(TitleModel.whole(s.line.points)) percent from \(s.line.label)"
                : ", less than 1 percent from \(s.line.label)"
        }.joined()
        let voiceOver = "\(m.name), \(TitleModel.whole(m.pct)) percent used, \(stateWord)\(resetWord)\(agentWords)."

        return MeterRowModel(id: m.id, label: settings.labels ? m.name : nil, used: used, shadow: shadow, line: line,
                             tone: tone, pctText: pct, countdown: Fmt.resetText(meter: m, now: time.now),
                             runsOut: runsOut, agent: shown.isEmpty ? nil : shown.map(\.text).joined(separator: " \u{00B7} "),
                             agentGrey: fresh.isStale || !agentOld.isEmpty, hover: hover.joined(separator: "\n"),
                             voiceOver: voiceOver, glows: tone == .state(.red))
    }
}

struct MeterRow: View {
    let model: MeterRowModel
    let palette: Palette
    @EnvironmentObject private var services: PanelServices

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 8) {
                if let label = model.label {
                    Text(label).font(Layout.small).foregroundColor(palette.muted)
                        .lineLimit(1).truncationMode(.tail)
                        .frame(width: Layout.labelColumn, alignment: .leading)
                }
                PaceBar(model: model, palette: palette)
                services.glow(AnyView(
                    Text(model.pctText).font(Layout.pct).foregroundColor(palette.fill(model.tone))
                ), model.glows)
                .frame(width: Layout.pctColumn, alignment: .trailing)
                Text(model.countdown).font(Layout.small.monospacedDigit()).foregroundColor(palette.muted)
                    .lineLimit(1).minimumScaleFactor(0.7)
                    .frame(width: Layout.countdownColumn, alignment: .trailing)
            }
            if model.runsOut != nil || model.agent != nil {
                HStack(spacing: 0) {
                    if let runsOut = model.runsOut {
                        Text(runsOut).foregroundColor(palette.state(.amber))
                    }
                    if model.runsOut != nil, model.agent != nil {
                        Text(" \u{00B7} ").foregroundColor(palette.muted)
                    }
                    if let agent = model.agent {
                        Text(agent).foregroundColor(model.agentGrey ? palette.grey : palette.muted)
                    }
                }
                .font(Layout.small)
            }
        }
        .contentShape(Rectangle())
        .help(model.hover)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(model.voiceOver)
    }
}
