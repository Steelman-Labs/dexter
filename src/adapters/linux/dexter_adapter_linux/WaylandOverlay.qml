import QtQuick
import org.kde.layershell 1.0 as Shell

Overlay {
    required property var offsets
    Shell.Window.scope: "dexter-feedback"
    Shell.Window.layer: Shell.Window.LayerOverlay
    Shell.Window.anchors: Shell.Window.AnchorTop | Shell.Window.AnchorLeft
    Shell.Window.margins: offsets
    Shell.Window.exclusionZone: -1
    Shell.Window.keyboardInteractivity: Shell.Window.KeyboardInteractivityNone
    Shell.Window.activateOnShow: false
}
