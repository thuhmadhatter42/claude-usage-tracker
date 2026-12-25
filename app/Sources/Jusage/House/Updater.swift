import Combine
import Foundation
import Sparkle
import SwiftUI

final class AppUpdater: NSObject, ObservableObject, SPUUpdaterDelegate {
    @Published private(set) var canCheck = false
    var isBusy: () -> Bool = { false }
    private var controller: SPUStandardUpdaterController?
    private let launchCheck: Bool
    private let retryAfter: TimeInterval
    private var install: (() -> Void)?
    private var checkedAtLaunch = false

    init(bundle: Bundle = .main, retryAfter: TimeInterval = 30) {
        launchCheck = AppUpdater.launchCheckAllowed(bundle: bundle)
        self.retryAfter = retryAfter
        super.init()
        guard AppUpdater.isUpdatable(bundle: bundle) else {
            AppLog.shared.info("update", "no updater: not a bundled app with SUFeedURL")
            return
        }
        let c = SPUStandardUpdaterController(startingUpdater: true, updaterDelegate: self, userDriverDelegate: nil)
        controller = c
        c.updater.publisher(for: \.canCheckForUpdates).receive(on: DispatchQueue.main).assign(to: &$canCheck)
        AppLog.shared.info("update", "Sparkle, feed \(c.updater.feedURL?.absoluteString ?? "none"), automatic checks \(c.updater.automaticallyChecksForUpdates ? "on" : "off"), installs by itself \(c.updater.automaticallyDownloadsUpdates ? "on" : "off")")
    }

    static func isUpdatable(bundle: Bundle) -> Bool {
        bundle.bundleURL.pathExtension == "app" && bundle.object(forInfoDictionaryKey: "SUFeedURL") is String
    }

    static func launchCheckAllowed(bundle: Bundle) -> Bool {
        if (bundle.bundleIdentifier ?? "").hasSuffix(".dev") { return false }
        return (bundle.object(forInfoDictionaryKey: "SUEnableAutomaticChecks") as? Bool) != false
    }

    func checkInBackgroundAtLaunch() {
        guard !checkedAtLaunch else { return }
        checkedAtLaunch = true
        guard launchCheck else {
            AppLog.shared.info("update", "launch check skipped (dev build or automatic checks off)")
            return
        }
        guard let c = controller else {
            AppLog.shared.info("update", "launch check skipped (no updater)")
            return
        }
        AppLog.shared.info("update", "launch check (Sparkle, in the background)")
        c.updater.checkForUpdatesInBackground()
    }

    func checkForUpdates() {
        DispatchQueue.main.async {
            guard let c = self.controller, c.updater.canCheckForUpdates else {
                AppLog.shared.warn("update", "Check for Updates pressed but the updater cannot check right now")
                return
            }
            AppLog.shared.info("update", "user asked to check for updates")
            c.checkForUpdates(nil)
        }
    }

    func updater(_ updater: SPUUpdater, willInstallUpdateOnQuit item: SUAppcastItem,
                 immediateInstallationBlock immediateInstallHandler: @escaping () -> Void) -> Bool {
        downloaded(version: item.displayVersionString, install: immediateInstallHandler)
        return true
    }

    func updater(_ updater: SPUUpdater, didAbortWithError error: Error) {
        let e = error as NSError
        if e.domain == SUSparkleErrorDomain, e.code == Int(SUError.noUpdateError.rawValue) { return }
        AppLog.shared.warn("update", "update stopped: \(e.localizedDescription) (\(e.domain) \(e.code))")
    }

    func downloaded(version: String, install: @escaping () -> Void) {
        AppLog.shared.info("update", "\(version) is downloaded and checked")
        self.install = install
        DispatchQueue.main.async { self.installWhenIdle() }
    }

    private func installWhenIdle() {
        guard let install else { return }
        if isBusy() {
            DispatchQueue.main.asyncAfter(deadline: .now() + retryAfter) { [weak self] in self?.installWhenIdle() }
            return
        }
        self.install = nil
        AppLog.shared.info("update", "installing the update and reopening")
        install()
    }
}

struct CheckForUpdatesButton: View {
    @ObservedObject var updater: AppUpdater
    var body: some View {
        Button("Check for Updates…") { updater.checkForUpdates() }
            .disabled(!updater.canCheck)
    }
}

struct UpdateCommands: Commands {
    @ObservedObject var updater: AppUpdater
    var body: some Commands {
        CommandGroup(after: .appInfo) { CheckForUpdatesButton(updater: updater) }
    }
}
