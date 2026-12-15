import AVFoundation
import UIKit

/// Muestra el video y traduce los gestos a ratón / lápiz de Windows.
///
/// Dedo:            toque = clic · mantener y arrastrar = arrastrar
/// Dos dedos:       deslizar = desplazar · toque = clic derecho
/// Tres dedos:      toque = mostrar/ocultar estadísticas
/// Apple Pencil:    lápiz de Windows con presión e inclinación (y hover en modelos compatibles)
/// Trackpad/ratón:  cursor, clic, clic derecho y desplazamiento
final class StreamView: VideoLayerView, UIPointerInteractionDelegate {
    weak var sender: MessageSender?
    var videoSize: CGSize = .zero
    var fingersEnabled = true
    var onToggleHUD: (() -> Void)?

    private enum Mode { case idle, pending, dragging, multi, ignoring }

    private static let dragThreshold: CGFloat = 8
    private static let holdDelay: TimeInterval = 0.12
    private static let tapMaxDuration: TimeInterval = 0.35

    private var mode: Mode = .idle
    private var fingers: [ObjectIdentifier: UITouch] = [:]
    private var primary: UITouch?
    private var downPoint: CGPoint = .zero
    private var lastPoint: CGPoint = .zero
    private var pendingWork: DispatchWorkItem?
    private var multiStart: TimeInterval = 0
    private var multiMax = 0
    private var multiMoved = false
    private var multiStartCentroid: CGPoint = .zero
    private var lastCentroid: CGPoint = .zero
    private var lastCount = 0
    private var tapPoint: CGPoint = .zero

    private var penDown = false
    private var penHovering = false
    private var pointerUpAction: MouseAction?

