import SwiftUI

enum TodayModel {
    static let noAccounts = "Run `jusage live` once in Terminal to show Claude's limits here."
    static let everythingOff = "Everything is turned off. Settings turns it back on."

    /// Shown accounts in number order (#1, #2, then the rest), never by label (R-53).
    static func accounts(feed: Feed, settings: AppSettings) -> [Feed.Account] {
        feed.accounts.filter { settings.isAccountShown($0.key) }.sorted { $0.number < $1.number }
    }

    /// The account blocks the Today tab draws: none while "Claude's meters" is off (R-84).
    static func meterBlocks(feed: Feed, settings: AppSettings) -> [Feed.Account] {
        settings.isSectionShown(.meters) ? accounts(feed: feed, settings: settings) : []
    }

    static func blocks(feed: Feed, settings: AppSettings, time: DisplayTime) -> [AccountBlockModel] {
        meterBlocks(feed: feed, settings: settings)
            .map { AccountBlockModel.make(account: $0, feed: feed, settings: settings, time: time, own: true) }
            .filter { !$0.isEmpty }
    }

    static func spend(feed: Feed, settings: AppSettings, time: DisplayTime) -> SpendLineModel? {
        guard settings.isSectionShown(.today) else { return nil }
        return SpendLineModel.make(today: feed.totals.today, week: feed.totals.week, asOf: feed.totals.asOf,
                                   staleAfter: feed.rules.staleAfterS, settings: settings, time: time)
    }

    static func people(feed: Feed, settings: AppSettings, time: DisplayTime) -> [PersonFoldModel] {
        settings.isSectionShown(.people) ? PeopleModel.make(feed: feed, settings: settings, time: time) : []
    }

    static func isEverythingOff(feed: Feed, settings: AppSettings, time: DisplayTime) -> Bool {
        !feed.accounts.isEmpty
            && blocks(feed: feed, settings: settings, time: time).isEmpty
            && spend(feed: feed, settings: settings, time: time) == nil
            && people(feed: feed, settings: settings, time: time).isEmpty
            && !DetailModel.isShown(feed: feed, settings: settings, time: time)
            && !ProjectsModel.isShown(feed: feed, settings: settings)
    }
}

struct TodayView: View {
    let feed: Feed
    let banners: [Banner]
    let settings: AppSettings
    let time: DisplayTime
    let palette: Palette
    let setFold: (FoldId, Bool) -> Void

    var body: some View {
        let blocks = TodayModel.blocks(feed: feed, settings: settings, time: time)
        let spend = TodayModel.spend(feed: feed, settings: settings, time: time)
        let people = TodayModel.people(feed: feed, settings: settings, time: time)
        VStack(alignment: .leading, spacing: Layout.blockGap) {
            if TodayModel.isEverythingOff(feed: feed, settings: settings, time: time), banners.isEmpty {
                Text(TodayModel.everythingOff).font(Layout.small).foregroundColor(palette.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            ForEach(banners) { ErrorBanner(banner: $0, palette: palette) }
            if feed.accounts.isEmpty {
                Text(TodayModel.noAccounts).font(Layout.small).foregroundColor(palette.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            ForEach(blocks) { AccountBlock(model: $0, palette: palette) }
            if let spend { SpendLine(model: spend, palette: palette) }
            PeopleFolds(folds: people, settings: settings, palette: palette, setFold: setFold)
            if DetailModel.isShown(feed: feed, settings: settings, time: time) {
                SplitFold(feed: feed, settings: settings, time: time, palette: palette, setFold: setFold)
            }
            if ProjectsModel.isShown(feed: feed, settings: settings) {
                ProjectsFold(feed: feed, settings: settings, palette: palette, setFold: setFold)
            }
        }
    }
}
