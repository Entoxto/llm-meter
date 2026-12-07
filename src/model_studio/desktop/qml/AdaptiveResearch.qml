import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "."

StudioCard {
    id: card
    required property var page
    readonly property var draft: page.draft
    readonly property var preview: page.preview
    property bool details: false
    implicitHeight: body.implicitHeight + 36
    Layout.fillWidth: true

    ColumnLayout {
        id: body
        width: parent.width - 36; x: 18; y: 18; spacing: 14
        Text {
            text: card.draft.goal === "chat" ? "Скорость ответа в чате" : card.draft.goal === "documents"
                ? "Чтение длинного документа" : "Подбор для работы в OpenCode"
            font.pixelSize: 20; font.bold: true; color: Theme.text
        }
        Text {
            text: card.draft.goal === "chat"
                ? "Студия измерит задержку до первого ответа и время ответа целиком. Если результаты близки, повторит сравнение."
                : card.draft.goal === "documents"
                  ? "Студия найдёт самое большое окно, которое открывает среда, и проверит поиск фактов в начале, середине и конце длинного документа."
                  : "Студия подберёт один профиль для OpenCode."
                    + ((card.draft.config || {}).backend === "llama.cpp" ? " Проверит, сколько ждать начала вызова инструмента на растущей истории и начала ответа после инструмента." : " В этой среде доступна проверка на короткой истории.")
            Layout.fillWidth: true; wrapMode: Text.Wrap; color: Theme.text
        }
        Text {
            visible: card.draft.goal !== "chat" && (card.draft.config || {}).backend === "llama.cpp" && card.preview.supported !== false
            text: "Большие входы обрабатываются дольше. Проверка длинной истории входит в общий ориентир по времени."
            Layout.fillWidth: true; wrapMode: Text.WordWrap; color: Theme.muted
        }
        Text {
            visible: card.draft.goal === "opencode" && card.page.ready && card.preview.supported !== false
            text: card.preview.window_reason
                || "Стартовое окно: " + card.page.context(card.preview.window_first_context || card.preview.baseline_context) + "."
            Layout.fillWidth: true; wrapMode: Text.WordWrap; color: Theme.text
        }
        RowLayout {
            visible: card.page.ready && card.preview.supported !== false
            Text {
                objectName: "adaptiveTimeEstimate"
                text: card.preview.estimate_max_seconds > 0 ? "Ориентир по времени · " + card.page.estimateRange(card.preview)
                    : "Время уточнится при запуске"
                font.pixelSize: 15; font.bold: true; color: Theme.text
            }
            ParameterHelp { title: "Оценка времени"; explanation: card.preview.estimate_source || "Оценка уточняется по мере выполнения проверок." }
        }
        Text {
            text: card.preview.error || card.preview.supported_reason || (card.preview.status === "pending" ? "Оцениваем время подбора…" : "")
            visible: !!text; Layout.fillWidth: true; wrapMode: Text.Wrap; color: card.preview.error ? Theme.red : Theme.muted
        }
        RowLayout { spacing: 8; Layout.fillWidth: true
            StudioButton { objectName: "startAdaptiveButton"; text: "Начать подбор"; iconName: "player-play"; primary: true
                enabled: card.page.ready && card.preview.supported !== false && !card.page.bridge.busy && (!cap.text || cap.acceptableInput)
                onClicked: card.page.start() }
            StudioButton { text: card.details ? "Свернуть" : "План и другие сценарии"; subtle: true; onClicked: card.details = !card.details }
        }
        ColumnLayout { visible: card.details; Layout.fillWidth: true; spacing: 9
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.border }
            RowLayout {
                Text { text: "Сценарий"; color: Theme.text }
                ComboBox {
                    objectName: "adaptiveGoalSelect"; Accessible.name: "Сценарий подбора"
                    model: [{text: "Работа в OpenCode", key: "opencode"}, {text: "Только чат", key: "chat"},
                            {text: "Только длинный документ", key: "documents"}]
                    textRole: "text"; valueRole: "key"
                    currentIndex: card.draft.goal === "chat" ? 1 : card.draft.goal === "documents" ? 2 : 0
                    onActivated: card.page.bridge.setResearchOption("goal", currentValue)
                }
            }
            Text {
                visible: card.page.ready
                text: card.draft.goal === "chat" ? "Стартовое окно " + card.page.context(card.preview.baseline_context)
                    : card.draft.goal === "opencode" ? "Предел поиска: " + card.page.context(card.preview.max_context)
                        + (card.preview.window_slow_bound_context > 0 ? " · по истории медленное окно " + card.page.context(card.preview.window_slow_bound_context) : "")
                    : "Открываемые окна: от " + card.page.context(card.preview.baseline_context) + " до " + card.page.context(card.preview.max_context)
                Layout.fillWidth: true; wrapMode: Text.WordWrap; color: Theme.muted
            }
            Text {
                visible: card.draft.goal === "opencode" && card.page.ready && card.preview.window_policy === "opencode_history_boundary_v1"
                text: "При близкой скорости проверяем большее окно. Если оно заметно медленнее или не проходит проверку, ищем меньшее."
                Layout.fillWidth: true; wrapMode: Text.WordWrap; color: Theme.muted
            }
            Text {
                visible: card.draft.goal === "opencode" && card.page.arr(card.preview, "history_probe_targets").length > 0
                text: "Целевые объёмы истории: " + card.page.arr(card.preview, "history_probe_targets").map(n => card.page.context(n)).join(", ")
                    + (card.preview.first_useful_limit_seconds > 0
                        ? ". На проверке истории начало вызова должно уложиться в " + card.page.durationLabel(card.preview.first_useful_limit_seconds) + "." : "")
                Layout.fillWidth: true; wrapMode: Text.WordWrap; color: Theme.muted
            }
            RowLayout {
                Text { text: "Предел окна, токенов"; color: Theme.text }
                StudioField { id: cap; placeholderText: "Авто"; Layout.preferredWidth: 124
                    text: card.draft.max_context || ""; selectByMouse: true
                    Accessible.name: "Предел окна в токенах"
                    validator: IntValidator { bottom: 1; top: 2147483647 }
                    onEditingFinished: if (!text || acceptableInput) card.page.bridge.setResearchOption("max_context", text ? Number(text) : null) }
                ParameterHelp { title: "Предел окна"; explanation: "Остановить поиск на указанном числе токенов. Студия учитывает возможности модели и показывает, сколько текста фактически было проверено." }
            }
            Repeater { model: card.preview.stages || []
                delegate: Text { required property var modelData; Layout.fillWidth: true; wrapMode: Text.Wrap
                    text: modelData.title + " · " + modelData.reason; color: Theme.muted; font.pixelSize: 13 }
            }
        }
    }
}
