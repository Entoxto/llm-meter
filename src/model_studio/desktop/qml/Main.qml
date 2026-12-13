import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "."

ApplicationWindow {
    id: root
    width: Math.min(1280, Screen.desktopAvailableWidth - 48); height: Math.min(820, Screen.desktopAvailableHeight - 64)
    minimumWidth: 1000; minimumHeight: 640
    visible: true
    title: "Модельная студия"
    color: Theme.bg
    palette.window: Theme.bg
    palette.windowText: Theme.text
    palette.base: Theme.panel2
    palette.text: Theme.text
    palette.button: Theme.panel2
    palette.buttonText: Theme.text
    palette.highlight: Theme.violet
    palette.highlightedText: Theme.text
    property var bridge: studio
    property int currentPage: bridge.page || 0
    property bool closePrepared: false
    property string lastNotice: ""
    property string noticeText: ""
    property bool noticeVisible: false
    function val(obj, key, fallback) { let x=obj && obj[key]; return x === undefined || x === null || x === "" ? fallback : x }
    function fmt(x, suffix) { return x === undefined || x === null || x === "" ? "Нет данных" : String(x) + (suffix || "") }
    function contextLabel(x) { let n=Number(x); return x===undefined || x===null || x==="" ? "Нет данных" : Number.isFinite(n) && n>=1024 ? (n%1024===0 ? n/1024 : Math.round(n/1000))+"K" : String(x) }
    function running() { return val(bridge.session,"status","") === "ready" }
    readonly property bool quickTestActive: ["running","cancelling"].includes(bridge.quickBenchmark.status)
    function statusText() {
        if (quickTestActive) return "Идёт быстрый тест"
        if (bridge.busy && val(bridge.research,"status","")==="running") return "Занята исследованием"
        let s=val(bridge.session,"status","stopped")
        if (bridge.busy && s==="ready") return "Занята операцией"
        return ({ready:"Работает", starting:"Запускается", stopping:"Останавливается", failed:"Ошибка запуска", disconnected:"Нет соединения", context_changed:"Контекст изменён", model_unloaded:"Модель выгружена", stopped:"Сервер остановлен"})[s] || "Состояние неизвестно"
    }
    function statusColor() { let s=val(bridge.session,"status","stopped"); return s==="ready" ? Theme.green : ["failed","disconnected"].indexOf(s)>=0 ? Theme.red : Theme.muted }
    readonly property bool modalDialogOpen: renameDialog.visible || errorDialog.visible || closeDialog.visible || operationDialog.visible || unloadDialog.visible
    readonly property alias stopModelAction: stopModel
    Action {
        id: stopModel
        text: "Остановить"
        enabled: root.running()
        onTriggered: {
            unloadDialog.sessionId = root.bridge.session.session_id || ""
            unloadDialog.model = root.val(root.bridge.session, "model_name", "Текущая модель")
            unloadDialog.open()
        }
    }
    function modelName() { return val(bridge.session,"model_name",val(bridge.selectedModel,"name","Модель не выбрана")) }
    function contextText() { return contextLabel(val(bridge.session,"context",null)) }
    readonly property var launchableModels: (bridge.models || []).filter(model => model.available && model.testable !== false)
    function scenarioTime(seconds) {
        return typeof seconds === "number" ? seconds.toLocaleString(Qt.locale("ru_RU"), "f", 3) + " с" : "—"
    }
    function openModelResearch(modelId, mode) {
        researchPage.openResearch(modelId, mode || "adaptive")
        navigate(3)
    }
    function metric(value, unit) {
        if (unit === " с" && value > 0 && value < 0.1)
            return Math.max(1, Math.round(value * 1000)) + " мс"
        return typeof value === "number" && Number.isFinite(value)
                ? value.toLocaleString(Qt.locale("ru_RU"), "f", 1) + unit : "—"
    }
    function editModelName(model) {
        if (!model || !model.id) return
        renameDialog.modelId = model.id
        renameDialog.originalName = model.filename || model.tag || String(model.path || "").split(/[\\/]/).pop() || model.name
        modelNameField.text = model.alias || model.name
        renameDialog.open()
    }
    function openModelResults(modelId, resultId, decisionJobId) {
        bridge.selectHistoryModel(modelId, decisionJobId || "model")
        researchPage.resultDetails = false
        researchPage.showResults(resultId)
        navigate(3)
    }
    function navigate(n) { bridge.page=n; currentPage=n }
    onCurrentPageChanged: if (bridge.page !== currentPage) bridge.page = currentPage

    ColumnLayout {
        anchors.fill: parent; spacing: 0
        Rectangle {
            Layout.fillWidth: true; Layout.preferredHeight: 44; color: Theme.panel
            border.color: Theme.border; border.width: 1
            Row { anchors.verticalCenter: parent.verticalCenter; anchors.left: parent.left; anchors.leftMargin: 26; spacing: 16
                Rectangle { width: 23; height: 23; radius: 3; color: Theme.violet
                    Text { anchors.centerIn: parent; text: "М"; font.bold: true; font.pixelSize: 17; color: Theme.text }
                }
                Text { anchors.verticalCenter: parent.verticalCenter; text: "Модельная студия"; color: Theme.text; font.pixelSize: 17; font.family: "Segoe UI" }
            }
        }
        RowLayout {
            Layout.fillWidth: true; Layout.fillHeight: true; spacing: 0
            Rectangle {
                Layout.preferredWidth: 184; Layout.fillHeight: true; color: Theme.panel
                border.color: Theme.border; border.width: 1
                Column { anchors.fill: parent; anchors.margins: 10; anchors.topMargin: 19; spacing: 7
                    Repeater {
                        model: [
                            { label:"Запуск", icon:"player-play" }, { label:"Чат", icon:"message" },
                            { label:"Модели", icon:"cube" }, { label:"Подбор и тесты", icon:"chart-bar" },
                            { label:"Настройки", icon:"settings" }
                        ]
                        delegate: Button {
                            id: navButton
                            required property var modelData
                            required property int index
                            width: 163; height: 43
                            text: modelData.label
                            leftPadding: 16
                            hoverEnabled: true
                            focusPolicy: Qt.StrongFocus
                            onClicked: root.navigate(index)
                            Keys.onReturnPressed: click()
                            Keys.onEnterPressed: click()
                            background: Rectangle {
                                radius: 6
                                border.width: navButton.visualFocus ? 2 : 0
                                border.color: Theme.text
                                color: currentPage===index ? "#202648" : navButton.hovered ? "#1d2a3a" : "transparent"
                                Rectangle { width: 3; height: parent.height; anchors.left: parent.left; radius: 2; visible: currentPage===index; color: "#a578ff" }
                            }
                            contentItem: Row { spacing: 16
                                StudioIcon { anchors.verticalCenter: parent.verticalCenter; name: navButton.modelData.icon; width: 21; height: 21 }
                                Text { anchors.verticalCenter: parent.verticalCenter; text: navButton.modelData.label; color: Theme.text; font.pixelSize: 14; font.family: "Segoe UI" }
                            }
                        }
                    }
                }
            }
            StackLayout {
                Layout.fillWidth: true; Layout.fillHeight: true
                currentIndex: root.currentPage
                LaunchPage { bridge: root.bridge; host: root }
                ChatPage { bridge: root.bridge; host: root }
                ModelsPage { bridge: root.bridge; host: root }
                ResearchPage { id: researchPage; bridge: root.bridge; host: root }
                SettingsPage { bridge: root.bridge; host: root }
            }
        }
        Rectangle {
            Layout.fillWidth: true; Layout.preferredHeight: 32; color: Theme.panel
            border.color: Theme.border; border.width: 1
            RowLayout { anchors.fill: parent; anchors.leftMargin: 24; anchors.rightMargin: 24; spacing: 9
                Rectangle { width: 10; height: 10; radius: 5; color: root.statusColor() }
                Text { text: root.running() ? root.modelName() : root.statusText(); color: Theme.text; font.pixelSize: 12; Layout.maximumWidth: root.width * 0.24; elide: Text.ElideRight; textFormat: Text.PlainText }
                Text { text: root.quickTestActive ? root.bridge.quickBenchmark.phase : root.bridge.research.status==="running" ? root.val(root.bridge.research,"detail",root.bridge.research.phase) : root.bridge.busy ? root.statusText() : root.running() ? "Работает" : ""; color: root.statusColor(); font.pixelSize: 12; Layout.maximumWidth: root.width * 0.32; elide: Text.ElideRight }
                StudioButton { objectName: "stopModelInStatusBar"; visible: root.running(); action: stopModel; danger: true; buttonHeight: 26; font.pixelSize: 12
                    Accessible.description: "Остановить сессию и выгрузить модель из памяти" }
                Text { visible: root.running(); text: "Окно " + root.contextText(); color: Theme.muted; font.pixelSize: 12 }
                Item { Layout.fillWidth: true }
                Text { text: "Текущая сессия"; color: Theme.muted; font.pixelSize: 12 }
                StudioIcon { name: "info-circle"; width: 14; height: 14 }
            }
        }
    }
    Dialog {
        id: unloadDialog; objectName: "unloadModelDialog"; title: "Остановить модель?"; modal: true
        property string sessionId
        property string model
        anchors.centerIn: parent; width: 400
        onAccepted: {
            if (root.running() && (root.bridge.session.session_id || "") === sessionId)
                root.bridge.unloadModel(true)
        }
        contentItem: ColumnLayout {
            Text { text: unloadDialog.model; textFormat: Text.PlainText; color: Theme.text; font.bold: true; Layout.fillWidth: true; wrapMode: Text.WrapAnywhere }
            Text { text: "Студия выгрузит модель из памяти. Текущий запрос прервётся."; color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap }
            RowLayout { Layout.alignment: Qt.AlignRight
                StudioButton { text: "Отмена"; onClicked: unloadDialog.reject() }
                StudioButton { objectName: "confirmStopModel"; text: "Остановить модель"; danger: true; onClicked: unloadDialog.accept() }
            }
        }
        background: Rectangle { color: Theme.panel2; border.color: Theme.border; radius: 6 }
    }
    Dialog {
        id: renameDialog; objectName: "renameModelDialog"; title: "Имя модели в Студии"; modal: true
        anchors.centerIn: parent; width: 460
        property string modelId
        property string originalName
        onOpened: { modelNameField.forceActiveFocus(); modelNameField.selectAll() }
        onAccepted: root.bridge.renameModel(modelId, modelNameField.text.trim() === originalName ? "" : modelNameField.text)
        contentItem: ColumnLayout {
            spacing: 10
            Text { text: "Название в библиотеке, чате и результатах"; color: Theme.text; Layout.fillWidth: true }
            StudioField { id: modelNameField; objectName: "modelNameField"; Layout.fillWidth: true; maximumLength: 120
                Accessible.name: "Название модели"; placeholderText: renameDialog.originalName; onAccepted: renameDialog.accept() }
            Text { text: "Исходное имя · " + renameDialog.originalName; color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WrapAnywhere }
            StudioButton { text: "Вернуть исходное имя"; subtle: true; onClicked: { modelNameField.text = ""; modelNameField.forceActiveFocus() } }
            RowLayout { Layout.fillWidth: true; Item { Layout.fillWidth: true }
                StudioButton { text: "Отмена"; onClicked: renameDialog.reject() }
                StudioButton { text: "Сохранить"; primary: true; onClicked: renameDialog.accept() }
            }
        }
        background: Rectangle { color: Theme.panel2; border.color: Theme.border; radius: 6 }
    }
    Dialog {
        id: errorDialog; modal: true; title: "Ошибка"; standardButtons: Dialog.Ok
        anchors.centerIn: parent; width: Math.min(540, root.width-80)
        onAccepted: bridge.clearError()
        contentItem: Text { text: bridge.error || ""; color: Theme.text; wrapMode: Text.WordWrap; font.pixelSize: 13 }
        background: Rectangle { color: Theme.panel2; border.color: Theme.border; radius: 6 }
        onVisibleChanged: if (!visible && bridge.error) bridge.clearError()
    }
    Rectangle {
        z: 50; visible: root.noticeVisible
        anchors.horizontalCenter: parent.horizontalCenter; anchors.bottom: parent.bottom; anchors.bottomMargin: 56
        width: Math.min(660,root.width-80); height: noticeLabel.implicitHeight+27; radius: 6
        color: Theme.panel2; border.color: Theme.violet
        Text { id: noticeLabel; anchors.fill: parent; anchors.margins: 10; text: root.noticeText; color: Theme.text; font.pixelSize: 13; wrapMode: Text.WordWrap }
        MouseArea { anchors.fill: parent; onClicked: root.noticeVisible=false }
    }
    Timer { id: toastTimer; interval: 5000; repeat: false; onTriggered: root.noticeVisible=false }
    Dialog {
        id: closeDialog; modal: true; title: "Завершить работу?"; standardButtons: Dialog.Yes | Dialog.Cancel
        anchors.centerIn: parent; width: 352
        onAccepted: { if (root.bridge.requestClose(true)) { root.closePrepared=true; root.close() } }
        contentItem: Text { text: "Активная сессия или задание будет остановлено."; color: Theme.text; wrapMode: Text.WordWrap }
        background: Rectangle { color: Theme.panel2; border.color: Theme.border; radius: 6 }
    }
    Dialog {
        id: operationDialog; property string message: ""; modal: true; title: "Подтвердите действие"; standardButtons: Dialog.Yes | Dialog.Cancel
        anchors.centerIn: parent; width: 376
        onAccepted: root.bridge.confirmOperation(true)
        onRejected: root.bridge.confirmOperation(false)
        contentItem: Text { text: operationDialog.message; color: Theme.text; wrapMode: Text.WordWrap; font.pixelSize: 14 }
        background: Rectangle { color: Theme.panel2; border.color: Theme.border; radius: 6 }
    }
    onClosing: function(close) {
        if (closePrepared) { close.accepted=true; return }
        close.accepted=false
        if (bridge.needsCloseConfirmation) closeDialog.open()
        else if (bridge.requestClose(false)) { closePrepared=true; root.close() }
    }
    Connections { target: bridge; function onChanged() { if (root.bridge.error && !errorDialog.visible) errorDialog.open(); if (root.currentPage!==root.bridge.page) root.currentPage=root.bridge.page; if (root.bridge.notice && root.bridge.notice!==root.lastNotice) { root.lastNotice=root.bridge.notice; root.noticeText=root.bridge.notice; root.noticeVisible=true; toastTimer.restart() } } }
    Connections { target: bridge; function onConfirmationRequested(message) { operationDialog.message=message; operationDialog.open() } }
    Connections { target: bridge; function onCloseReady() { root.closePrepared=true; root.close() } }
    Component.onCompleted: { if (bridge.notice) { lastNotice=bridge.notice; noticeText=bridge.notice; noticeVisible=true; toastTimer.start() } }
}
