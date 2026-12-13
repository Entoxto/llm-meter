pragma ComponentBehavior: Bound
import QtQuick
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

    readonly property bool ready: page.ready && preview.supported !== false
    readonly property bool reuse: draft.skip_existing !== false
    readonly property var matches: page.arr(preview, "reusable_contexts")

    component PlanMetric: ColumnLayout {
        required property string label
        required property string value
        property string help: ""
        id: metric
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        Layout.alignment: Qt.AlignTop
        spacing: 1
        RowLayout {
            spacing: 4
            Text { text: metric.label; color: Theme.muted; font.pixelSize: 13 }
            ParameterHelp { visible: !!metric.help; title: metric.label; explanation: metric.help }
        }
        Text {
            text: metric.value; color: Theme.text; font.pixelSize: 18; font.bold: true
            Layout.fillWidth: true; wrapMode: Text.WordWrap
        }
    }

    ColumnLayout {
        id: body
        width: parent.width - 36; x: 18; y: 18; spacing: 12
        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            Repeater {
                model: [{label: "OpenCode", key: "opencode"}, {label: "Чат", key: "chat"},
                        {label: "Длинный документ", key: "documents"}]
                delegate: StudioButton {
                    id: goalButton
                    required property var modelData
                    objectName: "adaptiveGoal_" + modelData.key
                    text: modelData.label
                    checked: card.draft.goal === modelData.key
                    Accessible.role: Accessible.RadioButton
                    Accessible.checked: checked
                    onClicked: if (!checked) card.page.bridge.setResearchOption("goal", modelData.key)
                    background: Rectangle {
                        radius: 6
                        color: goalButton.checked ? Theme.violet2 : goalButton.hovered ? Theme.panel2 : "transparent"
                        border.color: goalButton.visualFocus ? Theme.text : goalButton.checked ? "#947bff" : Theme.border
                    }
                }
            }
        }
        Text {
            text: card.draft.goal === "chat"
                ? "Сравним время до первого слова и скорость ответа. Близкие результаты проверим повторно."
                : card.draft.goal === "documents"
                  ? "Найдём самое большое окно, в котором модель находит факты в начале, середине и конце документа."
                  : (card.draft.config || {}).backend === "llama.cpp"
                    ? "Сравним скорость работы с инструментами и проверим, как модель находит факты в длинной истории."
                    : "Проверим, как быстро модель вызывает инструмент и отвечает после получения результата."
            Layout.fillWidth: true; wrapMode: Text.WordWrap; color: Theme.muted; font.pixelSize: 14
        }
        Rectangle {
            visible: card.ready
            Layout.fillWidth: true; implicitHeight: metrics.implicitHeight + 20
            radius: 6; color: Theme.panel2
            RowLayout {
                id: metrics
                x: 14; y: 10; width: parent.width - 28; spacing: 12
                PlanMetric {
                    objectName: "adaptiveTimeEstimate"
                    label: "Оценка времени"
                    value: card.preview.estimate_max_seconds > 0 ? card.page.estimateRange(card.preview)
                        : card.matches.length ? "По истории" : "Уточняется"
                    help: card.preview.estimate_source || ""
                    Layout.preferredWidth: 210
                }
                PlanMetric {
                    label: card.draft.goal === "chat" ? "Окно чата" : "Первое окно"
                    value: card.page.context(card.preview.window_first_context || card.preview.baseline_context)
                    help: card.preview.window_reason || "Размер контекста при первой проверке."
                    Layout.preferredWidth: 155
                }
                PlanMetric {
                    visible: card.draft.goal !== "chat"
                    label: "Предел поиска"
                    value: card.page.context(card.preview.max_context)
                    help: "Верхняя граница подбора. Объём текста, который модель действительно обработала, появится в результатах."
                    Layout.preferredWidth: 155
                }
            }
        }
        Text {
            text: card.preview.error || card.preview.supported_reason || (card.preview.status === "pending" ? "Оцениваем время подбора…" : "")
            visible: !!text; Layout.fillWidth: true; wrapMode: Text.Wrap; color: card.preview.error ? Theme.red : Theme.muted
        }
        ColumnLayout {
            Layout.fillWidth: true; spacing: 1
            ResearchCheck {
                objectName: "adaptiveReuseCheck"
                text: "Использовать готовые замеры"
                checked: card.reuse
                onClicked: card.page.bridge.setResearchOption("skip_existing", checked)
            }
            Text {
                visible: card.ready
                text: !card.reuse ? "Все выбранные варианты проверим заново."
                    : card.matches.length ? "Совпадения в истории: " + card.matches.map(n => card.page.context(n)).join(", ")
                        + ". Выполним только недостающие проверки."
                    : "Совпадений среди последних замеров нет. Перед запуском сверим весь архив."
                color: card.reuse && card.matches.length ? Theme.green : Theme.muted
                Layout.fillWidth: true; Layout.leftMargin: 31; wrapMode: Text.WordWrap; font.pixelSize: 12
            }
        }
        RowLayout {
            Layout.fillWidth: true
            StudioButton {
                objectName: "startAdaptiveButton"
                text: card.reuse ? "Начать подбор" : "Подобрать заново"
                iconName: "player-play"; primary: true
                enabled: card.ready && !card.page.bridge.busy && (!cap.text || cap.acceptableInput)
                onClicked: card.page.start()
            }
            StudioButton {
                text: card.details ? "Скрыть план" : "План и ограничения"
                subtle: true; onClicked: card.details = !card.details
            }
        }
        ColumnLayout { visible: card.details; Layout.fillWidth: true; spacing: 9
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.border }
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
