import QtQuick
import QtQuick.Window

Window {
    id: indicator
    property bool ring: false
    property var notices: []
    title: "Dexter feedback"
    visible: false
    color: "transparent"
    flags: Qt.ToolTip | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
           | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus | Qt.BypassWindowManagerHint
    width: ring ? 42 : 424
    height: ring ? 42 : Math.max(1, notices.length * 48 - 5)

    Rectangle {
        visible: indicator.ring
        anchors.fill: parent
        anchors.margins: 1
        color: "transparent"
        radius: width / 2
        border.color: "#8012263c"
        border.width: 4
        Rectangle {
            anchors.fill: parent
            anchors.margins: 1
            color: "transparent"
            radius: width / 2
            border.color: "#eb56d7ff"
            border.width: 2
        }
    }

    Column {
        visible: !indicator.ring
        width: parent.width
        spacing: 5

        Repeater {
            model: indicator.notices

            Rectangle {
                id: card
                required property var modelData
                readonly property color accent: modelData.vla ? "#d6bbff" : "#7de4ff"
                width: indicator.width
                height: 43
                radius: 11
                color: "#eb111c2c"
                border.color: "#39577592"

                Rectangle {
                    id: source
                    anchors.left: parent.left
                    anchors.leftMargin: 11
                    anchors.verticalCenter: parent.verticalCenter
                    width: 58
                    height: 23
                    radius: 6
                    color: card.modelData.vla ? "#3a3057" : "#17394c"

                    Text {
                        anchors.centerIn: parent
                        text: card.modelData.vla ? "VLA" : "DIRECT"
                        color: card.accent
                        font.pixelSize: 11
                        font.letterSpacing: 0.6
                        font.weight: Font.Bold
                    }
                }

                Text {
                    id: verb
                    anchors.left: source.right
                    anchors.leftMargin: 11
                    anchors.verticalCenter: parent.verticalCenter
                    text: card.modelData.title
                    textFormat: Text.PlainText
                    color: "#f6f9ff"
                    font.pixelSize: 14
                    font.weight: Font.DemiBold
                }

                Text {
                    anchors.left: verb.right
                    anchors.leftMargin: 9
                    anchors.right: parent.right
                    anchors.rightMargin: 12
                    anchors.verticalCenter: parent.verticalCenter
                    text: card.modelData.detail
                    textFormat: Text.PlainText
                    elide: Text.ElideRight
                    color: "#d1deef"
                    font.pixelSize: 14
                }
            }
        }
    }
}
