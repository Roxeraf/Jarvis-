// The same form as linux.py. Build: swiftc -O mac.swift -o JarvisBench. It writes what was saved to the given file.
import AppKit

let names = ["Title", "Person", "Place", "Note"]
var saved: [[String: Any]] = []

final class Bench: NSObject, NSApplicationDelegate {
    let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 520, height: 400),
                          styleMask: [.titled, .miniaturizable], backing: .buffered, defer: false)
    let fields = names.map { _ in NSTextField(string: "") }
    let urgent = NSButton(checkboxWithTitle: "Urgent", target: nil, action: nil)
    let status = NSTextField(labelWithString: "Nothing saved yet")

    func applicationDidFinishLaunching(_ note: Notification) {
        let button = NSButton(title: "Save entry", target: self, action: #selector(save))
        var rows: [[NSView]] = []
        for (name, field) in zip(names, fields) {
            field.setAccessibilityLabel(name)
            field.widthAnchor.constraint(equalToConstant: 320).isActive = true
            rows.append([NSTextField(labelWithString: name), field])
        }
        rows += [[NSView(), urgent], [NSView(), button], [NSView(), status]]
        let grid = NSGridView(views: rows)
        grid.rowSpacing = 12
        grid.translatesAutoresizingMaskIntoConstraints = false
        window.title = "JarvisBench"
        window.contentView!.addSubview(grid)
        grid.centerXAnchor.constraint(equalTo: window.contentView!.centerXAnchor).isActive = true
        grid.centerYAnchor.constraint(equalTo: window.contentView!.centerYAnchor).isActive = true
        for (one, other) in zip(fields, fields.dropFirst()) { one.nextKeyView = other }
        fields.last!.nextKeyView = fields.first!
        window.center()
        window.makeKeyAndOrderFront(nil)
        window.makeFirstResponder(fields[0])
    }

    @objc func save() {
        window.makeFirstResponder(nil)
        var row: [String: Any] = ["Urgent": urgent.state == .on]
        for (name, field) in zip(names, fields) { row[name] = field.stringValue; field.stringValue = "" }
        saved.append(row)
        let data = try! JSONSerialization.data(withJSONObject: saved)
        try! data.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
        urgent.state = .off
        status.stringValue = "Saved \(saved.count)"
        window.makeFirstResponder(fields[0])
    }
}

let app = NSApplication.shared
let bench = Bench()
app.setActivationPolicy(.regular)
app.delegate = bench
app.run()
