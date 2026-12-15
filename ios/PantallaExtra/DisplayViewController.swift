import UIKit

final class DisplayViewController: UIViewController, StreamServerDelegate {
    private let streamView = StreamView(frame: .zero)
    private let waitingView = WaitingView()
    private let hud = HUDView()
    private let server = StreamServer()
    private var renderer: VideoRenderer!
    private var started = false
    private var ipTimer: Timer?
    private var state: StreamServer.State = .starting

    // MARK: - Vista

    override func loadView() {
        view = UIView()
        view.backgroundColor = .black
    }

    override func viewDidLoad() {
        super.viewDidLoad()

        streamView.frame = view.bounds
        streamView.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        view.addSubview(streamView)

        waitingView.frame = view.bounds
        waitingView.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        view.addSubview(waitingView)

        hud.translatesAutoresizingMaskIntoConstraints = false
        hud.isHidden = true
        view.addSubview(hud)
        NSLayoutConstraint.activate([
            hud.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 16),
            hud.leadingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.leadingAnchor, constant: 16),
        ])

        renderer = VideoRenderer(layer: streamView.displayLayer)
        renderer.onVideoSize = { [weak self] size in
            self?.streamView.videoSize = size
        }
        renderer.onFirstFrame = { [weak self] in
            self?.setWaitingVisible(false)
        }
        // Se llama desde la cola de red: no toca la vista, solo el servidor.
        renderer.onNeedKeyframe = { @Sendable [server] in
            server.send(Message.keyframeRequest())
        }

        server.delegate = self
        server.video = renderer
        streamView.sender = server
        streamView.onToggleHUD = { [weak self] in
            guard let self else { return }
            self.hud.isHidden.toggle()
        }
        hud.onDisconnect = { [weak self] in
            self?.server.disconnect()
        }
        hud.onFingersChanged = { [weak self] enabled in
            self?.streamView.fingersEnabled = enabled
        }
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        guard !started else { return }
        started = true
        server.helloFields = makeHello()
        server.start()
        refreshAddress()
        ipTimer = Timer.scheduledTimer(withTimeInterval: 3, repeats: true) { [weak self] _ in
            self?.refreshAddress()
        }
    }

    override var prefersStatusBarHidden: Bool { true }
    override var prefersHomeIndicatorAutoHidden: Bool { true }
    override var preferredScreenEdgesDeferringSystemGestures: UIRectEdge { .all }
    override var supportedInterfaceOrientations: UIInterfaceOrientationMask { .landscape }

    func appBecameActive() {
        guard started else { return }
        server.ensureListening()
        refreshAddress()
    }

    // MARK: - Saludo

    private func makeHello() -> [String: Any] {
        let screen = view.window?.windowScene?.screen ?? UIScreen.main
        let native = screen.nativeBounds.size
        let width = Int(max(native.width, native.height))
        let height = Int(min(native.width, native.height))
        return [
            "name": UIDevice.current.name,
            "model": UIDevice.current.model,
            "width": width,
            "height": height,
            "scale": Double(screen.nativeScale),
            "maxFps": screen.maximumFramesPerSecond,
            "codecs": VideoRenderer.supportedCodecs,
            "version": Wire.version,
        ]
    }

    private func refreshAddress() {
        waitingView.setAddress(NetworkInfo.wifiAddress(), advertising: server.wifiAdvertising)
    }

    private func setWaitingVisible(_ visible: Bool) {
        UIView.animate(withDuration: 0.25) {
            self.waitingView.alpha = visible ? 1 : 0
        }
        waitingView.isUserInteractionEnabled = visible
    }

    // MARK: - StreamServerDelegate

    func server(_ server: StreamServer, didChange state: StreamServer.State) {
        self.state = state
        switch state {
        case .starting:
            waitingView.setStatus("Iniciando…", detail: nil)
        case .waiting:
            UIApplication.shared.isIdleTimerDisabled = false
            streamView.videoSize = .zero
            hud.isHidden = true
            setWaitingVisible(true)
            waitingView.setStatus("Esperando a la PC…", detail: nil)
        case .connected(let usb):
            UIApplication.shared.isIdleTimerDisabled = true
            waitingView.setStatus(usb ? "Conectado por USB‑C" : "Conectado por Wi‑Fi", detail: "Preparando la imagen…")
        case .streaming:
            UIApplication.shared.isIdleTimerDisabled = true
        case .failed(let message):
            waitingView.setStatus("Reintentando…", detail: message)
        }
    }

    func server(_ server: StreamServer, didReceiveStatus text: String) {
        waitingView.setStatus(waitingView.statusText, detail: text)
    }

    func server(_ server: StreamServer, didUpdate stats: StreamServer.Stats) {
        hud.update(stats)
    }
}

