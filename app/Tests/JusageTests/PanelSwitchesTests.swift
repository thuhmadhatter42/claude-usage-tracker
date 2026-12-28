import XCTest
import SwiftUI
@testable import Jusage

@MainActor
final class PanelSwitchesTests: XCTestCase {
    private func fullFeed() throws -> Data {
        try Fixture.bytes { j in
            var people = j["people"] as! [[String: Any]]
            people[0]["generated"] = "2026-11-26T21:10:00-08:00"
            j["people"] = people
        }
    }

    private func store(_ change: (inout AppSettings) -> Void = { _ in }) -> SettingsStore {
        let st = SettingsStore(defaults: TestDefaults.make("jusage-switches-\(UUID().uuidString)")!)
        st.update { $0.openFolds = [FoldID.detail, FoldID.projects, FoldID.person("c3d4")] }
        st.update(change)
        return st
    }

    private func picture(_ tab: Jusage.Tab, _ data: Data, _ st: SettingsStore) throws -> Data {
        let model = AppModel(now: Fixture.now)
        model.apply(.ok(data), now: Fixture.now)
        model.tab = tab
        let host = NSHostingView(rootView: ContentView(model: model, settings: st, services: ViewFixture.services()))
        host.frame = NSRect(origin: .zero, size: host.fittingSize)
        host.layoutSubtreeIfNeeded()
        let rep = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
        host.cacheDisplay(in: host.bounds, to: rep)
        return try XCTUnwrap(rep.representation(using: .png, properties: [:]))
    }

    private func switches(_ data: Data) throws -> [PanelSwitch] {
        PanelSwitches.groups(feed: try Feed.decode(data)).flatMap(\.switches)
    }

    func testEverySwitchChangesThePanelAndComesBack() throws {
        let data = try fullFeed()
        let st = store()
        let today = try picture(.today, data, st), month = try picture(.month, data, st)
        XCTAssertEqual(try picture(.today, data, st), today, "the same settings draw the same picture")
        for sw in try switches(data) {
            let was = sw.isOn(st.settings)
            st.update { sw.set(&$0, !was) }
            XCTAssertEqual(sw.isOn(st.settings), !was, sw.id)
            let changed = try picture(.today, data, st) != today || picture(.month, data, st) != month
            XCTAssertTrue(changed, "\(sw.id) changes nothing on screen")
            st.update { sw.set(&$0, was) }
            XCTAssertEqual(try picture(.today, data, st), today, "\(sw.id) did not come back")
            XCTAssertEqual(try picture(.month, data, st), month, "\(sw.id) did not come back")
        }
    }

    func testEveryItemAndSectionHasOneSwitch() throws {
        let ids = try switches(fullFeed()).map(\.id)
        XCTAssertEqual(Set(ids).count, ids.count)
        for i in PanelItem.allCases { XCTAssertTrue(ids.contains(i.rawValue), i.rawValue) }
        for s in Section.allCases { XCTAssertTrue(ids.contains("section:\(s.rawValue)"), s.rawValue) }
        XCTAssertEqual(ids.filter { $0.hasPrefix("meter:") }, ["meter:session", "meter:weekly", "meter:weekly:fable"])
    }

    func testAllOffLeavesTheGearAndOneLine() throws {
        let data = try fullFeed()
        let feed = try Feed.decode(data)
        let st = store()
        for sw in try switches(data) { st.update { sw.set(&$0, false) } }
        let time = ViewFixture.time()
        XCTAssertTrue(TodayModel.isEverythingOff(feed: feed, settings: st.settings, time: time))
        XCTAssertFalse(TodayModel.isEverythingOff(feed: feed, settings: AppSettings(), time: time))
        XCTAssertTrue(BannerText.banners(feed: feed, runError: "x", settings: st.settings, time: time).isEmpty)
        XCTAssertEqual(BannerText.banners(feed: nil, runError: "x", settings: st.settings, time: time).count, 1,
                       "before the first reading the reason always shows")
        let model = AppModel(now: Fixture.now)
        model.apply(.ok(data), now: Fixture.now)
        model.apply(.failed(line: "Keychain access was denied.", exit: 1), now: Fixture.now)
        let h = HeaderModel.make(model: model, settings: st.settings, time: time)
        XCTAssertEqual(h, HeaderModel(tabs: false, trailing: .none, warning: "Keychain access was denied.",
                                      refresh: false, dashboard: false, menu: false))
        XCTAssertEqual(TabNav.shown(.month, hasMonths: h.tabs), .today)
    }

    func testResetGoesBackToTheUsualSet() throws {
        let data = try fullFeed()
        let st = store { $0.hiddenAccounts = ["/abs/.claude"]; $0.theme = "mono" }
        let before = st.settings
        XCTAssertFalse(PanelSwitches.isChanged(before))
        for sw in try switches(data) {
            let flipped = !sw.isOn(st.settings)
            st.update { sw.set(&$0, flipped) }
            XCTAssertTrue(PanelSwitches.isChanged(st.settings), sw.id)
        }
        st.update { PanelSwitches.reset(&$0) }
        XCTAssertEqual(st.settings, before, "accounts, people, theme and folds stay")
    }

