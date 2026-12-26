// vf-sysaudio — writes what this Mac is playing to stdout as 16 kHz mono 16-bit PCM.
//
// VoiceFlow runs it while it takes notes of a call, to hear the other people. It uses Core Audio
// "taps" (macOS 14.2+), so there is no screen recording and no virtual sound card. macOS asks once
// for "System Audio Recording". It stops when VoiceFlow closes its stdin, so it can never be left
// running on its own.
//
//   vf-sysaudio              stream to stdout until stdin closes
//   vf-sysaudio --check 3    listen for 3 seconds, then print JSON {"frames":…,"peak":…}
import AVFoundation
import CoreAudio
import Foundation

func say(_ text: String) { FileHandle.standardError.write((text + "\n").data(using: .utf8)!) }
func fail(_ text: String, _ status: OSStatus = 0) -> Never {
    say("ERROR \(text)" + (status == 0 ? "" : " (\(status))"))
    exit(1)
}

struct Problem: Error { let text: String; let status: OSStatus }
func check(_ status: OSStatus, _ text: String) throws { if status != noErr { throw Problem(text: text, status: status) } }

func address(_ selector: AudioObjectPropertySelector) -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress(mSelector: selector, mScope: kAudioObjectPropertyScopeGlobal,
                               mElement: kAudioObjectPropertyElementMain)
}

@available(macOS 14.2, *)
final class Tap {
    private var tap = AudioObjectID(kAudioObjectUnknown)
    private var device = AudioObjectID(kAudioObjectUnknown)
    private var proc: AudioDeviceIOProcID?
    private let queue = DispatchQueue(label: "vf.tap", qos: .userInitiated)
    private let target = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000, channels: 1, interleaved: true)!
    private let onSamples: (UnsafePointer<Int16>, Int) -> Void

    init(_ onSamples: @escaping (UnsafePointer<Int16>, Int) -> Void) { self.onSamples = onSamples }

    func start() throws {
        let description = CATapDescription(monoGlobalTapButExcludeProcesses: [])
        description.uuid = UUID()
        description.name = "VoiceFlow notes"
        description.isPrivate = true
        description.muteBehavior = .unmuted
        try check(AudioHardwareCreateProcessTap(description, &tap), "couldn't listen to the system audio")

        var format = AudioStreamBasicDescription()
        var size = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
        var where_ = address(kAudioTapPropertyFormat)
        try check(AudioObjectGetPropertyData(tap, &where_, 0, nil, &size, &format), "couldn't read the audio format")

        // A device made only of the tap: independent of which speakers or headphones are in use.
        let settings: [String: Any] = [
            kAudioAggregateDeviceNameKey: "VoiceFlow notes",
            kAudioAggregateDeviceUIDKey: "app.voiceflow.notes." + UUID().uuidString,
            kAudioAggregateDeviceIsPrivateKey: true,
            kAudioAggregateDeviceIsStackedKey: false,
            kAudioAggregateDeviceTapAutoStartKey: true,
            kAudioAggregateDeviceSubDeviceListKey: [] as [Any],
            kAudioAggregateDeviceTapListKey: [
                [kAudioSubTapUIDKey: description.uuid.uuidString, kAudioSubTapDriftCompensationKey: true] as [String: Any],
            ],
        ]
        try check(AudioHardwareCreateAggregateDevice(settings as CFDictionary, &device), "couldn't create the audio input")

        let rate = format.mSampleRate > 0 ? format.mSampleRate : 48000
        let source = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: rate, channels: 1, interleaved: false)!
        guard let converter = AVAudioConverter(from: source, to: target) else {
            throw Problem(text: "couldn't convert the audio", status: 0)
        }
        try check(AudioDeviceCreateIOProcIDWithBlock(&proc, device, queue) { [weak self] _, input, _, _, _ in
            self?.handle(input, source, converter)
        }, "couldn't read the audio")
        try check(AudioDeviceStart(device, proc), "couldn't start listening")
    }

    private func handle(_ input: UnsafePointer<AudioBufferList>, _ source: AVAudioFormat, _ converter: AVAudioConverter) {
        let list = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: input))
        guard let last = list.last, let raw = last.mData, last.mNumberChannels > 0 else { return }
        let channels = Int(last.mNumberChannels)
        let frames = Int(last.mDataByteSize) / MemoryLayout<Float32>.size / channels
        guard frames > 0, let mono = AVAudioPCMBuffer(pcmFormat: source, frameCapacity: AVAudioFrameCount(frames)) else { return }
        mono.frameLength = AVAudioFrameCount(frames)
        let from = raw.assumingMemoryBound(to: Float32.self), to = mono.floatChannelData![0]
        for i in 0..<frames {
            var sum: Float32 = 0
            for c in 0..<channels { sum += from[i * channels + c] }
            to[i] = sum / Float32(channels)
        }
        let room = AVAudioFrameCount(Double(frames) * 16000 / source.sampleRate) + 64
        guard let out = AVAudioPCMBuffer(pcmFormat: target, frameCapacity: room) else { return }
        var given = false
        var error: NSError?
        converter.convert(to: out, error: &error) { _, status in
            if given { status.pointee = .noDataNow; return nil }
            given = true
            status.pointee = .haveData
            return mono
        }
        if out.frameLength > 0 { onSamples(out.int16ChannelData![0], Int(out.frameLength)) }
    }

    func stop() {
        if let proc { AudioDeviceStop(device, proc); AudioDeviceDestroyIOProcID(device, proc) }
        if device != kAudioObjectUnknown { AudioHardwareDestroyAggregateDevice(device) }
        if tap != kAudioObjectUnknown { AudioHardwareDestroyProcessTap(tap) }
        proc = nil
        device = AudioObjectID(kAudioObjectUnknown)
        tap = AudioObjectID(kAudioObjectUnknown)
    }
}

@available(macOS 14.2, *)
func listen(for seconds: Double) {
    var frames = 0, peak = 0
    let tap = Tap { samples, count in
        frames += count
        for i in 0..<count { peak = max(peak, abs(Int(samples[i]))) }
    }
    do { try tap.start() } catch let p as Problem { fail(p.text, p.status) } catch { fail("\(error)") }
    Thread.sleep(forTimeInterval: seconds)
    tap.stop()
    print("{\"frames\": \(frames), \"peak\": \(peak)}")
}

@available(macOS 14.2, *)
func stream() {
    let tap = Tap { samples, count in
        var left = count * 2
        var at = UnsafeRawPointer(samples)
        while left > 0 {
            let n = write(1, at, left)
            if n <= 0 { exit(0) }  // VoiceFlow is gone
            left -= n
            at += n
        }
    }
    do { try tap.start() } catch let p as Problem { fail(p.text, p.status) } catch { fail("\(error)") }
    say("READY")
    var byte: UInt8 = 0
    while read(0, &byte, 1) > 0 {}  // until VoiceFlow closes the pipe
    tap.stop()
}

signal(SIGPIPE, SIG_IGN)
if #available(macOS 14.2, *) {
    let arguments = CommandLine.arguments
    if let at = arguments.firstIndex(of: "--check") {
        listen(for: Double(arguments.dropFirst(at + 1).first ?? "3") ?? 3)
    } else {
        stream()
    }
} else {
    fail("needs macOS 14.2 or newer")
}