// MARK: - Pantalla de espera

final class WaitingView: UIView {
    private let titleLabel = UILabel()
    private let statusLabel = UILabel()
    private let detailLabel = UILabel()
    private let stepsLabel = UILabel()
    private let addressLabel = UILabel()
    private let gesturesLabel = UILabel()
    private(set) var statusText = ""

    override init(frame: CGRect) {
        super.init(frame: frame)
        backgroundColor = UIColor(red: 0.05, green: 0.06, blue: 0.09, alpha: 1)

        let icon = UIImageView(image: UIImage(systemName: "display.2"))
        icon.tintColor = UIColor(red: 0.04, green: 0.52, blue: 1, alpha: 1)
        icon.preferredSymbolConfiguration = UIImage.SymbolConfiguration(pointSize: 64, weight: .regular)
        icon.contentMode = .scaleAspectFit

        titleLabel.text = "PantallaExtra"
        titleLabel.font = .systemFont(ofSize: 40, weight: .bold)
        titleLabel.textColor = .white

        statusLabel.font = .systemFont(ofSize: 24, weight: .semibold)
        statusLabel.textColor = UIColor(white: 0.92, alpha: 1)

        detailLabel.font = .systemFont(ofSize: 17)
        detailLabel.textColor = UIColor(white: 0.65, alpha: 1)
        detailLabel.numberOfLines = 0
        detailLabel.textAlignment = .center

        stepsLabel.numberOfLines = 0
        stepsLabel.textAlignment = .left
        stepsLabel.attributedText = Self.steps()

        addressLabel.font = .monospacedSystemFont(ofSize: 17, weight: .medium)
        addressLabel.textColor = UIColor(white: 0.8, alpha: 1)
        addressLabel.numberOfLines = 0
        addressLabel.textAlignment = .center

        gesturesLabel.font = .systemFont(ofSize: 14)
        gesturesLabel.textColor = UIColor(white: 0.5, alpha: 1)
        gesturesLabel.numberOfLines = 0
        gesturesLabel.textAlignment = .center
        gesturesLabel.text = "Toque = clic · Mantener y arrastrar = arrastrar · 2 dedos = desplazar · "
            + "Toque con 2 dedos = clic derecho · Toque con 3 dedos = estadísticas · Apple Pencil con presión"

        let stack = UIStackView(arrangedSubviews: [icon, titleLabel, statusLabel, detailLabel, stepsLabel,
                                                   addressLabel, gesturesLabel])
        stack.axis = .vertical
        stack.alignment = .center
        stack.spacing = 14
        stack.setCustomSpacing(6, after: titleLabel)
        stack.setCustomSpacing(28, after: detailLabel)
        stack.setCustomSpacing(24, after: stepsLabel)
        stack.setCustomSpacing(36, after: addressLabel)
        stack.translatesAutoresizingMaskIntoConstraints = false
        addSubview(stack)
        NSLayoutConstraint.activate([
            stack.centerXAnchor.constraint(equalTo: centerXAnchor),
            stack.centerYAnchor.constraint(equalTo: centerYAnchor),
            stack.widthAnchor.constraint(lessThanOrEqualToConstant: 720),
            stack.leadingAnchor.constraint(greaterThanOrEqualTo: leadingAnchor, constant: 32),
        ])
        setStatus("Iniciando…", detail: nil)
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) no se usa")
    }

    private static func steps() -> NSAttributedString {
        let text = NSMutableAttributedString()
        let items = [
            "Abre PantallaExtra en tu PC con Windows.",
            "Conecta el iPad con un cable USB‑C (lo más fluido) o usa la misma red Wi‑Fi.",
            "La imagen aparece sola en unos segundos.",
        ]
        let para = NSMutableParagraphStyle()
        para.paragraphSpacing = 8
        for (i, item) in items.enumerated() {
            text.append(NSAttributedString(string: "\(i + 1)  ", attributes: [
                .font: UIFont.systemFont(ofSize: 18, weight: .bold),
                .foregroundColor: UIColor(red: 0.04, green: 0.52, blue: 1, alpha: 1),
                .paragraphStyle: para,
            ]))
            text.append(NSAttributedString(string: item + (i < items.count - 1 ? "\n" : ""), attributes: [
                .font: UIFont.systemFont(ofSize: 18),
                .foregroundColor: UIColor(white: 0.85, alpha: 1),
                .paragraphStyle: para,
            ]))
        }
        return text
    }

    func setStatus(_ status: String, detail: String?) {
        statusText = status
        statusLabel.text = status
        detailLabel.text = detail
        detailLabel.isHidden = (detail ?? "").isEmpty
    }

    func setAddress(_ ip: String?, advertising: Bool) {
        if let ip {
            addressLabel.text = advertising
                ? "Wi‑Fi: IP de este iPad  \(ip)"
                : "Wi‑Fi: IP \(ip) — permite «Red local» para PantallaExtra en Ajustes"
        } else {
            addressLabel.text = "Wi‑Fi: sin conexión (puedes usar el cable USB‑C)"
        }
    }
}