    func testGroupCountsItsChanges() throws {
        let totals = try XCTUnwrap(PanelSwitches.groups(feed: nil).first { $0.id == "totals" })
        var s = AppSettings()
        XCTAssertNil(totals.summary(s))
        s.setItem(.costToday, shown: false)
        s.setItem(.costWeek, shown: false)
        XCTAssertEqual(totals.summary(s), "2 changed")
    }

    func testASwitchThatNeedsAnotherGreysOut() throws {
        let forecast = try XCTUnwrap(try switches(fullFeed()).first { $0.id == "forecast" })
        var s = AppSettings()
        XCTAssertTrue(forecast.isAvailable(s))
        s.setItem(.bar, shown: false)
        XCTAssertFalse(forecast.isAvailable(s))
        XCTAssertEqual(forecast.needs?.label, "Bar")
    }

    func testChoicesSurviveARelaunchAndUnknownOnesLoad() throws {
        let d = TestDefaults.make("jusage-switches-\(UUID().uuidString)")!
        SettingsStore(defaults: d).update { $0.setItem(.percent, shown: false); $0.setMeter("weekly:fable", shown: false) }
        let again = SettingsStore(defaults: d)
        XCTAssertFalse(again.settings.isItemShown(.percent))
        XCTAssertFalse(again.settings.isMeterShown("weekly:fable"))
        XCTAssertTrue(again.settings.isMeterShown("weekly"))
        d.set(Data(#"{"hiddenItems":["fromALaterVersion","bar"]}"#.utf8), forKey: SettingsStore.key)
        let later = SettingsStore(defaults: d)
        XCTAssertNil(later.loadProblem)
        XCTAssertFalse(later.settings.isItemShown(.bar))
    }

    func testSpendLineParts() throws {
        let f = try Fixture.feed()
        func line(_ off: PanelItem...) -> String? {
            var s = AppSettings()
            off.forEach { s.setItem($0, shown: false) }
            return TodayModel.spend(feed: f, settings: s, time: ViewFixture.time())?.text
        }
        XCTAssertEqual(line(), "Today 18.4M tokens · $63.20 API-rate   7d $412")
        XCTAssertEqual(line(.tokensToday), "Today $63.20 API-rate   7d $412")
        XCTAssertEqual(line(.costToday, .costWeek), "Today 18.4M tokens")
        XCTAssertEqual(line(.tokensToday, .costToday), "7d $412")
        XCTAssertNil(line(.tokensToday, .costToday, .costWeek))
    }

    func testMenuBarNumberIgnoresThePanelSwitches() throws {
        let f = try Fixture.feed()
        var s = AppSettings()
        let before = TitleModel.make(feed: f, settings: s, now: Fixture.now)
        for i in PanelItem.allCases { s.setItem(i, shown: false) }
        s.setMeter("session", shown: false)
        XCTAssertEqual(TitleModel.make(feed: f, settings: s, now: Fixture.now), before)
    }

    func testShortcutsWorkWithTheirButtonsOff() throws {
        var refreshed = 0, opened: [String] = []
        let services = PanelServices(
            shortcuts: [QuickKeyID.refresh: KeyboardShortcut("r"), QuickKeyID.dashboard: KeyboardShortcut("d")],
            log: ViewLogStub(), refresh: { refreshed += 1 }, openDashboard: { opened.append($0) }, houseMenu: [],
            engine: { _ in .ok(Data()) }, loginItem: LoginItemControl(isOn: { false }, set: { _ in nil }),
            accentPicker: { AnyView(EmptyView()) }, glow: { v, _ in v }, quit: {}, foldAnimationDone: {})
        let model = AppModel(now: Fixture.now)
        model.apply(.ok(try fullFeed()), now: Fixture.now)
        let st = store { $0.setItem(.refreshButton, shown: false); $0.setItem(.dashboardButton, shown: false) }
        let host = NSHostingView(rootView: ContentView(model: model, settings: st, services: services))
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 312, height: 600), styleMask: [.borderless],
                              backing: .buffered, defer: true)
        window.isReleasedWhenClosed = false
        window.contentView = host
        host.layoutSubtreeIfNeeded()
        for (key, code) in [("r", UInt16(15)), ("d", UInt16(2))] {
            let e = try XCTUnwrap(NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: .command, timestamp: 0,
                                                   windowNumber: window.windowNumber, context: nil, characters: key,
                                                   charactersIgnoringModifiers: key, isARepeat: false, keyCode: code))
            XCTAssertTrue(window.performKeyEquivalent(with: e), key)
        }
        XCTAssertEqual(refreshed, 1)
        XCTAssertEqual(opened, ["/abs/dashboard.html"])
    }
}
