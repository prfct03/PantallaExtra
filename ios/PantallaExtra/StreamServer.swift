import Foundation
import Network

/// Recibe la imagen de la PC y le envía los toques.
///
/// El iPad escucha en el puerto 52020. La PC se conecta:
/// - por USB-C: a través de usbmuxd (la conexión llega desde 127.0.0.1)
/// - por Wi-Fi: directamente (el iPad se anuncia por Bonjour)
protocol StreamServerDelegate: AnyObject {
    /// Siempre en el hilo principal.
    func server(_ server: StreamServer, didChange state: StreamServer.State)
    func server(_ server: StreamServer, didReceiveStatus text: String)
    func server(_ server: StreamServer, didUpdate stats: StreamServer.Stats)
}

/// Recibe el video en la cola de red del servidor.
protocol VideoSink: AnyObject {
    func configure(_ config: StreamConfig)
    func frame(_ data: Data, keyframe: Bool)
    func reset()
}

protocol MessageSender: AnyObject {
    func send(_ message: Data)
}

final class StreamServer: MessageSender {
    enum State: Equatable {
        case starting
        case waiting
        case connected(usb: Bool)
        case streaming(usb: Bool)
        case failed(String)
    }

    struct Stats {
        var fps: Double = 0
        var mbps: Double = 0
        var rttMs: Double?
        var codec: String = ""
        var width = 0
        var height = 0
        var usb = false
    }

    weak var delegate: StreamServerDelegate?
    weak var video: VideoSink?
    /// Datos del saludo (resolución, Hz, códecs). Se fijan antes de start().
    var helloFields: [String: Any] = [:]
    private(set) var wifiAdvertising = false

    private let queue = DispatchQueue(label: "pantallaextra.red", qos: .userInteractive)
    private var listener: NWListener?
    private var connection: NWConnection?
    private var advertise = true
    private var buffer = Data()
    private var readPos = 0
    private var pingTimer: DispatchSourceTimer?
    private var statsTimer: DispatchSourceTimer?
    private var stats = Stats()
    private var framesInWindow = 0
    private var bytesInWindow = 0
    private var windowStart = DispatchTime.now()
    private var streaming = false
    private var restartScheduled = false

    // MARK: - Ciclo de vida

    func start() {
        queue.async { self.startListener() }
    }

    /// Al volver al primer plano: si el listener murió, se vuelve a crear.
    func ensureListening() {
        queue.async {
            if let state = self.listener?.state {
                switch state {
                case .ready, .setup, .waiting:
                    return
                default:
                    break
                }
            }
            self.startListener()
        }
    }

    func disconnect() {
        queue.async { self.connection?.cancel() }
    }

    func send(_ message: Data) {
        queue.async {
            guard let conn = self.connection, conn.state == .ready else { return }
            conn.send(content: message, completion: .contentProcessed { _ in })
        }
    }

    // MARK: - Listener

    private func startListener() {
        listener?.cancel()
        listener = nil
        let tcp = NWProtocolTCP.Options()
        tcp.noDelay = true
        tcp.enableKeepalive = true
        tcp.keepaliveIdle = 5
        let params = NWParameters(tls: nil, tcp: tcp)
        params.allowLocalEndpointReuse = true
        guard let port = NWEndpoint.Port(rawValue: Wire.port) else { return }
        do {
            let l = try NWListener(using: params, on: port)
            if advertise {
                l.service = NWListener.Service(type: Wire.serviceType)
            }
            l.stateUpdateHandler = { [weak self, weak l] state in
                guard let self, let l, l === self.listener else { return }
                self.listenerChanged(state)
            }
            l.newConnectionHandler = { [weak self] conn in
                self?.accept(conn)
            }
            listener = l
            l.start(queue: queue)
            publish(.starting)
        } catch {
            publish(.failed("No se pudo abrir el puerto \(Wire.port): \(error.localizedDescription)"))
            scheduleRestart()
        }
    }

    private func listenerChanged(_ state: NWListener.State) {
        switch state {
        case .ready:
            wifiAdvertising = advertise
            if connection == nil { publish(.waiting) }
        case .waiting(let error):
            // Sin permiso de "Red local" Bonjour falla: seguimos solo por USB.
            if advertise, case .dns(let code) = error, code == -65570 {
                advertise = false
                startListener()
            }
        case .failed(let error):
            if advertise, case .dns = error {
                advertise = false
            }
            publish(.failed("La conexión se reinicia (\(error.localizedDescription))"))
            scheduleRestart()
        default:
            break
        }
    }

    private func scheduleRestart() {
        guard !restartScheduled else { return }
        restartScheduled = true
        queue.asyncAfter(deadline: .now() + 1.5) {
            self.restartScheduled = false
            self.startListener()
        }
    }

    // MARK: - Conexión

    private func accept(_ conn: NWConnection) {
        // Una conexión nueva reemplaza a la anterior (p. ej. al pasar de Wi-Fi a USB).
        if let old = connection {
            old.stateUpdateHandler = nil
            old.cancel()
            endSession()
        }
        connection = conn
        buffer = Data()
        readPos = 0
        conn.stateUpdateHandler = { [weak self, weak conn] state in
            guard let self, let conn, conn === self.connection else { return }
            self.connectionChanged(conn, state)
        }
        conn.start(queue: queue)
    }