// MARK: - Estadísticas

final class HUDView: UIView {
    private let label = UILabel()
    private let fingersSwitch = UISwitch()
    var onDisconnect: (() -> Void)?
    var onFingersChanged: ((Bool) -> Void)?

    override init(frame: CGRect) {
        super.init(frame: frame)
        backgroundColor = UIColor(white: 0.08, alpha: 0.85)
        layer.cornerRadius = 14
        layer.cornerCurve = .continuous

        label.font = .monospacedSystemFont(ofSize: 14, weight: .medium)
        label.textColor = .white
        label.numberOfLines = 0
        label.text = "—"

        let fingersLabel = UILabel()
        fingersLabel.text = "Dedos como ratón"
        fingersLabel.font = .systemFont(ofSize: 14)
        fingersLabel.textColor = UIColor(white: 0.85, alpha: 1)
        fingersSwitch.isOn = true
        fingersSwitch.addTarget(self, action: #selector(fingersToggled), for: .valueChanged)
        let fingersRow = UIStackView(arrangedSubviews: [fingersLabel, fingersSwitch])
        fingersRow.spacing = 10
        fingersRow.alignment = .center

        var config = UIButton.Configuration.filled()
        config.title = "Desconectar"
        config.baseBackgroundColor = UIColor(red: 0.9, green: 0.28, blue: 0.3, alpha: 1)
        config.cornerStyle = .medium
        let button = UIButton(configuration: config)
        button.addTarget(self, action: #selector(disconnectTapped), for: .touchUpInside)

        let stack = UIStackView(arrangedSubviews: [label, fingersRow, button])
        stack.axis = .vertical
        stack.alignment = .leading
        stack.spacing = 10
        stack.translatesAutoresizingMaskIntoConstraints = false
        addSubview(stack)
        NSLayoutConstraint.activate([
            stack.topAnchor.constraint(equalTo: topAnchor, constant: 14),
            stack.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -14),
            stack.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 16),
            stack.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -16),
        ])
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) no se usa")
    }

    func update(_ s: StreamServer.Stats) {
        let link = s.usb ? "USB‑C" : "Wi‑Fi"
        let rtt = s.rttMs.map { String(format: "%.1f ms", $0) } ?? "—"
        label.text = """
        \(link) · \(s.codec) \(s.width)×\(s.height)
        \(String(format: "%.0f", s.fps)) fps · \(String(format: "%.1f", s.mbps)) Mbps
        Latencia de red: \(rtt)
        """
    }

    @objc private func fingersToggled() {
        onFingersChanged?(fingersSwitch.isOn)
    }

    @objc private func disconnectTapped() {
        onDisconnect?()
    }
}

// MARK: - Red

enum NetworkInfo {
    /// IP de Wi-Fi del iPad (interfaz en0), para conectarse a mano desde la PC.
    static func wifiAddress() -> String? {
        var ifaddr: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&ifaddr) == 0, let first = ifaddr else { return nil }
        defer { freeifaddrs(ifaddr) }
        var fallback: String?
        for ptr in sequence(first: first, next: { $0.pointee.ifa_next }) {
            let iface = ptr.pointee
            guard let addr = iface.ifa_addr, addr.pointee.sa_family == UInt8(AF_INET) else { continue }
            let name = String(cString: iface.ifa_name)
            guard name.hasPrefix("en") else { continue }
            var host = [CChar](repeating: 0, count: Int(NI_MAXHOST))
            let rc = getnameinfo(addr, socklen_t(addr.pointee.sa_len), &host, socklen_t(host.count),
                                 nil, 0, NI_NUMERICHOST)
            guard rc == 0 else { continue }
            let ip = host.withUnsafeBufferPointer { String(cString: $0.baseAddress!) }
            if name == "en0" { return ip }
            fallback = fallback ?? ip
        }
        return fallback
    }
}
