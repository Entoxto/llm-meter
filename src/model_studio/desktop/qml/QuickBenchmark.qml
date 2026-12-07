import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "."

StudioCard {
    id: card
    required property var bridge
    required property var host
    readonly property var test: bridge.quickBenchmark || ({})
    readonly property var result: test.result || ({})
    readonly property var config: test.config || ({})
    readonly property bool active: test.status === "running" || test.status === "cancelling"
    visible: !!test.status
    implicitHeight: body.implicitHeight + 24
    color: Theme.panel2

    ColumnLayout {
        id: body
        width: parent.width - 24
        x: 12; y: 12
        spacing: 7

        Text { text: "Быстрый тест"; color: Theme.text; font.pixelSize: 16; font.bold: true }
        Text {
            text: (card.test.model_name || "") + " · " + card.host.contextLabel(card.config.context)
                  + " · " + String(card.config.kv_type || "").toUpperCase()
                  + " · MTP " + (card.config.mtp ? "Draft " + card.config.draft : "выкл.")
            color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.Wrap
        }
        Text {
            text: card.test.phase || ""
            color: card.test.status === "error" ? Theme.red : Theme.text
            Layout.fillWidth: true; wrapMode: Text.Wrap
        }
        ProgressBar { visible: card.active; Layout.fillWidth: true; indeterminate: true }
        Text {
            visible: card.test.status === "completed" && !!card.result.id
            text: card.host.metric(card.result.decode_tps, " ток/с") + " · сценарий "
                  + card.host.metric(card.result.scenario_seconds, " с")
            color: Theme.green; font.pixelSize: 15; font.bold: true
            Layout.fillWidth: true; wrapMode: Text.WordWrap
        }
        StudioButton {
            visible: card.active
            enabled: card.test.status === "running"
            text: "Остановить тест"; iconName: "x"; onClicked: card.bridge.cancel()
        }
        RowLayout {
            visible: !!card.result.id
            StudioButton {
                text: "Открыть замер"; iconName: "chart-bar"
                onClicked: card.host.openModelResults(card.config.model_id, card.result.id)
            }
            StudioButton {
                text: "Подобрать настройки"; iconName: "search"
                onClicked: card.host.openModelResearch(card.config.model_id, "adaptive")
            }
        }
    }
}
