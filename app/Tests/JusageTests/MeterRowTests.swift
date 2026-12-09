import XCTest
@testable import Jusage

final class MeterRowTests: XCTestCase {
    private func row(_ f: Feed, account i: Int = 0, meter id: String, own: Bool = true,
                     settings: AppSettings = AppSettings(), now: Date = Fixture.now) -> MeterRowModel {
        let a = f.accounts[i]
        let m = a.meters.first { $0.id == id }!
        return MeterRowModel.make(meter: m, account: a, feed: f, settings: settings, time: ViewFixture.time(now), own: own)
    }

    func testFillsFromTheMetersOwnNumbers() throws {
        let r = row(try Fixture.feed(), meter: "session")
        XCTAssertEqual(r.used, 0.37, accuracy: 1e-9)
        XCTAssertEqual(r.shadow!, 0.74, accuracy: 1e-9)
        XCTAssertEqual(r.line!, 0.5, accuracy: 1e-9)
        XCTAssertEqual(r.tone, .state(.green))
        XCTAssertEqual(r.pctText, "37%")
        XCTAssertEqual(r.countdown, "2h 30m")
        XCTAssertNil(r.label, "Labels is off by default")
        XCTAssertEqual(row(try Fixture.feed(), meter: "weekly").shadow!, 1.0, accuracy: 1e-9, "landing capped at 100")
    }

    func testShadowOnlyWhenForecastAboveUsed() throws {
        let below = try ViewFixture.feed(account: 0, meter: 0) { m in
            var p = m["pace"] as! [String: Any]; p["landing"] = 30.0; m["pace"] = p
        }
        XCTAssertNil(row(below, meter: "session").shadow, "landing under used: no shadow")
        let noForecast = try ViewFixture.feed(account: 0, meter: 0) { m in
            var p = m["pace"] as! [String: Any]; p["forecast"] = false; m["pace"] = p
        }
        XCTAssertNil(row(noForecast, meter: "session").shadow)
        let noLanding = try ViewFixture.feed(account: 0, meter: 0) { m in
            var p = m["pace"] as! [String: Any]; p["landing"] = NSNull(); m["pace"] = p
        }
        XCTAssertNil(row(noLanding, meter: "session").shadow)
        XCTAssertNotNil(row(try Fixture.feed(), meter: "session").shadow)
    }

    func testStaleHidesShadowAndColour() throws {
        // Account 2 was read at 21:12: 28 minutes old at 21:40.
        let r = row(try Fixture.feed(), account: 1, meter: "session")
        XCTAssertEqual(r.tone, .grey)
        XCTAssertNil(r.shadow)
        XCTAssertNil(r.runsOut)
        XCTAssertFalse(r.glows, "a grey number never glows red")
        XCTAssertEqual(r.pctText, "98%", "the last value stays visible")
        XCTAssertTrue(r.hover.hasSuffix("Last read 28 min ago"), r.hover)
        XCTAssertFalse(r.hover.contains("rate-limiting"), r.hover)
        // The same meter at 21:26 (14 min old) is still coloured.
        let fresh = row(try Fixture.feed(), account: 1, meter: "session", now: Fixture.date("2026-11-26T21:26:59-08:00"))
        XCTAssertEqual(fresh.tone, .state(.red))
        XCTAssertTrue(fresh.glows)
    }

    func testResetPassedHidesLineAndForecast() throws {
        let after = Fixture.date("2026-11-27T00:11:00-08:00")
        let r = row(try Fixture.feed(), meter: "session", now: after)
        XCTAssertEqual(r.tone, .grey)
        XCTAssertNil(r.line)
        XCTAssertNil(r.shadow)
        XCTAssertEqual(r.countdown, Fmt.resetDueText)
        XCTAssertTrue(r.hover.contains("resetting"), r.hover)
    }

    func testRunsOutLineOwnMetersOnlyAndSetting() throws {
        let f = try Fixture.feed()
        XCTAssertEqual(row(f, meter: "weekly").runsOut, "Runs out Sun 20:26")
        XCTAssertNil(row(f, meter: "weekly", own: false).runsOut, "never on other people's meters")
        var s = AppSettings()
        s.warnRunsOut = false
        XCTAssertNil(row(f, meter: "weekly", settings: s).runsOut)
        XCTAssertNil(row(f, meter: "session").runsOut)
        let afterReset = try ViewFixture.feed(account: 0, meter: 1) { m in
            var p = m["pace"] as! [String: Any]; p["runs_out"] = "2026-12-01T00:00:00-08:00"; m["pace"] = p
        }
        XCTAssertNil(row(afterReset, meter: "weekly").runsOut, "runs out after the reset: no line")
    }

