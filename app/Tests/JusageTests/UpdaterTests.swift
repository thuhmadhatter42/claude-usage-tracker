import Sparkle
import XCTest
@testable import Jusage

final class UpdaterTests: XCTestCase {
    func testNoUpdaterOutsideABundledAppWithAFeed() {
        XCTAssertFalse(AppUpdater.isUpdatable(bundle: Bundle(for: UpdaterTests.self)))
        let u = AppUpdater(bundle: Bundle(for: UpdaterTests.self))
        XCTAssertFalse(u.canCheck)
        u.checkInBackgroundAtLaunch()
        u.checkForUpdates()
    }

    private func bundle(id: String, automatic: Bool?) throws -> Bundle {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("upd-\(UUID().uuidString).app")
        try FileManager.default.createDirectory(at: dir.appendingPathComponent("Contents"), withIntermediateDirectories: true)
        var plist: [String: Any] = ["CFBundleIdentifier": id]
        if let automatic { plist["SUEnableAutomaticChecks"] = automatic }
        try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
            .write(to: dir.appendingPathComponent("Contents/Info.plist"))
        return try XCTUnwrap(Bundle(url: dir))
    }

    func testDevBuildsSkipTheLaunchCheck() throws {
        XCTAssertFalse(AppUpdater.launchCheckAllowed(bundle: try bundle(id: "com.example.jusage.dev", automatic: true)))
        XCTAssertFalse(AppUpdater.launchCheckAllowed(bundle: try bundle(id: "com.example.jusage", automatic: false)),
                       "automatic checks off in the plist also means no launch check")
        XCTAssertTrue(AppUpdater.launchCheckAllowed(bundle: try bundle(id: "com.example.jusage", automatic: true)))
        XCTAssertTrue(AppUpdater.launchCheckAllowed(bundle: try bundle(id: "com.example.jusage", automatic: nil)))
    }

    private func shippedSettings(savedSilentInstall: Bool?) throws -> SPUUpdaterSettings {
        let template = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("Resources/Info.plist.in")
        var plist = try XCTUnwrap(PropertyListSerialization.propertyList(
            from: Data(contentsOf: template), format: nil) as? [String: Any])
        let name = "upd-\(UUID().uuidString)"
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("\(name).app")
        try FileManager.default.createDirectory(at: dir.appendingPathComponent("Contents"), withIntermediateDirectories: true)
        let domain = TestDefaults.folder.appendingPathComponent(name).path
        plist["CFBundleIdentifier"] = "com.example.jusage.\(name)"
        plist["SUDefaultsDomain"] = domain
        let saved = try XCTUnwrap(TestDefaults.make(name))
        if let savedSilentInstall { saved.set(savedSilentInstall, forKey: "SUAutomaticallyUpdate") }
        try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
            .write(to: dir.appendingPathComponent("Contents/Info.plist"))
        return SPUUpdaterSettings(hostBundle: try XCTUnwrap(Bundle(url: dir)))
    }

    func testAFreshCopyAsksBeforeInstalling() throws {
        let settings = try shippedSettings(savedSilentInstall: nil)
        XCTAssertTrue(settings.automaticallyChecksForUpdates)
        XCTAssertFalse(settings.automaticallyDownloadsUpdates)
    }

    func testAnOlderCopyWithSilentInstallSavedAsksToo() throws {
        let settings = try shippedSettings(savedSilentInstall: true)
        XCTAssertFalse(settings.automaticallyDownloadsUpdates)
        XCTAssertFalse(settings.allowsAutomaticUpdates, "the update window offers no silent-install box")
    }

    func testTheBuiltAppCarriesTheSparkleKeys() throws {
        guard let path = ProcessInfo.processInfo.environment["APP_INFO_PLIST"], !path.isEmpty else {
            throw XCTSkip("set APP_INFO_PLIST=<App>.app/Contents/Info.plist to check the built app")
        }
        let plist = try XCTUnwrap(NSDictionary(contentsOfFile: path) as? [String: Any], "unreadable \(path)")
        let feed = try XCTUnwrap(plist["SUFeedURL"] as? String, "SUFeedURL missing")
        XCTAssertTrue(feed.hasPrefix("https://"), "the feed is https: \(feed)")
        let key = try XCTUnwrap(plist["SUPublicEDKey"] as? String, "SUPublicEDKey missing")
        XCTAssertEqual(Data(base64Encoded: key)?.count, 32, "an Ed25519 public key is 32 bytes")
        XCTAssertEqual(plist["SUEnableAutomaticChecks"] as? Bool, true)
        XCTAssertEqual(plist["SUAllowsAutomaticUpdates"] as? Bool, false)
        XCTAssertEqual(plist["SUScheduledCheckInterval"] as? Int, 86400)
    }
}
