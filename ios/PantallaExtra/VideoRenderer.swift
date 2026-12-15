import AVFoundation
import CoreMedia
import UIKit
import VideoToolbox

/// Vista cuya capa muestra el video decodificado por hardware.
class VideoLayerView: UIView {
    override class var layerClass: AnyClass { AVSampleBufferDisplayLayer.self }

    var displayLayer: AVSampleBufferDisplayLayer {
        // swiftlint:disable:next force_cast
        layer as! AVSampleBufferDisplayLayer
    }
}

/// Convierte los fotogramas H.264/HEVC recibidos en imágenes en pantalla.
/// Se llama desde la cola de red; cada fotograma se muestra en cuanto llega
/// (sin búfer de reproducción) para tener la menor latencia posible.
final class VideoRenderer: VideoSink {
    private let displayLayer: AVSampleBufferDisplayLayer
    private var format: CMVideoFormatDescription?
    private var waitingForKeyframe = true
    private var lastKeyframeRequest = Date.distantPast

    /// Hilo principal: tamaño del video (para ajustar el área táctil).
    var onVideoSize: ((CGSize) -> Void)?
    /// Hilo principal: llegó el primer fotograma visible.
    var onFirstFrame: (() -> Void)?
    /// Cola de red: el decodificador necesita una imagen completa.
    var onNeedKeyframe: (() -> Void)?

    private var shownFirstFrame = false

    static var supportedCodecs: [String] {
        var codecs = ["h264"]
        if VTIsHardwareDecodeSupported(kCMVideoCodecType_HEVC) {
            codecs.insert("hevc", at: 0)
        }
        return codecs
    }

    init(layer: AVSampleBufferDisplayLayer) {
        displayLayer = layer
        layer.videoGravity = .resizeAspect
        layer.backgroundColor = UIColor.black.cgColor
    }

    // MARK: - VideoSink

    func configure(_ config: StreamConfig) {
        let sets = config.parameterSets.compactMap { Data(base64Encoded: $0) }
        guard let fd = Self.makeFormat(codec: config.codec, sets: sets, nalLength: config.nalLength) else {
            requestKeyframe()
            return
        }
        format = fd
        waitingForKeyframe = true
        displayLayer.flush()
        let dims = CMVideoFormatDescriptionGetDimensions(fd)
        let size = CGSize(width: Int(dims.width), height: Int(dims.height))
        DispatchQueue.main.async { self.onVideoSize?(size) }
    }

    func frame(_ data: Data, keyframe: Bool) {
        guard let format, !data.isEmpty else { return }
        if displayLayer.status == .failed {
            // Pasa, por ejemplo, al volver de segundo plano o tras un error de decodificación.
            displayLayer.flush()
            waitingForKeyframe = true
            requestKeyframe()
        }
        if waitingForKeyframe {
            guard keyframe else { return }
            waitingForKeyframe = false
        }
        guard let sample = Self.makeSampleBuffer(data, format: format) else { return }
        displayLayer.enqueue(sample)
        if !shownFirstFrame {
            shownFirstFrame = true
            DispatchQueue.main.async { self.onFirstFrame?() }
        }
    }

    func reset() {
        format = nil
        waitingForKeyframe = true
        shownFirstFrame = false
        let layer = displayLayer
        DispatchQueue.main.async { layer.flushAndRemoveImage() }
    }

    private func requestKeyframe() {
        let now = Date()
        guard now.timeIntervalSince(lastKeyframeRequest) > 1.5 else { return }
        lastKeyframeRequest = now
        onNeedKeyframe?()
    }

    // MARK: - CoreMedia

    private static func makeFormat(codec: String, sets: [Data], nalLength: Int) -> CMVideoFormatDescription? {
        guard !sets.isEmpty, sets.allSatisfy({ !$0.isEmpty }) else { return nil }
        let buffers: [UnsafeMutablePointer<UInt8>] = sets.map { set in
            let p = UnsafeMutablePointer<UInt8>.allocate(capacity: set.count)
            set.copyBytes(to: p, count: set.count)
            return p
        }
        defer { buffers.forEach { $0.deallocate() } }
        let pointers: [UnsafePointer<UInt8>] = buffers.map { UnsafePointer($0) }
        let sizes: [Int] = sets.map { $0.count }
        var description: CMFormatDescription?
        let status: OSStatus = pointers.withUnsafeBufferPointer { pp -> OSStatus in
            sizes.withUnsafeBufferPointer { ss -> OSStatus in
                if codec == "hevc" {
                    return CMVideoFormatDescriptionCreateFromHEVCParameterSets(
                        allocator: kCFAllocatorDefault,
                        parameterSetCount: sets.count,
                        parameterSetPointers: pp.baseAddress!,
                        parameterSetSizes: ss.baseAddress!,
                        nalUnitHeaderLength: Int32(nalLength),
                        extensions: nil,
                        formatDescriptionOut: &description
                    )
                }
                return CMVideoFormatDescriptionCreateFromH264ParameterSets(
                    allocator: kCFAllocatorDefault,
                    parameterSetCount: sets.count,
                    parameterSetPointers: pp.baseAddress!,
                    parameterSetSizes: ss.baseAddress!,
                    nalUnitHeaderLength: Int32(nalLength),
                    formatDescriptionOut: &description
                )
            }
        }
        return status == noErr ? description : nil
    }

    private static func makeSampleBuffer(_ data: Data, format: CMVideoFormatDescription) -> CMSampleBuffer? {
        let length = data.count
        var block: CMBlockBuffer?
        var status = CMBlockBufferCreateWithMemoryBlock(
            allocator: kCFAllocatorDefault,
            memoryBlock: nil,
            blockLength: length,
            blockAllocator: kCFAllocatorDefault,
            customBlockSource: nil,
            offsetToData: 0,
            dataLength: length,
            flags: kCMBlockBufferAssureMemoryNowFlag,
            blockBufferOut: &block
        )
        guard status == kCMBlockBufferNoErr, let block else { return nil }
        status = data.withUnsafeBytes { raw -> OSStatus in
            guard let base = raw.baseAddress else { return -1 }
            return CMBlockBufferReplaceDataBytes(
                with: base, blockBuffer: block, offsetIntoDestination: 0, dataLength: length
            )
        }
        guard status == kCMBlockBufferNoErr else { return nil }

        var sample: CMSampleBuffer?
        var sampleSize = length
        status = CMSampleBufferCreateReady(
            allocator: kCFAllocatorDefault,
            dataBuffer: block,
            formatDescription: format,
            sampleCount: 1,
            sampleTimingEntryCount: 0,
            sampleTimingArray: nil,
            sampleSizeEntryCount: 1,
            sampleSizeArray: &sampleSize,
            sampleBufferOut: &sample
        )
        guard status == noErr, let sample else { return nil }

        // Mostrar de inmediato, sin esperar a una marca de tiempo.
        if let attachments = CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: true),
           CFArrayGetCount(attachments) > 0 {
            let dict = unsafeBitCast(CFArrayGetValueAtIndex(attachments, 0), to: CFMutableDictionary.self)
            CFDictionarySetValue(
                dict,
                Unmanaged.passUnretained(kCMSampleAttachmentKey_DisplayImmediately).toOpaque(),
                Unmanaged.passUnretained(kCFBooleanTrue).toOpaque()
            )
        }
        return sample
    }
}
