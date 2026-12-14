import SwiftUI
import UIKit
import JARVISKit

struct PairingView: View {
    @State private var pairingCode = ""
    @State private var status = ""
    @State private var isPaired = KeychainStore.load(key: .deviceId) != nil

    var body: some View {
        Form {
            if isPaired {
                Section("Device") {
                    HStack {
                        Text("Status")
                        Spacer()
                        Text("Paired").foregroundColor(.green)
                    }
                    if let deviceId = KeychainStore.load(key: .deviceId) {
                        HStack {
                            Text("Device ID")
                            Spacer()
                            Text(deviceId).font(.caption).foregroundColor(.secondary)
                        }
                    }
                }
                Section {
                    Button("Unpair Device", role: .destructive) { unpair() }
                }
            } else {
                Section("Pair with JARVIS Cloud") {
                    TextField("Pairing Code", text: $pairingCode)
                        .textInputAutocapitalization(.characters)
                        .fontDesign(.monospaced)
                    Button("Pair") { Task { await pair() } }
                        .disabled(pairingCode.count < 8)
                }
                if !status.isEmpty {
                    Section { Text(status).foregroundColor(.red) }
                }
            }
        }
    }

    private func pair() async {
        // Call POST /api/devices/pair
        status = "Pairing..."
        guard let url = URL(string: "\(getBaseURL())/api/devices/pair") else { return }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")

        let deviceId = "iphone-15pm-\(UUID().uuidString.prefix(8))"
        let body: [String: Any] = [
            "pairing_code": pairingCode,
            "device_id": deviceId,
            "device_type": "iphone",
            "device_name": UIDevice.current.name,
        ]
        request.httpBody = try? JSONSerialization.data(withJSONObject: body)

        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            guard let http = response as? HTTPURLResponse, http.statusCode == 200 else {
                status = "Pairing failed — invalid code"
                return
            }
            let result = try JSONDecoder().decode(PairResult.self, from: data)
            KeychainStore.save(key: .deviceId, value: deviceId)
            KeychainStore.save(key: .deviceSecret, value: result.deviceSecret)
            KeychainStore.save(key: .vercelURL, value: getBaseURL())
            isPaired = true
            status = ""
        } catch {
            status = "Error: \(error.localizedDescription)"
        }
    }

    private func unpair() {
        KeychainStore.delete(key: .deviceId)
        KeychainStore.delete(key: .deviceSecret)
        isPaired = false
    }

    private func getBaseURL() -> String {
        KeychainStore.load(key: .vercelURL) ?? "https://jarvis-cloud-five.vercel.app"
    }
}

struct PairResult: Codable {
    let deviceSecret: String
    let streamEndpoint: String
    let commandEndpoint: String

    enum CodingKeys: String, CodingKey {
        case deviceSecret = "device_secret"
        case streamEndpoint = "stream_endpoint"
        case commandEndpoint = "command_endpoint"
    }
}
