import CoreGraphics
import Foundation

/// Protocolo entre el iPad y la PC. Debe coincidir con windows/pantallaextra/protocol.py.
/// Cada mensaje: [tipo: UInt8][longitud: UInt32 big-endian][datos].
enum Wire {
    static let port: UInt16 = 52020
    static let serviceType = "_pantallaextra._tcp"
    static let version = 1
    static let maxPayload = 32 * 1024 * 1024

    // iPad -> PC
    static let hello: UInt8 = 0x01
    static let ping: UInt8 = 0x02
    static let mouse: UInt8 = 0x10
    static let scroll: UInt8 = 0x11
    static let pen: UInt8 = 0x12
    static let keyframe: UInt8 = 0x13

    // PC -> iPad
    static let config: UInt8 = 0x81
    static let frame: UInt8 = 0x82
    static let pong: UInt8 = 0x83
    static let status: UInt8 = 0x84
}

enum MouseAction: UInt8 {
    case move = 0
    case leftDown = 1
    case leftUp = 2
    case rightDown = 3
    case rightUp = 4
    case middleDown = 5
    case middleUp = 6
}

enum PenPhase: UInt8 {
    case hover = 0
    case down = 1
    case move = 2
    case up = 3
    case leave = 4
}

struct StreamConfig: Decodable {
    let codec: String
    let width: Int
    let height: Int
    let fps: Int
    let nalLength: Int
    let parameterSets: [String]
}

struct StatusMessage: Decodable {
    let text: String
}

extension Data {
    mutating func appendBigEndian<T: FixedWidthInteger>(_ value: T) {
        let be = value.bigEndian
        Swift.withUnsafeBytes(of: be) { raw in
            self.append(contentsOf: raw)
        }
    }

    mutating func appendFloat(_ value: Float) {
        appendBigEndian(value.bitPattern)
    }

    func uint32BigEndian(at offset: Int) -> UInt32 {
        let i = startIndex + offset
        return UInt32(self[i]) << 24 | UInt32(self[i + 1]) << 16 | UInt32(self[i + 2]) << 8 | UInt32(self[i + 3])
    }

    func uint64BigEndian(at offset: Int) -> UInt64 {
        var v: UInt64 = 0
        for k in 0..<8 {
            v = v << 8 | UInt64(self[startIndex + offset + k])
        }
        return v
    }
}

enum Message {
    static func make(_ type: UInt8, _ payload: Data = Data()) -> Data {
        var d = Data(capacity: 5 + payload.count)
        d.append(type)
        d.appendBigEndian(UInt32(payload.count))
        d.append(payload)
        return d
    }

    static func hello(_ fields: [String: Any]) -> Data {
        let json = (try? JSONSerialization.data(withJSONObject: fields)) ?? Data("{}".utf8)
        return make(Wire.hello, json)
    }

    static func ping(_ micros: UInt64) -> Data {
        var p = Data()
        p.appendBigEndian(micros)
        return make(Wire.ping, p)
    }

    static func mouse(_ action: MouseAction, _ point: CGPoint) -> Data {
        var p = Data()
        p.append(action.rawValue)
        p.appendFloat(Float(point.x))
        p.appendFloat(Float(point.y))
        return make(Wire.mouse, p)
    }

    static func scroll(dx: CGFloat, dy: CGFloat) -> Data {
        var p = Data()
        p.appendFloat(Float(dx))
        p.appendFloat(Float(dy))
        return make(Wire.scroll, p)
    }

    static func pen(_ phase: PenPhase, _ point: CGPoint, pressure: CGFloat, tiltX: CGFloat, tiltY: CGFloat) -> Data {
        var p = Data()
        p.append(phase.rawValue)
        p.appendFloat(Float(point.x))
        p.appendFloat(Float(point.y))
        p.appendFloat(Float(pressure))
        p.appendFloat(Float(tiltX))
        p.appendFloat(Float(tiltY))
        return make(Wire.pen, p)
    }

    static func keyframeRequest() -> Data {
        make(Wire.keyframe)
    }
}
