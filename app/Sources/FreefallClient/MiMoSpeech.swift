import Foundation

/// MiMo sends base64-encoded, mono 24 kHz PCM16 in chat completion events.
public final class MiMoSpeech: StreamingSpeech {
    public static let endpoint = URL(string: "https://api.xiaomimimo.com/v1/chat/completions")!
    public static let model = "mimo-v2.5-tts"
    public static let keyAccount = "MIMO_API_KEY"

    public init(key: String, voice: String = "mimo_default", sink: PCMSink = VoicePlayer(),
                fallback: SpeechEngine? = nil, fetch: @escaping Fetch = MiMoSpeech.urlSessionFetch) {
        super.init(name: "mimo", endpoint: Self.endpoint, key: key, sink: sink, fallback: fallback, fetch: fetch) { text in
            ["model": Self.model, "stream": true,
             "messages": [["role": "assistant", "content": text]],
             "audio": ["format": "pcm16", "voice": voice]]
        }
    }

    enum StreamError: Error { case invalidAudio, incomplete }

    struct Decoder {
        private var receivedAudio = false
        private(set) var done = false

        mutating func consume(_ line: String) throws -> Data? {
            guard line.hasPrefix("data:") else { return nil }
            let payload = line.dropFirst(5).trimmingCharacters(in: .whitespaces)
            if payload == "[DONE]" {
                guard receivedAudio else { throw StreamError.incomplete }
                done = true
                return nil
            }
            guard let event = try JSONSerialization.jsonObject(with: Data(payload.utf8)) as? [String: Any],
                  event["error"] == nil, let choices = event["choices"] as? [[String: Any]] else {
                throw StreamError.incomplete
            }
            guard let choice = choices.first else { return nil }
            if let reason = choice["finish_reason"] as? String, reason != "stop" { throw StreamError.incomplete }
            let delta = choice["delta"] as? [String: Any]
            let audio = delta?["audio"] as? [String: Any]
            guard let encoded = audio?["data"] as? String, !encoded.isEmpty else { return nil }
            guard let pcm = Data(base64Encoded: encoded), pcm.count.isMultiple(of: 2) else {
                throw StreamError.invalidAudio
            }
            receivedAudio = true
            return pcm
        }
    }

    public static func urlSessionFetch(_ request: URLRequest) -> AsyncThrowingStream<Data, Error> {
        stream(request) { bytes, continuation in
            var decoder = Decoder()
            for try await line in bytes.lines {
                try Task.checkCancellation()
                if let pcm = try decoder.consume(line) { continuation.yield(pcm) }
                if decoder.done { return }
            }
            throw StreamError.incomplete
        }
    }
}
