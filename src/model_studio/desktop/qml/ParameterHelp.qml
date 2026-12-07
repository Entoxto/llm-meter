import QtQuick
import QtQuick.Controls

ToolButton {
    id: control
    property string title
    property string explanation
    property bool pinned: false
    implicitWidth: 26
    implicitHeight: 26
    text: "?"
    hoverEnabled: true
    focusPolicy: Qt.StrongFocus
    Accessible.name: "Справка · " + title
    Accessible.description: explanation
    onClicked: pinned = !pinned
    onActiveFocusChanged: if (!activeFocus) pinned = false
    Keys.onEscapePressed: { pinned = false; focus = false }
    background: Rectangle {
        anchors.centerIn: parent
        width: 19; height: 19; radius: 10
        color: control.hovered || control.visualFocus ? Theme.violet2 : Theme.panel
        border.color: control.visualFocus ? Theme.text : Theme.faint
    }
    contentItem: Text {
        text: "?"; color: Theme.text; font.bold: true; font.pixelSize: 12
        horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter
    }
    ToolTip {
        visible: control.visible && (control.pinned || control.hovered || control.visualFocus)
        delay: control.pinned ? 0 : 300
        width: 296
        text: control.explanation
    }
}
