import Foundation
import Vision

// JPEG thumbnails are supplied through stdin. Never write scanned pages to disk.
let input = FileHandle.standardInput.readDataToEndOfFile()
let pages = try JSONDecoder().decode([String: Data].self, from: input)
var result = [String: [[String]]]()
var cpuOnly = false
for (page, data) in pages {
    try autoreleasepool {
        let text = VNRecognizeTextRequest()
        text.recognitionLevel = .accurate
        text.recognitionLanguages = ["ja-JP", "en-US", "zh-Hant"]
        text.usesLanguageCorrection = false
        let codes = VNDetectBarcodesRequest()
        codes.symbologies = [.qr]
        let requests: [VNRequest] = [text, codes]
        func recognize() throws {
            if cpuOnly {
                for request in requests {
                    if #available(macOS 14, *) {
                        let devices = try request.supportedComputeStageDevices[.main] ?? []
                        for case let .cpu(cpu) in devices {
                            request.setComputeDevice(.cpu(cpu), for: .main)
                        }
                    } else {
                        request.usesCPUOnly = true
                    }
                }
            }
            try VNImageRequestHandler(data: data, options: [:]).perform(requests)
        }
        do {
            try recognize()
        } catch where !cpuOnly && String(reflecting: error).contains("e5rtError") {
            // Retry only the affected page within the worker's existing deadline.
            cpuOnly = true
            try recognize()
        }
        result[page] = [
            (text.results ?? []).compactMap { $0.topCandidates(1).first?.string },
            (codes.results ?? []).compactMap { $0.payloadStringValue }
        ]
    }
}
FileHandle.standardOutput.write(try JSONEncoder().encode(result))
