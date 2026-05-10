import SwiftUI

#if os(macOS)
import AppKit

struct WindowVisibilityConformer: NSViewRepresentable {
    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeNSView(context: Context) -> NSView {
        let view = NSView(frame: .zero)
        // Delay so macOS window-state restoration finishes before we snap.
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) {
            guard let window = view.window else { return }
            context.coordinator.attach(to: window)
            context.coordinator.fit()
        }
        return view
    }

    func updateNSView(_ nsView: NSView, context: Context) {
        // IMPORTANT: never call fit() here.
        // setFrame() during a layout pass creates a constraint-update loop:
        //   updateNSView → fit() → setFrame() → layout invalidation → updateNSView → …
        // All position corrections are driven exclusively by the notification
        // observers registered in the Coordinator.
        DispatchQueue.main.async {
            guard let window = nsView.window else { return }
            if context.coordinator.window !== window {
                context.coordinator.attach(to: window)
            }
        }
    }

    // MARK: - Coordinator

    final class Coordinator {
        private(set) var window: NSWindow?
        private var observers: [NSObjectProtocol] = []
        /// Re-entrancy guard: prevents a setFrame() call from triggering fit() again.
        private var isAdjusting = false

        func attach(to newWindow: NSWindow) {
            guard window !== newWindow else { return }
            observers.forEach { NotificationCenter.default.removeObserver($0) }
            observers.removeAll()
            window = newWindow

            let nc = NotificationCenter.default
            observers = [
                // Re-fit when the dock moves or a display is added/removed.
                nc.addObserver(
                    forName: NSApplication.didChangeScreenParametersNotification,
                    object: nil,
                    queue: .main
                ) { [weak self] _ in self?.fit() },

                // Re-fit when the window comes to front (⌘Tab, click, app-activate).
                nc.addObserver(
                    forName: NSWindow.didBecomeMainNotification,
                    object: newWindow,
                    queue: .main
                ) { [weak self] _ in self?.fit() },

                // Re-fit after the user finishes dragging the window.
                // NOTE: didResizeNotification is intentionally omitted – it fires
                // during SwiftUI layout passes and would re-trigger the loop.
                nc.addObserver(
                    forName: NSWindow.didMoveNotification,
                    object: newWindow,
                    queue: .main
                ) { [weak self] _ in self?.fit() },
            ]
        }

        /// Constrain the window to the visible screen area (excludes dock + menu bar).
        func fit() {
            guard !isAdjusting else { return }
            guard let window,
                  let visible = window.screen?.visibleFrame ?? NSScreen.main?.visibleFrame
            else { return }

            let margin: CGFloat = 12
            let minimum = NSSize(width: 980, height: 620)
            window.minSize = minimum

            var frame = window.frame

            // Clamp size to what fits on-screen.
            let maxWidth = max(minimum.width, visible.width - margin * 2)
            let maxHeight = max(minimum.height, visible.height - margin * 2)
            frame.size.width = min(frame.size.width, maxWidth)
            frame.size.height = min(frame.size.height, maxHeight)

            // Clamp origin so the entire window stays inside the visible frame.
            let minX = visible.minX + margin
            let maxX = max(minX, visible.maxX - frame.size.width - margin)
            let minY = visible.minY + margin
            let maxY = max(minY, visible.maxY - frame.size.height - margin)

            frame.origin.x = min(max(frame.origin.x, minX), maxX)
            frame.origin.y = min(max(frame.origin.y, minY), maxY)

            if frame != window.frame {
                isAdjusting = true
                window.setFrame(frame, display: true, animate: false)
                isAdjusting = false
            }
        }

        deinit {
            observers.forEach { NotificationCenter.default.removeObserver($0) }
        }
    }
}

#else
struct WindowVisibilityConformer: View {
    var body: some View { EmptyView() }
}
#endif
