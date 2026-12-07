import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "."

Dialog {
    id: dialog
    objectName: "deepSessionDialog"
    required property var page
    property string winnerId: ""
    property var saved: ({})
    property bool canStart: false
    property bool showAll: false
    property bool followRun: false
    readonly property var warmShort: sample(depths[0], "warm")
    readonly property var warmLong: sample(depths[1], "warm")
    readonly property var coldLong: sample(depths[1], "cold")
    readonly property var current: page.bridge.deepSession || ({})
    readonly property var live: followRun && current.winner_result_id === winnerId ? current : ({})
    readonly property bool starting: live.status === "checking" || live.status === "awaiting_confirmation"
    readonly property bool running: live.status === "running"
    readonly property var evidence: live.status === "completed" ? live : saved
    readonly property var measurements: evidence.measurements || []
    readonly property bool hasEvidence: measurements.length > 0
    readonly property var factCheck: evidence.fact_check || ({})
    readonly property bool hasFacts: evidence.has_fact_check === true || factCheck.required > 0
    readonly property bool needsFacts: hasEvidence && !hasFacts
    readonly property bool canRun: canStart && (!hasEvidence || needsFacts)
    readonly property var depths: [evidence.base_depth, evidence.deep_depth].filter((depth, index, list) => depth > 0 && list.indexOf(depth) === index)
    title: "Длинная сессия OpenCode"
    modal: true
    closePolicy: Popup.CloseOnEscape
    anchors.centerIn: parent
    width: Math.min(780, page.width - 30)
    height: Math.min(page.height - 30, body.implicitHeight + 112)
    padding: 14

    function show(resultId, details, supported) {
        winnerId = resultId || ""
        saved = details || ({})
        canStart = supported
        followRun = !saved.result_id || (current.winner_result_id === winnerId
            && ["checking", "awaiting_confirmation", "running"].includes(current.status))
        showAll = false
        open()
        Qt.callLater(() => { contentViewport.contentItem.contentY = 0 })
    }

    function sample(depth, phase) {
        return measurements.find(row => row.tag === phase + "-" + depth) || ({})
    }

    component MeasurementRow: RowLayout {
        id: metric
        required property string label
        required property string shortValue
        required property string longValue
        property bool heading: false
        Layout.fillWidth: true; spacing: 10

        Text {
            text: metric.label; color: metric.heading ? Theme.text : Theme.muted
            font.pixelSize: 13; font.bold: metric.heading
            Layout.fillWidth: true; Layout.preferredWidth: 3; Layout.minimumWidth: 0
            wrapMode: Text.WordWrap
        }
        Text {
            text: metric.shortValue || "—"; color: Theme.text; font.bold: true
            font.pixelSize: metric.heading ? 16 : 13
            Layout.fillWidth: true; Layout.preferredWidth: 2; Layout.minimumWidth: 0
            wrapMode: Text.WordWrap
        }
        Text {
            text: metric.longValue || "—"; color: Theme.text; font.bold: true
            font.pixelSize: metric.heading ? 16 : 13
            Layout.fillWidth: true; Layout.preferredWidth: 2; Layout.minimumWidth: 0
            wrapMode: Text.WordWrap
        }
    }

    component SessionComparison: ColumnLayout {
        id: step
        required property var ui
        required property var shortRow
        required property var longRow
        required property string heading
        visible: !!shortRow.tag || !!longRow.tag
        Layout.fillWidth: true; spacing: 5

        Text { text: step.heading; color: Theme.text; font.bold: true; font.pixelSize: 14 }
        Repeater {
            model: [
                {label: "До видимого ответа", key: "first_visible_s", format: "seconds"},
                {label: "Первый токен", key: "first_token_s", format: "seconds"},
                {label: "Обработка входа", key: "prompt_s", format: "seconds"},
                {label: "Весь запрос", key: "wall_s", format: "seconds"},
                {label: "Генерация", key: "decode_tps", format: "speed"},
                {label: "Повторно из кэша", key: "cached", format: "tokens"},
                {label: "Заново обработано", key: "processed", format: "tokens"},
                {label: "Весь вход", key: "input", format: "tokens"},
                {label: "Сгенерировано", key: "generated", format: "tokens"}
            ]
            delegate: MeasurementRow {
                id: measurement
                required property var modelData
                label: modelData.label
                shortValue: step.ui[modelData.format](step.shortRow[modelData.key])
                longValue: step.ui[modelData.format](step.longRow[modelData.key])
            }
        }
    }

    function isMeasurement(value) {
        return typeof value === "number" && Number.isFinite(value) && value >= 0
    }
    function seconds(value) {
        return isMeasurement(value) ? page.fmt(value, 2) + " с" : ""
    }
    function speed(value) {
        return isMeasurement(value) ? page.fmt(value, 1) + " ток/с" : ""
    }
    function tokens(value) {
        if (!isMeasurement(value)) return ""
        const ending = value % 10, tens = value % 100
        const word = tens >= 11 && tens <= 14 ? "токенов" : ending === 1 ? "токен" : ending >= 2 && ending <= 4 ? "токена" : "токенов"
        return page.fmt(value, 0) + " " + word
    }
    function decodeComparison(shortRate, longRate, shortDepth, longDepth) {
        if (!isMeasurement(shortRate) || !isMeasurement(longRate) || shortRate <= 0 || !longDepth)
            return "Для сравнения скорости нужны оба замера."
        const change = Math.round(Math.abs(longRate / shortRate - 1) * 100)
        const depthLabel = page.context(longDepth)
        if (!change) return "На " + depthLabel + " скорость генерации практически такая же, как на " + page.context(shortDepth) + "."
        return "На " + depthLabel + " ответ генерировался на " + change + "% "
            + (longRate < shortRate ? "медленнее." : "быстрее.")
    }

    function factHeadline() {
        const check = factCheck
        const hasCount = typeof check.found === "number" && check.required > 0
        if (!hasCount) return "Результат проверки фактов отсутствует."
        const count = check.found + "/" + check.required
        if (check.visible_answer === false) return "Нет видимого ответа · " + count
        if (check.found === check.required) return "Найдены все факты · " + count
        if (check.found > 0) return "Факты найдены частично · " + count
        return "Факты не найдены · " + count
    }
    function factPositions() {
        const positions = factCheck.positions || ({})
        const locations = [[positions.start, "в начале"], [positions.middle, "в середине"], [positions.end, "в конце"]]
        const found = locations.filter(part => part[0] === true).map(part => part[1])
        const missing = locations.filter(part => part[0] === false).map(part => part[1])
        return [found.length ? "Найдено " + found.join(", ") + "." : "",
            missing.length ? "Пропущено " + missing.join(", ") + "." : ""].filter(Boolean).join(" ")
    }

    background: Rectangle { color: Theme.panel; border.color: Theme.border; radius: 8 }

    contentItem: ScrollView {
        id: contentViewport
        clip: true
        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
        contentWidth: dialog.width - 32

        ColumnLayout {
            id: body
            width: dialog.width - 32
            spacing: 12

            Text {
                visible: !dialog.hasEvidence
                text: "Сравним время ответа и скорость генерации после короткой и длинной истории. Затем попросим модель найти три факта в длинной истории: в начале, середине и конце."
                color: Theme.text; Layout.fillWidth: true; wrapMode: Text.WordWrap
            }
            Text {
                visible: !dialog.hasEvidence && dialog.canRun
                text: "Заложите несколько минут. Больше всего времени занимает обработка длинной истории в первый раз."
                color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap
            }
            ColumnLayout {
                visible: dialog.starting || dialog.running
                Layout.fillWidth: true; spacing: 6
                Text {
                    objectName: "deepSessionProgressLabel"
                    text: dialog.live.message || (dialog.starting ? "Проверяем сохранённые замеры…" : "Длинная сессия выполняется…")
                    color: Theme.text; Layout.fillWidth: true; wrapMode: Text.WordWrap
                }
                ProgressBar { visible: dialog.live.status !== "awaiting_confirmation"; indeterminate: true; Layout.fillWidth: true }
            }
            Text {
                visible: dialog.live.status === "error" || dialog.live.status === "cancelled"
                text: dialog.live.message || (dialog.live.status === "error" ? "Не удалось выполнить проверку." : "Проверка остановлена.")
                color: dialog.live.status === "error" ? Theme.red : Theme.muted
                Layout.fillWidth: true; wrapMode: Text.WordWrap
            }
            ColumnLayout {
                visible: dialog.hasEvidence
                Layout.fillWidth: true; spacing: 8

                Text {
                    objectName: "deepSessionComparisonHeadline"
                    text: dialog.decodeComparison(dialog.warmShort.decode_tps, dialog.warmLong.decode_tps, dialog.depths[0], dialog.depths[1])
                    color: Theme.text; font.pixelSize: 20; font.bold: true
                    Layout.fillWidth: true; wrapMode: Text.WordWrap
                }
                Text {
                    text: "Одинаковый запрос после загрузки истории"
                    color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap
                }
                MeasurementRow {
                    heading: true
                    label: "Объём истории"
                    shortValue: dialog.depths.length ? dialog.page.context(dialog.depths[0]) : ""
                    longValue: dialog.depths.length > 1 ? dialog.page.context(dialog.depths[1]) : ""
                }
                Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.border }
                MeasurementRow {
                    label: "Генерация"
                    shortValue: dialog.speed(dialog.warmShort.decode_tps)
                    longValue: dialog.speed(dialog.warmLong.decode_tps)
                }
                MeasurementRow {
                    label: "До первого текста"
                    shortValue: dialog.seconds(dialog.warmShort.first_visible_s)
                    longValue: dialog.seconds(dialog.warmLong.first_visible_s)
                }
                Text {
                    text: {
                        const setup = dialog.coldLong.prompt_s
                        const processed = dialog.warmLong.processed
                        return [dialog.isMeasurement(setup) ? "Подготовка " + dialog.page.context(dialog.depths[1]) + " заняла "
                            + dialog.page.durationLabel(setup) + "." : "",
                            dialog.isMeasurement(processed) ? "На следующем шаге заново обработано " + dialog.tokens(processed) + " входа." : ""]
                            .filter(Boolean).join(" ")
                    }
                    visible: !!text; color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap
                }
                Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.border }
                ColumnLayout {
                    visible: dialog.hasFacts
                    Layout.fillWidth: true; spacing: 5
                    Text {
                        text: "Факты в длинной истории" + (dialog.factCheck.depth > 0 ? " · " + dialog.page.context(dialog.factCheck.depth) : "")
                        color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap
                    }
                    Text {
                        objectName: "deepSessionFactHeadline"
                        text: dialog.factHeadline()
                        color: dialog.factCheck.visible_answer === true && dialog.factCheck.found === dialog.factCheck.required
                            ? Theme.green : Theme.text
                        font.pixelSize: 16; font.bold: true; Layout.fillWidth: true; wrapMode: Text.WordWrap
                    }
                    Text {
                        visible: !!text && dialog.factCheck.visible_answer !== false
                        text: dialog.factPositions()
                        color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap
                    }
                }
                Text {
                    objectName: "legacyDeepSessionNotice"
                    visible: dialog.needsFacts
                    text: "Сохранённый замер проверяет только скорость. Новый прогон также проверит три факта в длинной истории и займёт несколько минут."
                    color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap
                }
                StudioButton {
                    objectName: "showAllDeepSessionMetricsButton"
                    text: dialog.showAll ? "Скрыть все показатели" : "Все показатели"
                    subtle: true; onClicked: dialog.showAll = !dialog.showAll
                }
            }
            Text {
                visible: dialog.hasEvidence && dialog.showAll && !!dialog.evidence.created_at
                text: "Сохранённый замер · " + dialog.page.displayDate(dialog.evidence.created_at)
                color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap
            }
            StudioCard {
                visible: dialog.hasEvidence && dialog.showAll
                Layout.fillWidth: true
                implicitHeight: measuredComparison.implicitHeight + 20
                ColumnLayout {
                    id: measuredComparison
                    x: 10; y: 10; width: parent.width - 20; spacing: 8

                    MeasurementRow {
                        heading: true
                        label: "Объём истории"
                        shortValue: dialog.depths.length ? dialog.page.context(dialog.depths[0]) : ""
                        longValue: dialog.depths.length > 1 ? dialog.page.context(dialog.depths[1]) : ""
                    }
                    Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.border }
                    SessionComparison {
                        ui: dialog; heading: "Первый проход"
                        shortRow: dialog.sample(dialog.depths[0], "cold")
                        longRow: dialog.sample(dialog.depths[1], "cold")
                    }
                    Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.border }
                    SessionComparison {
                        ui: dialog; heading: "Следующий шаг"
                        shortRow: dialog.sample(dialog.depths[0], "warm")
                        longRow: dialog.sample(dialog.depths[1], "warm")
                    }
                    ColumnLayout {
                        visible: dialog.hasFacts
                        Layout.fillWidth: true; spacing: 5
                        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.border }
                        Text { text: "Проверка фактов"; color: Theme.text; font.bold: true }
                        Text {
                            text: {
                                const check = dialog.factCheck
                                return [dialog.isMeasurement(check.input) ? "Весь вход: " + dialog.tokens(check.input) : "",
                                    dialog.isMeasurement(check.cached) ? "Из кэша: " + dialog.tokens(check.cached) : "",
                                    dialog.isMeasurement(check.processed) ? "Обработано: " + dialog.tokens(check.processed) : "",
                                    dialog.isMeasurement(check.wall_s) ? "Время запроса: " + dialog.seconds(check.wall_s) : ""]
                                    .filter(Boolean).join(" · ")
                            }
                            color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap
                        }
                    }
                }
            }
        }
    }

    footer: RowLayout {
        spacing: 8
        Item { Layout.fillWidth: true }
        StudioButton {
            objectName: "cancelDeepSessionButton"
            visible: dialog.running
            text: "Остановить"; danger: true; iconName: "x"
            onClicked: dialog.page.bridge.cancel()
        }
        StudioButton {
            text: dialog.hasEvidence ? "Готово" : "Закрыть"
            onClicked: dialog.close()
        }
        StudioButton {
            objectName: "startDeepSessionButton"
            visible: dialog.canRun && !dialog.starting && !dialog.running
            enabled: !dialog.page.bridge.busy
            text: dialog.needsFacts ? "Проверить факты" : "Начать проверку"
            iconName: "player-play"; primary: true
            onClicked: {
                dialog.followRun = true
                dialog.page.bridge.checkDeepSession(dialog.winnerId)
            }
        }
        Item { Layout.preferredWidth: 12 }
    }
}
