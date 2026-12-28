import Foundation

enum PanelItem: String, CaseIterable {
    case updatedTime, refreshButton, dashboardButton, menuButton, warnings
    case accountName, accountNotices, accountReset, notReporting, sessionShare
    case bar, forecast, paceLine, percent, countdown
    case tokensToday, costToday, costWeek
    case personTotal, personSpend, personAccounts, personLastReport
    case split
    case monthTab, monthTotals, monthTypes, monthModels, monthProjects
}

struct PanelSwitch: Identifiable {
    let id: String
    let label: String
    let isOn: (AppSettings) -> Bool
    let set: (inout AppSettings, Bool) -> Void
    let needs: PanelNeed?

    func isAvailable(_ s: AppSettings) -> Bool { needs?.isMet(s) ?? true }
    func isChanged(_ s: AppSettings) -> Bool { isOn(s) != isOn(AppSettings()) }
}

struct PanelNeed {
    let label: String
    let isMet: (AppSettings) -> Bool
}

struct PanelSwitchGroup: Identifiable {
    let id: String
    let title: String
    let switches: [PanelSwitch]

    var foldId: FoldId { "settings:\(id)" }

    func summary(_ s: AppSettings) -> String? {
        let n = switches.filter { $0.isChanged(s) }.count
        return n == 0 ? nil : "\(n) changed"
    }
}

enum PanelSwitches {
    static func groups(feed: Feed?) -> [PanelSwitchGroup] {
        let bar = PanelNeed(label: "Bar") { $0.isItemShown(.bar) }
        let people = PanelNeed(label: "Other people") { $0.isSectionShown(.people) }
        let month = PanelNeed(label: "Month tab") { $0.isItemShown(.monthTab) }
        let hasAgents = !(feed?.agents.sources.isEmpty ?? true)
        let parts: [PanelSwitch] = [
            item(.bar, "Bar"),
            item(.forecast, "Forecast on the bar", needs: bar),
            item(.paceLine, "Pace line on the bar", needs: bar),
            item(.percent, "Percent used"),
            item(.countdown, "Time to reset"),
            flag(\.labels, "labels", "Labels"),
            flag(\.warnRunsOut, "warnRunsOut", "Warn when the pace runs out before the reset"),
        ]
        let agents: [PanelSwitch] = hasAgents ? [section(.agents, "Agent usage")] : []

        return [
            PanelSwitchGroup(id: "top", title: "Top row", switches: [
                item(.updatedTime, "Last update time"),
                item(.refreshButton, "Refresh button"),
                item(.dashboardButton, "Dashboard button"),
                item(.menuButton, "More menu"),
                item(.warnings, "Warnings"),
            ]),
            PanelSwitchGroup(id: "accounts", title: "Accounts", switches: [
                section(.meters, "Claude's meters"),
                item(.accountName, "Name"),
                item(.accountNotices, "Credits and reset notices"),
                item(.accountReset, "Weekly reset time"),
                item(.notReporting, "People not reporting"),
                item(.sessionShare, "This session's share"),
            ]),
            PanelSwitchGroup(id: "meters", title: "Meters", switches: meters(feed: feed) + parts + agents),
            PanelSwitchGroup(id: "totals", title: "Totals", switches: [
                section(.today, "Today's totals"),
                item(.tokensToday, "Tokens today"),
                item(.costToday, "Cost today"),
                item(.costWeek, "Cost, 7 days"),
            ]),
            PanelSwitchGroup(id: "people", title: "Other people", switches: [
                section(.people, "Other people"),
                item(.personTotal, "Total beside the name", needs: people),
                item(.personSpend, "Their totals", needs: people),
                item(.personAccounts, "Their accounts", needs: people),
                item(.personLastReport, "Last report time", needs: people),
            ]),
            PanelSwitchGroup(id: "lists", title: "Split, windows, models, projects", switches: [
                item(.split, "Split between people"),
                section(.windows, "Open 5-hour windows"),
                section(.models, "Busiest models"),
                section(.projects, "Busiest projects"),
            ]),
            PanelSwitchGroup(id: "month", title: "Month", switches: [
                item(.monthTab, "Month tab"),
                item(.monthTotals, "Month totals", needs: month),
                item(.monthTypes, "Tokens by type", needs: month),
                item(.monthModels, "Month models", needs: month),
                item(.monthProjects, "Month projects", needs: month),
            ]),
        ]
    }

    static func isChanged(_ s: AppSettings) -> Bool {
        let d = AppSettings()
        return s.hiddenItems != d.hiddenItems || s.hiddenMeters != d.hiddenMeters || s.hiddenSections != d.hiddenSections
            || s.labels != d.labels || s.warnRunsOut != d.warnRunsOut
    }

    static func reset(_ s: inout AppSettings) {
        let d = AppSettings()
        s.hiddenItems = d.hiddenItems
        s.hiddenMeters = d.hiddenMeters
        s.hiddenSections = d.hiddenSections
        s.labels = d.labels
        s.warnRunsOut = d.warnRunsOut
    }

    private static func meters(feed: Feed?) -> [PanelSwitch] {
        var seen = Set<String>()
        let all = (feed?.accounts ?? []) + (feed?.people ?? []).flatMap(\.accounts)
        return MeterRowModel.ordered(all.flatMap(\.meters)).filter { seen.insert($0.id).inserted }.map { m in
            PanelSwitch(id: "meter:\(m.id)", label: m.name,
                        isOn: { $0.isMeterShown(m.id) }, set: { $0.setMeter(m.id, shown: $1) }, needs: nil)
        }
    }

    private static func item(_ i: PanelItem, _ label: String, needs: PanelNeed? = nil) -> PanelSwitch {
        PanelSwitch(id: i.rawValue, label: label,
                    isOn: { $0.isItemShown(i) }, set: { $0.setItem(i, shown: $1) }, needs: needs)
    }

    private static func section(_ sec: Section, _ label: String) -> PanelSwitch {
        PanelSwitch(id: "section:\(sec.rawValue)", label: label,
                    isOn: { $0.isSectionShown(sec) }, set: { $0.setSection(sec, shown: $1) }, needs: nil)
    }

    private static func flag(_ key: WritableKeyPath<AppSettings, Bool>, _ id: String, _ label: String) -> PanelSwitch {
        PanelSwitch(id: id, label: label, isOn: { $0[keyPath: key] }, set: { $0[keyPath: key] = $1 }, needs: nil)
    }
}
