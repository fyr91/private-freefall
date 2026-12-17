import Foundation
import FreefallCore
import Testing
@testable import FreefallApp

@MainActor @Test func volcengineSettingsKeepSpeechAndPlannerKeysSeparate() throws {
    let suite = "ai.freefall.test.\(UUID().uuidString)"
    let defaults = try #require(UserDefaults(suiteName: suite))
    defer { defaults.removePersistentDomain(forName: suite) }
    defaults.set("DeepSeek", forKey: "provider")
    defaults.set("volcengine:asr", forKey: "speechModel")
    let state = AppState(store: defaults)
    #expect(SettingsView(state: state).keyAccount == "DEEPSEEK_API_KEY")
    #expect(state.brainArguments == ["--stt", "volcengine:asr"])
    #expect(state.keyAccountsForBrain.contains("VOLCENGINE_SPEECH_API_KEY"))
    #expect(!state.voiceKeptLocal)
    state.consent = Disclosure.Consent(accepted: Set(state.recipients(includeLive: false)))
    #expect(!state.disclosureAccepted)
    #expect(state.disclosureText.contains("Volcengine receives push-to-talk audio"))
    state.setVoiceLocal(true)
    #expect(!state.keyAccountsForBrain.contains("VOLCENGINE_SPEECH_API_KEY"))
    #expect(state.brainArguments == ["--stt", "whisper-local"])
    #expect(state.disclosureAccepted)
}
