import Foundation

/// BluFi constants shared by the client and its protocol tests.
enum BluFiKind {
    static let ctrl: UInt8 = 0
    static let data: UInt8 = 1
}

enum BluFiSubtype {
    // CTRL
    static let ack: UInt8 = 0
    static let connect: UInt8 = 3
    static let status: UInt8 = 5
    static let scan: UInt8 = 9
    // DATA
    static let ssid: UInt8 = 2
    static let password: UInt8 = 3
    static let wifiState: UInt8 = 15
    static let wifiList: UInt8 = 17
    static let error: UInt8 = 18
    static let custom: UInt8 = 19
}

enum BluFiFlags {
    static let encrypted: UInt8 = 1
    static let checksum: UInt8 = 2
    static let direction: UInt8 = 4
    static let requireAck: UInt8 = 8
    static let fragment: UInt8 = 16
}

/// A Wi-Fi network reported by the duck.
struct WifiNetwork: Identifiable, Hashable {
    let ssid: String
    let rssi: Int
    var id: String { ssid }
}

/// Completed messages parsed out of notify packets.
enum BluFiEvent {
    case wifiList([WifiNetwork])
    case wifiState(connected: Bool)
    case identity([UInt8])
    case error(String)
}

/// Plaintext BluFi framing used by the duck's host service.
enum BluFiFrame {
    static func crc16(_ bytes: [UInt8]) -> UInt16 {
        var crc: UInt16 = 0xffff
        for byte in bytes {
            crc ^= UInt16(byte) << 8
            for _ in 0..<8 {
                if crc & 0x8000 != 0 {
                    crc = (crc << 1) ^ 0x1021
                } else {
                    crc = crc << 1
                }
            }
        }
        return crc ^ 0xffff
    }

    static func build(kind: UInt8, subtype: UInt8, seq: UInt8, payload: [UInt8] = [],
                      flags: UInt8 = BluFiFlags.direction | BluFiFlags.checksum) -> Data {
        precondition(payload.count <= 255, "BluFi frame too large")
        var frame: [UInt8] = [(subtype << 2) | kind, flags, seq, UInt8(payload.count)]
        frame.append(contentsOf: payload)
        if flags & BluFiFlags.checksum != 0 {
            let crc = crc16(Array(frame[2...]))
            frame.append(UInt8(crc & 0xff))
            frame.append(UInt8(crc >> 8))
        }
        return Data(frame)
    }

    static func parse(_ data: [UInt8]) -> (kind: UInt8, subtype: UInt8, seq: UInt8,
                                           payload: [UInt8], flags: UInt8)? {
        guard data.count >= 4 else { return nil }
        let type = data[0]
        let flags = data[1]
        let seq = data[2]
        let size = Int(data[3])
        let expected = 4 + size + ((flags & BluFiFlags.checksum) != 0 ? 2 : 0)
        guard flags & BluFiFlags.encrypted == 0, data.count == expected else { return nil }
        if flags & BluFiFlags.checksum != 0 {
            let crc = UInt16(data[data.count - 2]) | (UInt16(data[data.count - 1]) << 8)
            guard crc16(Array(data[2..<(data.count - 2)])) == crc else { return nil }
        }
        return (type & 0x03, type >> 2, seq, Array(data[4..<(4 + size)]), flags)
    }

    /// WIFI_LIST payload: [len][rssi][ssid]...; a fragmented message starts
    /// with a two-byte total length.
    static func parseWifiList(_ payload: [UInt8], fragmented: Bool) -> [WifiNetwork] {
        guard !payload.isEmpty else { return [] }
        var bytes = payload
        if fragmented {
            guard bytes.count >= 2 else { return [] }
            let total = Int(bytes[0]) | (Int(bytes[1]) << 8)
            bytes = Array(bytes[2...].prefix(total))
        }
        var index = 0
        var networks: [WifiNetwork] = []
        while index + 2 <= bytes.count {
            let nameLength = Int(bytes[index])
            guard nameLength >= 1, index + 1 + nameLength <= bytes.count else { break }
            let rssi = Int(Int8(bitPattern: bytes[index + 1]))
            let nameBytes = Array(bytes[(index + 2)..<(index + 1 + nameLength)])
            if let name = String(bytes: nameBytes, encoding: .utf8), !name.isEmpty {
                networks.append(WifiNetwork(ssid: name, rssi: rssi))
            }
            index += 1 + nameLength
        }
        return networks
    }
}

/// Stateful BluFi session: sequence numbers, fragment reassembly, parsing.
struct BluFiSession {
    private(set) var sequence: UInt8 = 0
    private var fragments: [UInt8] = []
    private var fragmentType: (kind: UInt8, subtype: UInt8)?

    mutating func nextSequence() -> UInt8 {
        sequence = sequence &+ 1
        return sequence
    }

    mutating func build(kind: UInt8, subtype: UInt8, payload: [UInt8] = []) -> Data {
        BluFiFrame.build(kind: kind, subtype: subtype, seq: nextSequence(), payload: payload)
    }

    mutating func feed(_ data: Data) -> BluFiEvent? {
        guard let frame = BluFiFrame.parse([UInt8](data)) else { return nil }
        if frame.flags & BluFiFlags.fragment != 0 {
            if fragmentType == nil {
                fragmentType = (frame.kind, frame.subtype)
                fragments = []
            } else if fragmentType! != (frame.kind, frame.subtype) {
                fragmentType = nil
                fragments = []
                return nil
            }
            fragments.append(contentsOf: frame.payload)
            return nil
        }
        var payload = frame.payload
        var fragmented = false
        if let type = fragmentType {
            guard type == (frame.kind, frame.subtype) else {
                fragmentType = nil
                fragments = []
                return nil
            }
            payload = fragments + payload
            fragments = []
            fragmentType = nil
            fragmented = true
        }
        switch (frame.kind, frame.subtype) {
        case (BluFiKind.data, BluFiSubtype.wifiList):
            return .wifiList(BluFiFrame.parseWifiList(payload, fragmented: fragmented))
        case (BluFiKind.data, BluFiSubtype.wifiState):
            return .wifiState(connected: payload.count >= 2 && payload[1] == 0)
        case (BluFiKind.data, BluFiSubtype.error):
            return .error(String(bytes: payload, encoding: .utf8) ?? "unknown error")
        case (BluFiKind.data, BluFiSubtype.custom):
            return .identity(payload)
        default:
            return nil
        }
    }
}
