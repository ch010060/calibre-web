import Foundation
import Vision

func box(_ rect: CGRect) -> [Double] {
    [rect.midX, 1 - rect.midY, rect.width, rect.height]
}

let options: [CFString: Any] = [
    kCGImageSourceCreateThumbnailFromImageAlways: true,
    kCGImageSourceCreateThumbnailWithTransform: true,
    kCGImageSourceThumbnailMaxPixelSize: 2400
]

do {
    let input = FileHandle.standardInput.readDataToEndOfFile()
    let paths = try JSONDecoder().decode([String: String].self, from: input)
    var rows = [String: [String: [[Double]]]]()
    for (digest, path) in paths {
        try autoreleasepool {
            let url = URL(fileURLWithPath: path)
            guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
                  CGImageSourceGetStatus(source) == .statusComplete,
                  let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary),
                  min(image.width, image.height) >= 32 else { return }

            let saliency = VNGenerateAttentionBasedSaliencyImageRequest()
            let faces = VNDetectFaceRectanglesRequest()
            let text = VNRecognizeTextRequest()
            text.recognitionLevel = .fast
            text.usesLanguageCorrection = false
            try VNImageRequestHandler(cgImage: image).perform([saliency, faces, text])
            rows[digest] = [
                "faces": faces.results?.map { box($0.boundingBox) } ?? [],
                "rects": saliency.results?.first?.salientObjects?.map { box($0.boundingBox) } ?? [],
                "text": text.results?.map { box($0.boundingBox) } ?? []
            ]
        }
    }
    FileHandle.standardOutput.write(try JSONEncoder().encode(rows))
} catch {
    let error = error as NSError
    fputs("\(error.domain) (\(error.code))\n", stderr)
    exit(1)
}
