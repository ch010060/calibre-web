import Foundation
import Vision

// JPEG thumbnails are supplied through stdin. Never write scanned pages to disk.
let input = FileHandle.standardInput.readDataToEndOfFile()
let pages = try JSONDecoder().decode([String: Data].self, from: input)
var result = [String: [[String]]]()
for (page, data) in pages {
    try autoreleasepool {
        let text = VNRecognizeTextRequest()
        text.recognitionLevel = .accurate
        text.recognitionLanguages = ["ja-JP", "en-US", "zh-Hant"]
        text.usesLanguageCorrection = false
        let codes = VNDetectBarcodesRequest()
        codes.symbologies = [.qr]
        try VNImageRequestHandler(data: data, options: [:]).perform([text, codes])
        result[page] = [
            (text.results ?? []).compactMap { $0.topCandidates(1).first?.string },
            (codes.results ?? []).compactMap { $0.payloadStringValue }
        ]
    }
}
FileHandle.standardOutput.write(try JSONEncoder().encode(result))
