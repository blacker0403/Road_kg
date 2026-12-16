// macOS local extraction. Keep page numbers, including pages without recognised text.
import AppKit
import PDFKit
import Vision

struct Page: Encodable {
    let number: Int
    let text: String
    let ocr: Bool
}

func readImage(_ image: NSImage?) -> String {
    guard let pixels = image?.cgImage(forProposedRect: nil, context: nil, hints: nil) else { return "" }
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["zh-Hans", "en-US"]
    try? VNImageRequestHandler(cgImage: pixels).perform([request])
    return request.results?.compactMap { $0.topCandidates(1).first?.string }.joined(separator: "\n") ?? ""
}

let url = URL(fileURLWithPath: CommandLine.arguments[1])
var pages: [Page] = []
if url.pathExtension.lowercased() == "pdf" {
    guard let doc = PDFDocument(url: url), !doc.isLocked else { exit(1) }
    for index in 0..<doc.pageCount {
        autoreleasepool {
            guard let page = doc.page(at: index) else { return }
            let text = (page.string ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let body = text.isEmpty ? readImage(page.thumbnail(of: NSSize(width: 1800, height: 2400), for: .mediaBox)) : text
            pages.append(Page(number: index + 1, text: body, ocr: text.isEmpty))
        }
    }
} else {
    guard let image = NSImage(contentsOf: url) else { exit(1) }
    pages.append(Page(number: 1, text: readImage(image), ocr: true))
}
FileHandle.standardOutput.write(try JSONEncoder().encode(pages))