    override init(frame: CGRect) {
        super.init(frame: frame)
        isMultipleTouchEnabled = true
        backgroundColor = .black
        addInteraction(UIPointerInteraction(delegate: self))

        let hover = UIHoverGestureRecognizer(target: self, action: #selector(handleHover(_:)))
        hover.cancelsTouchesInView = false
        addGestureRecognizer(hover)

        let scroll = UIPanGestureRecognizer(target: self, action: #selector(handleScroll(_:)))
        scroll.allowedScrollTypesMask = .all
        scroll.allowedTouchTypes = []
        scroll.cancelsTouchesInView = false
        addGestureRecognizer(scroll)
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) no se usa")
    }

    // MARK: - Coordenadas

    private var videoRect: CGRect {
        guard videoSize.width > 0, videoSize.height > 0 else { return bounds }
        return AVMakeRect(aspectRatio: videoSize, insideRect: bounds)
    }

    /// Punto de la vista -> coordenadas 0..1 dentro del video.
    private func normalized(_ p: CGPoint) -> CGPoint {
        let r = videoRect
        guard r.width > 0, r.height > 0 else { return .zero }
        return CGPoint(x: (p.x - r.minX) / r.width, y: (p.y - r.minY) / r.height)
    }

    private func send(_ message: Data) {
        sender?.send(message)
    }

    private static func distance(_ a: CGPoint, _ b: CGPoint) -> CGFloat {
        hypot(a.x - b.x, a.y - b.y)
    }

    private func centroid() -> CGPoint {
        guard !fingers.isEmpty else { return .zero }
        var x: CGFloat = 0
        var y: CGFloat = 0
        for t in fingers.values {
            let p = t.location(in: self)
            x += p.x
            y += p.y
        }
        let n = CGFloat(fingers.count)
        return CGPoint(x: x / n, y: y / n)
    }

    // MARK: - Toques

    override func touchesBegan(_ touches: Set<UITouch>, with event: UIEvent?) {
        var newFingers: [UITouch] = []
        for t in touches {
            switch t.type {
            case .pencil:
                penBegan(t)
            case .indirectPointer:
                pointerBegan(t, event)
            case .direct:
                if fingersEnabled {
                    fingers[ObjectIdentifier(t)] = t
                    newFingers.append(t)
                }
            default:
                break
            }
        }
        guard !newFingers.isEmpty else { return }

        switch mode {
        case .idle:
            if fingers.count == 1, let t = newFingers.first {
                primary = t
                downPoint = t.location(in: self)
                lastPoint = downPoint
                send(Message.mouse(.move, normalized(downPoint)))
                mode = .pending
                let work = DispatchWorkItem { [weak self] in self?.beginDrag() }
                pendingWork = work
                DispatchQueue.main.asyncAfter(deadline: .now() + Self.holdDelay, execute: work)
            } else {
                beginMulti(tapAt: centroid())
            }
        case .pending:
            pendingWork?.cancel()
            beginMulti(tapAt: downPoint)
        case .multi:
            multiMax = max(multiMax, fingers.count)
            lastCount = -1
        case .dragging, .ignoring:
            break
        }
    }

    override func touchesMoved(_ touches: Set<UITouch>, with event: UIEvent?) {
        for t in touches {
            switch t.type {
            case .pencil:
                penMoved(t, event)
            case .indirectPointer:
                send(Message.mouse(.move, normalized(t.location(in: self))))
            default:
                break
            }
        }
        guard fingersEnabled else { return }

        switch mode {
        case .pending:
            if let p = primary, touches.contains(p) {
                lastPoint = p.location(in: self)
                if Self.distance(lastPoint, downPoint) > Self.dragThreshold {
                    pendingWork?.cancel()
                    beginDrag()
                }
            }
        case .dragging:
            if let p = primary, touches.contains(p) {
                lastPoint = p.location(in: self)
                send(Message.mouse(.move, normalized(lastPoint)))
            }
        case .multi:
            updateMulti()
        case .idle, .ignoring:
            break
        }
    }

    override func touchesEnded(_ touches: Set<UITouch>, with event: UIEvent?) {
        touchesFinished(touches, event: event, cancelled: false)
    }

    override func touchesCancelled(_ touches: Set<UITouch>, with event: UIEvent?) {
        touchesFinished(touches, event: event, cancelled: true)
    }

    private func touchesFinished(_ touches: Set<UITouch>, event: UIEvent?, cancelled: Bool) {
        var ended: [UITouch] = []
        for t in touches {
            switch t.type {
            case .pencil:
                penEnded(t)
            case .indirectPointer:
                pointerEnded(t)
            case .direct:
                if fingers.removeValue(forKey: ObjectIdentifier(t)) != nil {
                    ended.append(t)
                }
            default:
                break
            }
        }
        guard !ended.isEmpty else { return }
        let primaryEnded = primary.map { p in ended.contains { $0 === p } } ?? false

        switch mode {
        case .pending:
            if primaryEnded {
                pendingWork?.cancel()
                if !cancelled {
                    let p = normalized(downPoint)
                    send(Message.mouse(.leftDown, p))
                    send(Message.mouse(.leftUp, p))
                }
                primary = nil
                mode = fingers.isEmpty ? .idle : .ignoring
            }
        case .dragging:
            if primaryEnded {
                send(Message.mouse(.leftUp, normalized(lastPoint)))
                primary = nil
                mode = fingers.isEmpty ? .idle : .ignoring
            }
        case .multi:
            if fingers.isEmpty {
                let duration = ProcessInfo.processInfo.systemUptime - multiStart
                if !cancelled && !multiMoved && duration < Self.tapMaxDuration {
                    if multiMax == 2 {
                        let p = normalized(tapPoint)
                        send(Message.mouse(.move, p))
                        send(Message.mouse(.rightDown, p))
                        send(Message.mouse(.rightUp, p))
                    } else if multiMax >= 3 {
                        onToggleHUD?()
                    }
                }
                primary = nil
                mode = .idle
            } else {
                lastCount = -1
            }
        case .ignoring:
            if fingers.isEmpty { mode = .idle }
        case .idle:
            break
        }
    }

    private func beginDrag() {
        guard mode == .pending else { return }
        mode = .dragging
        send(Message.mouse(.leftDown, normalized(downPoint)))
        if lastPoint != downPoint {
            send(Message.mouse(.move, normalized(lastPoint)))
        }
    }

    private func beginMulti(tapAt point: CGPoint) {
        mode = .multi
        multiStart = ProcessInfo.processInfo.systemUptime
        multiMax = fingers.count
        multiMoved = false
        tapPoint = point
        let c = centroid()
        multiStartCentroid = c
        lastCentroid = c
        lastCount = fingers.count
    }

    private func updateMulti() {
        let c = centroid()
        if fingers.count != lastCount {
            // Cambió el número de dedos: el centro salta, no es un desplazamiento real.
            lastCount = fingers.count
            lastCentroid = c
            return
        }
        if !multiMoved && Self.distance(c, multiStartCentroid) > 10 {
            multiMoved = true
        }
        if multiMoved && fingers.count == 2 {
            let dx = c.x - lastCentroid.x
            let dy = c.y - lastCentroid.y
            if dx != 0 || dy != 0 {
                send(Message.scroll(dx: dx, dy: dy))
            }
        }
        lastCentroid = c
    }

    // MARK: - Apple Pencil

    private static func tilt(altitude: CGFloat, azimuth: CGFloat) -> CGPoint {
        let fromVertical = min(max(0, .pi / 2 - altitude), 1.5)
        let t = tan(fromVertical)
        return CGPoint(x: atan(t * cos(azimuth)) * 180 / .pi, y: atan(t * sin(azimuth)) * 180 / .pi)
    }

    private func penMessage(_ phase: PenPhase, _ t: UITouch) -> Data {
        let p = normalized(t.preciseLocation(in: self))
        let pressure = t.maximumPossibleForce > 0 ? min(1, t.force / t.maximumPossibleForce) : 0.5
        let tilt = Self.tilt(altitude: t.altitudeAngle, azimuth: t.azimuthAngle(in: self))
        return Message.pen(phase, p, pressure: phase == .up ? 0 : pressure, tiltX: tilt.x, tiltY: tilt.y)
    }

    private func penBegan(_ t: UITouch) {
        penDown = true
        send(penMessage(.down, t))
    }

    private func penMoved(_ t: UITouch, _ event: UIEvent?) {
        // Las muestras intermedias (hasta 240 por segundo) hacen trazos más suaves.
        let samples = event?.coalescedTouches(for: t) ?? [t]
        for s in samples {
            send(penMessage(.move, s))
        }
    }

    private func penEnded(_ t: UITouch) {
        send(penMessage(.up, t))
        penDown = false
        if !penHovering {
            send(penMessage(.leave, t))
        }
    }

    // MARK: - Trackpad / ratón conectado al iPad

    private func pointerBegan(_ t: UITouch, _ event: UIEvent?) {
        let p = normalized(t.location(in: self))
        send(Message.mouse(.move, p))
        if event?.buttonMask.contains(.secondary) == true {
            send(Message.mouse(.rightDown, p))
            pointerUpAction = .rightUp
        } else {
            send(Message.mouse(.leftDown, p))
            pointerUpAction = .leftUp
        }
    }

    private func pointerEnded(_ t: UITouch) {
        if let up = pointerUpAction {
            send(Message.mouse(up, normalized(t.location(in: self))))
        }
        pointerUpAction = nil
    }

    @objc private func handleHover(_ g: UIHoverGestureRecognizer) {
        let p = normalized(g.location(in: self))
        let isPencil = g.zOffset > 0
        switch g.state {
        case .began, .changed:
            if isPencil {
                penHovering = true
                if !penDown {
                    let tilt = Self.tilt(altitude: g.altitudeAngle, azimuth: g.azimuthAngle(in: self))
                    send(Message.pen(.hover, p, pressure: 0, tiltX: tilt.x, tiltY: tilt.y))
                }
            } else {
                send(Message.mouse(.move, p))
            }
        case .ended, .cancelled, .failed:
            if penHovering {
                penHovering = false
                if !penDown {
                    send(Message.pen(.leave, p, pressure: 0, tiltX: 0, tiltY: 0))
                }
            }
        default:
            break
        }
    }

    @objc private func handleScroll(_ g: UIPanGestureRecognizer) {
        guard g.state == .began || g.state == .changed else { return }
        let tr = g.translation(in: self)
        if tr != .zero {
            send(Message.scroll(dx: tr.x, dy: tr.y))
            g.setTranslation(.zero, in: self)
        }
    }

    // El cursor de Windows ya viene dibujado en el video: ocultamos el del iPad.
    func pointerInteraction(_ interaction: UIPointerInteraction, styleFor region: UIPointerRegion) -> UIPointerStyle? {
        UIPointerStyle.hidden()
    }
}
