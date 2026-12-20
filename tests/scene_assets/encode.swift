// Encodes raw BGRA frames from stdin into an H.264 QuickTime movie (no ffmpeg on this Mac).
// Usage: encode OUT.mov WIDTH HEIGHT FPS < frames
// Each frame on stdin: a little-endian UInt32 repeat count, then WIDTH*HEIGHT*4 bytes of BGRA.
import AVFoundation
import Foundation

let args = CommandLine.arguments
let out = URL(fileURLWithPath: args[1])
let w = Int(args[2])!, h = Int(args[3])!, fps = Int32(args[4])!
try? FileManager.default.removeItem(at: out)
let writer = try! AVAssetWriter(outputURL: out, fileType: .mov)
let input = AVAssetWriterInput(mediaType: .video, outputSettings: [
    AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: w, AVVideoHeightKey: h,
    AVVideoCompressionPropertiesKey: [AVVideoAverageBitRateKey: 3_000_000, AVVideoMaxKeyFrameIntervalKey: Int(fps)],
])
let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: [
    kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA,
    kCVPixelBufferWidthKey as String: w, kCVPixelBufferHeightKey as String: h,
])
writer.add(input)
writer.startWriting()
writer.startSession(atSourceTime: .zero)

let stdin = FileHandle.standardInput
func read(_ n: Int) -> Data? {
    var d = Data()
    while d.count < n {
        let chunk = stdin.readData(ofLength: n - d.count)
        if chunk.isEmpty { return nil }
        d.append(chunk)
    }
    return d
}

var frame: Int64 = 0
while let head = read(4), let pixels = read(w * h * 4) {
    let repeats = head.withUnsafeBytes { $0.load(as: UInt32.self) }
    var pb: CVPixelBuffer?
    CVPixelBufferPoolCreatePixelBuffer(nil, adaptor.pixelBufferPool!, &pb)
    let buf = pb!
    CVPixelBufferLockBaseAddress(buf, [])
    let base = CVPixelBufferGetBaseAddress(buf)!, stride = CVPixelBufferGetBytesPerRow(buf)
    pixels.withUnsafeBytes { src in
        for y in 0..<h { memcpy(base + y * stride, src.baseAddress! + y * w * 4, w * 4) }
    }
    CVPixelBufferUnlockBaseAddress(buf, [])
    for _ in 0..<repeats {
        while !input.isReadyForMoreMediaData { usleep(1000) }
        adaptor.append(buf, withPresentationTime: CMTime(value: frame, timescale: fps))
        frame += 1
    }
}
input.markAsFinished()
let done = DispatchSemaphore(value: 0)
writer.finishWriting { done.signal() }
done.wait()
if writer.status != .completed { print("failed: \(String(describing: writer.error))"); exit(1) }
print("wrote \(frame) frames to \(out.path)")