    private func connectionChanged(_ conn: NWConnection, _ state: NWConnection.State) {
        switch state {
        case .ready:
            let usb = Self.isLoopback(conn.endpoint)
            stats = Stats()
            stats.usb = usb
            conn.send(content: Message.hello(helloFields), completion: .contentProcessed { _ in })
            receive(on: conn)
            startTimers()
            publish(.connected(usb: usb))
        case .failed, .cancelled:
            connection = nil
            endSession()
            publish(.waiting)
        default:
            break
        }
    }

    private func endSession() {
        pingTimer?.cancel()
        pingTimer = nil
        statsTimer?.cancel()
        statsTimer = nil
        streaming = false
        video?.reset()
    }

    private static func isLoopback(_ endpoint: NWEndpoint) -> Bool {
        if case .hostPort(let host, _) = endpoint {
            switch host {
            case .ipv4(let a):
                return a.isLoopback
            case .ipv6(let a):
                return a.isLoopback || "\(a)".hasSuffix("127.0.0.1")
            default:
                return "\(host)".contains("127.0.0.1") || "\(host)" == "::1"
            }
        }
        return false
    }

    private func receive(on conn: NWConnection) {
        conn.receive(minimumIncompleteLength: 1, maximumLength: 1 << 20) { [weak self] data, _, isComplete, error in
            guard let self, conn === self.connection else { return }
            if let data, !data.isEmpty {
                self.buffer.append(data)
                self.parse()
            }
            if isComplete || error != nil {
                conn.cancel()
                return
            }
            self.receive(on: conn)
        }
    }

    private func parse() {
        while true {
            let available = buffer.count - readPos
            if available < 5 { break }
            let type = buffer[buffer.startIndex + readPos]
            let length = Int(buffer.uint32BigEndian(at: readPos + 1))
            if length > Wire.maxPayload {
                connection?.cancel()
                return
            }
            if available < 5 + length { break }
            let start = buffer.startIndex + readPos + 5
            if type == Wire.frame, length >= 1 {
                let keyframe = buffer[start] & 0x01 != 0
                let frame = buffer.subdata(in: (start + 1)..<(start + length))
                readPos += 5 + length
                handleFrame(frame, keyframe: keyframe)
            } else {
                let payload = buffer.subdata(in: start..<(start + length))
                readPos += 5 + length
                handle(type, payload)
            }
        }
        if readPos > 0 && (readPos == buffer.count || readPos > 4 << 20) {
            buffer.removeSubrange(buffer.startIndex..<(buffer.startIndex + readPos))
            readPos = 0
        }
    }

    private func handleFrame(_ frame: Data, keyframe: Bool) {
        framesInWindow += 1
        bytesInWindow += frame.count
        video?.frame(frame, keyframe: keyframe)
        if !streaming {
            streaming = true
            publish(.streaming(usb: stats.usb))
        }
    }

    private func handle(_ type: UInt8, _ payload: Data) {
        switch type {
        case Wire.config:
            guard let config = try? JSONDecoder().decode(StreamConfig.self, from: payload) else { return }
            stats.codec = config.codec.uppercased()
            stats.width = config.width
            stats.height = config.height
            video?.configure(config)
        case Wire.pong:
            guard payload.count == 8 else { return }
            let sent = payload.uint64BigEndian(at: 0)
            let now = Self.nowMicros()
            if now >= sent {
                let rtt = Double(now - sent) / 1000.0
                stats.rttMs = stats.rttMs.map { $0 * 0.7 + rtt * 0.3 } ?? rtt
            }
        case Wire.status:
            if let msg = try? JSONDecoder().decode(StatusMessage.self, from: payload) {
                DispatchQueue.main.async { self.delegate?.server(self, didReceiveStatus: msg.text) }
            }
        default:
            break
        }
    }

    // MARK: - Ping y estadísticas

    private static func nowMicros() -> UInt64 {
        DispatchTime.now().uptimeNanoseconds / 1000
    }

    private func startTimers() {
        pingTimer?.cancel()
        let ping = DispatchSource.makeTimerSource(queue: queue)
        ping.schedule(deadline: .now() + 0.5, repeating: 1.0)
        ping.setEventHandler { [weak self] in
            guard let self, let conn = self.connection, conn.state == .ready else { return }
            conn.send(content: Message.ping(Self.nowMicros()), completion: .contentProcessed { _ in })
        }
        ping.resume()
        pingTimer = ping

        statsTimer?.cancel()
        windowStart = .now()
        framesInWindow = 0
        bytesInWindow = 0
        let st = DispatchSource.makeTimerSource(queue: queue)
        st.schedule(deadline: .now() + 1, repeating: 1.0)
        st.setEventHandler { [weak self] in
            guard let self else { return }
            let now = DispatchTime.now()
            let dt = Double(now.uptimeNanoseconds - self.windowStart.uptimeNanoseconds) / 1e9
            if dt > 0 {
                self.stats.fps = Double(self.framesInWindow) / dt
                self.stats.mbps = Double(self.bytesInWindow) * 8 / dt / 1e6
            }
            self.framesInWindow = 0
            self.bytesInWindow = 0
            self.windowStart = now
            let snapshot = self.stats
            DispatchQueue.main.async { self.delegate?.server(self, didUpdate: snapshot) }
        }
        st.resume()
        statsTimer = st
    }

    private func publish(_ state: State) {
        DispatchQueue.main.async { self.delegate?.server(self, didChange: state) }
    }
}