    func testLabelsUseAnthropicsWords() throws {
        var s = AppSettings()
        s.labels = true
        XCTAssertEqual(row(try Fixture.feed(), meter: "weekly:fable", settings: s).label, "Weekly · Fable")
    }

    func testHoverIsThreeLines() throws {
        let weekly = row(try Fixture.feed(), meter: "weekly")
        XCTAssertEqual(weekly.hover, "Weekly \u{00B7} 52% used\nRuns out Sun 20:26, 20h 33m before reset\nResets Mon 17:00")
    }

    func testHoverOmitsTheRunsOutLineWhenNoneIsForecast() throws {
        let r = row(try Fixture.feed(), meter: "session")
        XCTAssertEqual(r.hover, "Session \u{00B7} 37% used\nResets Fri 00:10")
    }

    func testHoverHasNoLegendSourceOrStateLines() throws {
        for id in ["session", "weekly"] {
            let h = row(try Fixture.feed(), meter: id).hover
            for word in ["Bright fill", "Dark fill", "White line", "From ", "Amber", "Green", "Red:", "On pace", "At this pace"] {
                XCTAssertFalse(h.contains(word), "\(word) in \(h)")
            }
        }
        let cc = try ViewFixture.feed(account: 0, meter: 0) { m in
            m["source"] = "statusline"; m["read_at"] = "2026-11-26T21:37:00-08:00"
        }
        XCTAssertFalse(row(cc, meter: "session").hover.contains("Claude Code"))
    }

    func testHoverRunsOutLineNeedsARunOutBeforeTheReset() throws {
        let afterReset = try ViewFixture.feed(account: 0, meter: 1) { m in
            var p = m["pace"] as! [String: Any]; p["runs_out"] = "2026-12-01T00:00:00-08:00"; m["pace"] = p
        }
        XCTAssertFalse(row(afterReset, meter: "weekly").hover.contains("Runs out"))
    }

    func testStaleHoverAddsOnlyTheAge() throws {
        let r = row(try Fixture.feed(), account: 1, meter: "session")
        XCTAssertEqual(r.hover.split(separator: "\n").last.map(String.init), "Last read 28 min ago", r.hover)
        XCTAssertFalse(r.hover.contains("Runs out"), "a grey meter carries no forecast")
        let fresh = row(try Fixture.feed(), account: 1, meter: "session", now: Fixture.date("2026-11-26T21:26:59-08:00"))
        XCTAssertFalse(fresh.hover.contains("Last read"), fresh.hover)
    }

    func testVoiceOverSentence() throws {
        XCTAssertEqual(row(try Fixture.feed(), meter: "session").voiceOver,
                       "Session, 37 percent used, green, resets Fri 00:10.")
        XCTAssertEqual(row(try Fixture.feed(), account: 1, meter: "session").voiceOver,
                       "Session, 98 percent used, grey, not current, resets 23:00.")
    }

    func testMeterWithNoResetTimeRendersWithoutResetText() throws {
        let f = try ViewFixture.feed(account: 0, meter: 0) { m in
            m["resets_at"] = NSNull()
            var p = m["pace"] as! [String: Any]
            p["state"] = NSNull(); p["forecast"] = false; p["landing"] = NSNull()
            m["pace"] = p
        }
        let r = row(f, meter: "session")
        XCTAssertEqual(r.countdown, "\u{2014}")
        XCTAssertEqual(r.pctText, "37%")
        XCTAssertFalse(r.hover.contains("Resets "), r.hover)
        XCTAssertFalse(r.voiceOver.contains("resets"), r.voiceOver)
        XCTAssertNil(r.runsOut)
        let t = TitleModel.make(feed: f, settings: AppSettings(), now: Fixture.now, hour12: false, timeZone: ViewFixture.tz)
        XCTAssertEqual(t[0].text, "37%")
        XCTAssertFalse(t[0].hover.contains("resets"), t[0].hover)
    }
}
