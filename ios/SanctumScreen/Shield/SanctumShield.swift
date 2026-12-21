import ManagedSettings
import ManagedSettingsUI
import UIKit

/// Custom shield screen displayed over restricted apps and web domains.
/// Reads honest pause/curfew reason and unlock clock from App Group storage.
final class SanctumShield: ShieldConfigurationDataSource {
    private func makeConfiguration(subject: String) -> ShieldConfiguration {
        let subtitleText: String
        if let holdEnd = AgentStore.holdExpiresAt, holdEnd > Date() {
            subtitleText = "Paused until \(SanctumDateParser.shortClock(holdEnd))."
        } else if let reason = AgentStore.reason, reason == "curfew" {
            if let curfew = AgentStore.schedules.first {
                let end = String(format: "%02d:%02d", curfew.endHour, curfew.endMinute)
                subtitleText = "Curfew is active until \(end)."
            } else {
                subtitleText = "Curfew is active."
            }
        } else {
            subtitleText = "\(subject) is paused right now."
        }

        return ShieldConfiguration(
            backgroundBlurStyle: .systemThickMaterial,
            backgroundColor: UIColor.systemBackground.withAlphaComponent(0.92),
            icon: UIImage(systemName: "moon.stars.fill"),
            title: ShieldConfiguration.Label(
                text: "Sanctum Screen Time",
                color: .label
            ),
            subtitle: ShieldConfiguration.Label(
                text: subtitleText,
                color: .secondaryLabel
            ),
            primaryButtonLabel: ShieldConfiguration.Label(
                text: "OK",
                color: .white
            ),
            primaryButtonBackgroundColor: .systemIndigo
        )
    }

    override func configuration(shielding application: Application) -> ShieldConfiguration {
        makeConfiguration(subject: application.localizedDisplayName ?? "This app")
    }

    override func configuration(
        shielding application: Application,
        in category: ActivityCategory
    ) -> ShieldConfiguration {
        makeConfiguration(subject: application.localizedDisplayName ?? category.localizedDisplayName ?? "This app")
    }

    override func configuration(shielding webDomain: WebDomain) -> ShieldConfiguration {
        makeConfiguration(subject: webDomain.domain ?? "This site")
    }

    override func configuration(
        shielding webDomain: WebDomain,
        in category: ActivityCategory
    ) -> ShieldConfiguration {
        makeConfiguration(subject: webDomain.domain ?? category.localizedDisplayName ?? "This site")
    }
}
