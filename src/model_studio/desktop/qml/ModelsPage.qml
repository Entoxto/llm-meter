import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "."

Item {
    id: page
    objectName: "modelsPage"
    property var bridge
    property var host
    property string query: ""
    property string filter: "Все"
    readonly property bool compact: width < 980
    readonly property bool catalogPending: bridge.catalogStatus === "loading" || bridge.catalogStatus === "refreshing"
    readonly property bool showingPreview: !bridge.models.length && (catalogPending || bridge.catalogStatus === "error")
    readonly property var catalogRows: showingPreview ? (bridge.catalogPreview || []) : bridge.models
    readonly property var listedModels: catalogRows.filter(function(model) {
        if (model.backend === "gguf" && !model.parts) {
            let shard = String(model.path || "").match(/-(\d{5})-of-\d{5}\.gguf$/i)
            if (shard && Number(shard[1]) > 1) return false
        }
        if (!model.available && !model.metadata_error && (bridge.models || []).some(other =>
                other.id !== model.id && other.path === model.path && !!other.metadata_error)) return false
        if (!model.available && model.metadata_error && !model.fingerprint && (bridge.models || []).some(other =>
                other.available && other.id !== model.id && other.path === model.path)) return false
        if ((page.filter === "Вспомогательные") !== (model.testable === false)) return false
        if (page.showingPreview && (page.filter === "Установлены" || page.filter === "Архив")) return false
        if (page.filter === "Установлены" && !model.available) return false
        if (page.filter === "Архив" && model.available) return false
        return [model.name, model.filename, model.tag].some(label => String(label || "").toLowerCase().includes(page.query))
    })
    readonly property bool selectionVisible: listedModels.some(model => model.id === bridge.selectedModel.id)
    function v(o,k,d) { let x=o && o[k]; return x===undefined || x===null || x==="" ? d : x }
    function contextLabel(x) { let n=Number(x); return x===undefined || x===null || x==="" ? "Нет данных" : Number.isFinite(n) && n>=1024 ? (n%1024===0 ? n/1024 : Math.round(n/1000))+"K" : String(x) }
    property bool filesOpen: false
    readonly property string modelId: v(bridge.selectedModel, "id", "")
    onModelIdChanged: {
        filesOpen = false
        if (detailScroll.contentItem) detailScroll.contentItem.contentY = 0
    }
    function modelSummary(row) {
        const kind = {gguf: "GGUF", ollama: "Ollama", "llama.cpp": "llama.cpp"}[row.backend] || row.backend || ""
        const size = row.size_bytes > 0 ? (row.size_bytes / 1073741824).toLocaleString(Qt.locale("ru_RU"), "f", 1) + " ГиБ" : ""
        return [kind, size, row.quantization || ""].filter(Boolean).join("  ·  ")
    }
    function runtimeEntries() { let a=[{id:"__default__",name:"Обычный llama.cpp"}], p=v(bridge.settings,"runtime_profiles",{}); for (let id of Object.keys(p)) a.push({id:id,name:v(p[id],"name",id)}); return a }
    ColumnLayout { anchors.fill: parent; anchors.margins: Theme.pagePadding; spacing: 12
        RowLayout { Layout.fillWidth: true
            Text { Layout.fillWidth: true; text: "Модели"; color: Theme.text; font.pixelSize: 28; font.bold: true }
            StudioButton { text: "Обновить"; iconName: "refresh"; enabled: !page.catalogPending; onClicked: bridge.refresh() }
            StudioButton { text: "Добавить…"; iconName: "plus"; onClicked: addMenu.open()
                Menu { id: addMenu; y: parent.height
                    MenuItem { text: "Скопировать в библиотеку…"; enabled: !bridge.libraryProgress.active; onTriggered: bridge.importModel("") }
                    MenuItem { text: "Подключить файл на месте…"; onTriggered: bridge.addModelFile() }
                    MenuItem { text: "Подключить папку на месте…"; onTriggered: bridge.addModelFolder() }
                }
            }
            StudioButton { text: "Скачать…"; iconName: "download"; primary: true; enabled: !page.v(bridge.libraryProgress,"active",false); onClicked: downloadDialog.open() }
        }
        Text {
            visible: page.catalogPending || bridge.catalogStatus === "error"
            text: bridge.catalogStatus === "error" ? "Не удалось проверить библиотеку."
                : page.showingPreview ? "Проверяем модели из сохранённого списка…" : "Обновляем список моделей…"
            color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap
        }
        RowLayout { Layout.fillWidth: true
            StudioIcon { name: "folder"; Layout.preferredWidth: 17; Layout.preferredHeight: 17 }
            Text { text: bridge.settings.library_root || "Выберите папку для новых моделей GGUF"; color: Theme.muted; Layout.fillWidth: true; elide: Text.ElideMiddle }
            StudioButton { text: bridge.settings.library_root ? "Изменить папку…" : "Выбрать папку…"; subtle: true; enabled: !bridge.libraryProgress.active; onClicked: bridge.chooseLibraryFolder() }
        }
        RowLayout { Layout.fillWidth: true; visible: !!page.v(bridge.libraryProgress,"label","")
            Text { Layout.fillWidth: true; elide: Text.ElideRight; text: page.v(bridge.libraryProgress,"label",""); color: Theme.text }
            Text { visible: page.v(bridge.libraryProgress,"active",false); color: Theme.muted
                text: Math.floor(page.v(bridge.libraryProgress,"done",0)/1048576) + (page.v(bridge.libraryProgress,"total",0) ? " / " + Math.ceil(bridge.libraryProgress.total/1048576) : "") + " МиБ" }
            ProgressBar { Layout.preferredWidth: 140; visible: page.v(bridge.libraryProgress,"active",false); indeterminate: !page.v(bridge.libraryProgress,"total",0); from: 0; to: Math.max(1,page.v(bridge.libraryProgress,"total",0)); value: page.v(bridge.libraryProgress,"done",0) }
            StudioButton { text: "Прервать"; visible: page.v(bridge.libraryProgress,"cancelable",false); onClicked: bridge.cancelLibraryTransfer() }
        }
        GridLayout { Layout.fillWidth: true; columns: page.compact ? 1 : 2; rowSpacing: 6
            StudioField { id: searchField; Layout.fillWidth: true; Layout.maximumWidth: 336; placeholderText: "Поиск моделей…"; onTextChanged: page.query=text.toLowerCase() }
            RowLayout { Layout.alignment: page.compact ? Qt.AlignLeft : Qt.AlignRight; spacing: 8
                Repeater { model: ["Установлены","Все","Архив","Вспомогательные"]
                    StudioButton { required property string modelData; text: modelData; primary: page.filter===modelData; onClicked: page.filter=modelData }
                }
            }
        }
        RowLayout { Layout.fillHeight: true; Layout.fillWidth: true; spacing: 12
            ColumnLayout { Layout.preferredWidth: page.compact ? 200 : Math.min(340,page.width*0.34); Layout.maximumWidth: page.compact ? 200 : 356; Layout.fillHeight: true; spacing: 6
                Text { text: (page.filter==="Вспомогательные" ? "Дополнительных файлов: " : "Моделей: ") + page.listedModels.length; color: Theme.text; font.pixelSize: 14; font.bold: true }
                ListView { Layout.fillWidth: true; Layout.fillHeight: true; clip: true; model: page.listedModels; spacing: 6
                    delegate: StudioCard { required property var modelData; width: ListView.view.width; height: page.compact ? 76 : 64
                        activeFocusOnTab: true
                        Accessible.role: Accessible.Button
                        Accessible.name: modelData.name
                        function choose() { if (!page.showingPreview) page.bridge.selectModel(modelData.id) }
                        Accessible.onPressAction: choose()
                        Keys.onReturnPressed: choose()
                        Keys.onEnterPressed: choose()
                        Keys.onSpacePressed: choose()
                        property bool installed: !!page.v(modelData,"available",false)
                        color: page.v(bridge.selectedModel,"id","")===page.v(modelData,"id","") ? "#202648" : Theme.panel
                        border.color: activeFocus ? Theme.text : page.v(bridge.selectedModel,"id","")===page.v(modelData,"id","") ? Theme.violet : Theme.border
                        RowLayout { anchors.fill: parent; anchors.margins: 12; spacing: 11
                            StudioIcon { name: "cube"; Layout.preferredWidth: 22; Layout.preferredHeight: 22 }
                            ColumnLayout { Layout.fillWidth: true; spacing: 4
                                Text { text: page.v(modelData,"name","Модель"); color: Theme.text; font.pixelSize: 15; font.bold: true; elide: Text.ElideRight; wrapMode: Text.Wrap; maximumLineCount: 2; Layout.fillWidth: true }
                                Text { text: page.modelSummary(modelData); color: Theme.muted; font.pixelSize: 12; elide: Text.ElideRight; Layout.fillWidth: true }
                            }
                            Text { text: page.showingPreview ? "…" : installed ? "●" : "○"; color: installed ? Theme.green : Theme.faint; font.pixelSize: 15 }
                        }
                        MouseArea { anchors.fill: parent; onClicked: parent.choose() }
                    }
                }
            }
            Rectangle { Layout.preferredWidth: 1; Layout.fillHeight: true; color: Theme.border }
            ColumnLayout { visible: !page.selectionVisible; Layout.fillWidth: true; Layout.fillHeight: true
                Item { Layout.fillHeight: true }
                Text { Layout.alignment: Qt.AlignHCenter; color: Theme.text; text: page.showingPreview ? page.catalogPending ? "Проверяем библиотеку…" : "Проверка не завершена"
                    : page.listedModels.length ? "Выберите модель в списке" : "Модели не найдены" }
                StudioButton { visible: !page.listedModels.length && (searchField.text.length || page.filter !== "Все"); Layout.alignment: Qt.AlignHCenter
                    text: "Сбросить поиск"; onClicked: { searchField.clear(); page.filter = "Все" }
                }
                Item { Layout.fillHeight: true }
            }
            ScrollView { id: detailScroll; visible: page.selectionVisible; Layout.fillWidth: true; Layout.fillHeight: true; clip: true
                ColumnLayout { width: detailScroll.availableWidth - 12; spacing: 10
                    RowLayout { Layout.fillWidth: true
                        StudioCard { Layout.preferredWidth: 64; Layout.preferredHeight: 64; StudioIcon { anchors.centerIn: parent; name: "cube"; width: 32; height: 32 } }
                        ColumnLayout { Layout.fillWidth: true; spacing: 5
                            Text { text: page.v(bridge.selectedModel,"name","Выберите модель"); color: Theme.text; font.pixelSize: 22; font.bold: true; elide: Text.ElideRight; Layout.fillWidth: true }
                            Text { text: page.v(bridge.selectedModel,"available",false) ? page.v(bridge.selectedModel,"testable",true) ? "●  Установлена" : "●  Вспомогательный файл" : "○  Не установлена"; color: page.v(bridge.selectedModel,"available",false) ? Theme.green : Theme.muted; font.pixelSize: 13 }
                            Text { visible: page.v(bridge.selectedModel,"backend","")==="ollama" && bridge.settings.ollama_available === false
                                text: "Сервер Ollama недоступен"; color: Theme.muted; font.pixelSize: 13 }
                            Text { text: page.modelSummary(bridge.selectedModel); color: Theme.muted; font.pixelSize: 13 }
                        }
                        StudioButton { objectName: "renameModelButton"; text: "Переименовать"; subtle: true; enabled: !!page.v(bridge.selectedModel,"id",""); onClicked: host.editModelName(bridge.selectedModel) }
                    }
                    Flow { Layout.fillWidth: true; spacing: 8
                        StudioButton { text: "Перейти к запуску"; iconName: "player-play"; primary: true; enabled: !!page.v(bridge.selectedModel,"available",false) && page.v(bridge.selectedModel,"testable",true); onClicked: host.navigate(0) }
                        StudioButton { text: "Подобрать настройки"; iconName: "search"; enabled: !!page.v(bridge.selectedModel,"available",false) && page.v(bridge.selectedModel,"testable",true); onClicked: host.openModelResearch(bridge.selectedModel.id) }
                    }
                    RowLayout { Layout.fillWidth: true
                        visible: page.v(bridge.session,"status","")==="starting" &&
                                 page.v(page.v(bridge.session,"config",{}),"model_id","")===page.v(bridge.selectedModel,"id","")
                        Text { text: "Модель загружается"; color: Theme.text }
                        ProgressBar { Layout.fillWidth: true; indeterminate: parent.visible }
                    }
                    Text { visible: !!page.v(bridge.selectedModel,"metadata_error","")
                        text: page.v(bridge.selectedModel,"metadata_error",""); Layout.fillWidth: true; wrapMode: Text.WordWrap; color: Theme.muted }
                    Rectangle { Layout.fillWidth: true; Layout.preferredHeight: 1; color: Theme.border }
                    Text { text: "Возможности"; color: Theme.text; font.pixelSize: 17; font.bold: true }
                    GridLayout {
                        Layout.fillWidth: true; columns: detailScroll.width < 460 ? 1 : 2; columnSpacing: 8; rowSpacing: 6
                        Repeater {
                            model: ["MTP", "Рассуждения", "Вызов инструментов", "Изображения"]
                            delegate: StudioCard {
                                id: capability
                                required property int index
                                required property string modelData
                                readonly property bool supported: (bridge.selectedModel.capabilities || []).includes(["mtp", "reasoning", "tools", "vision"][index])
                                readonly property bool projector: index === 3 && bridge.selectedModel.backend === "gguf" && bridge.selectedModel.testable !== false
                                readonly property bool toolPass: index === 2 && !!bridge.selectedToolsVerified
                                Layout.fillWidth: true; implicitHeight: capBody.implicitHeight + 16
                                RowLayout {
                                    id: capBody; x: 10; y: 8; width: parent.width - 20; spacing: 7
                                    ColumnLayout {
                                        Layout.fillWidth: true; spacing: 2
                                        Text { text: capability.modelData; color: Theme.text; font.pixelSize: 13; font.bold: true }
                                        Text {
                                            objectName: "modelCapability" + capability.index
                                            text: capability.toolPass ? "Проверено в тесте OpenCode" : capability.projector
                                                ? (bridge.selectedModel.mmproj_available ? "Модуль выбран" : bridge.selectedModel.mmproj_path ? "Файл модуля недоступен" : "Модуль не выбран")
                                                : capability.supported ? "Поддерживается движком" : "Нет подтверждения"
                                            color: capability.toolPass ? Theme.green : Theme.muted
                                            Layout.fillWidth: true; wrapMode: Text.WordWrap; font.pixelSize: 12
                                        }
                                    }
                                    ToolButton {
                                        visible: capability.projector
                                        Accessible.name: "Выбрать модуль изображений"
                                        ToolTip.visible: hovered || visualFocus; ToolTip.text: Accessible.name
                                        contentItem: StudioIcon { name: "folder"; width: 18; height: 18 }
                                        onClicked: bridge.chooseProjector()
                                    }
                                }
                            }
                        }
                    }
                    RowLayout { Layout.fillWidth: true
                        Text { text: "Рекомендации"; color: Theme.text; font.pixelSize: 17; font.bold: true; Layout.fillWidth: true }
                        StudioButton { text: "Открыть результаты"; subtle: true; onClicked: host.openModelResults(bridge.selectedModel.id) }
                    }
                    Repeater {
                        model: (bridge.goalProfiles || []).concat(bridge.recommendations || []).filter(function(row, index, list) {
                            return row.available && list.findIndex(other => other.available && other.result_id === row.result_id) === index
                        })
                        delegate: Text {
                            required property var modelData
                            text: modelData.title + " · " + page.contextLabel(modelData.context) + " · " + host.metric(modelData.decode_tps, " ток/с")
                            color: Theme.text; Layout.fillWidth: true; wrapMode: Text.Wrap
                        }
                    }
                    Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.border }
                    StudioButton {
                        objectName: "modelFilesButton"; text: page.filesOpen ? "Скрыть сведения о файлах" : "Файлы и настройки движка"
                        subtle: true; iconName: "folder"; onClicked: page.filesOpen = !page.filesOpen
                    }
                    ColumnLayout {
                        visible: page.filesOpen; Layout.fillWidth: true; spacing: 8
                    Text { text: "Имя файла или тег · " + page.v(bridge.selectedModel,"tag",page.v(bridge.selectedModel,"filename",page.v(bridge.selectedModel,"path","—"))); color: Theme.muted; font.pixelSize: 12; Layout.fillWidth: true; elide: Text.ElideMiddle }
                    Text { visible: !!bridge.selectedModel.path; text: bridge.selectedModel.path || ""; Layout.fillWidth: true; wrapMode: Text.WrapAnywhere; color: Theme.muted }
                    Text { visible: page.v(bridge.selectedModel,"backend","")==="gguf" && page.v(bridge.selectedModel,"available",false)
                        text: (page.v(bridge.settings,"library_files",[]).includes(page.v(bridge.selectedModel,"path","")) ? "В библиотеке · " : "Подключена на месте · ") +
                              (page.v(bridge.selectedModel,"identity_verified",false) ? "веса проверены" : "веса ожидают проверки"); color: Theme.muted }
                    Text { visible: page.v(bridge.selectedModel,"part_count",1)>1
                        text: "Частей GGUF: " + page.v(bridge.selectedModel,"part_count",1); color: Theme.muted; font.pixelSize: 13 }
                    RowLayout { visible: page.v(bridge.selectedModel,"backend","")==="gguf" && Object.keys(page.v(bridge.settings,"runtime_profiles",{})).length>0; Layout.fillWidth: true; spacing: 10
                        Text { text: "Движок"; color: Theme.text; font.pixelSize: 13 }
                        SearchSelect { Layout.fillWidth: true; entries: page.runtimeEntries(); selectedId: page.v(bridge.selectedModel,"runtime_profile_id",page.v(page.v(bridge.settings,"model_profiles",{}),page.v(bridge.selectedModel,"path",""),"__default__")); placeholder: "Обычный llama.cpp"; iconName: "settings"; onSelected: (id) => bridge.assignRuntime(id==="__default__" ? "" : id) }
                    }
                    Rectangle { Layout.fillWidth: true; Layout.preferredHeight: 1; color: Theme.border }
                    Flow { Layout.fillWidth: true; spacing: 6
                        StudioButton { text: "Проверить комплект"; iconName: "refresh"; enabled: page.v(bridge.selectedModel,"available",false) && page.v(bridge.selectedModel,"backend","")==="gguf"; onClicked: bridge.verifyModel(page.v(bridge.selectedModel,"id","")) }
                        StudioButton { text: "Копировать в библиотеку…"; enabled: !page.v(bridge.libraryProgress,"active",false) && page.v(bridge.selectedModel,"available",false) && page.v(bridge.selectedModel,"testable",true) && page.v(bridge.selectedModel,"backend","")==="gguf"; onClicked: bridge.importModel(bridge.selectedModel.id) }
                        StudioButton { text: "Удалить файл модели…"; iconName: "trash"; danger: true; enabled: !!page.v(bridge.selectedModel,"available",false) && page.v(bridge.selectedModel,"part_count",1)===1; onClicked: deleteDialog.open() }
                    }
                    }
                }
            }
        }
    }
    Dialog { id: downloadDialog; modal: true; anchors.centerIn: parent; width: Math.min(page.width-24,580)
        title: "Скачать модель GGUF"; standardButtons: Dialog.Ok | Dialog.Cancel
        onAccepted: { bridge.downloadModel(downloadUrls.text, projectorUrl.text); downloadUrls.clear(); projectorUrl.clear() }
        contentItem: ColumnLayout { spacing: 10
            Text { Layout.fillWidth: true; wrapMode: Text.WordWrap; text: "Введите прямые HTTPS-ссылки на все части модели, по одной на строку."; color: Theme.text }
            ScrollView { Layout.fillWidth: true; Layout.preferredHeight: 115
                TextArea { id: downloadUrls; placeholderText: "HTTPS-ссылки на файлы GGUF"; wrapMode: TextEdit.WrapAnywhere; color: Theme.text }
            }
            StudioField { id: projectorUrl; Layout.fillWidth: true; placeholderText: "HTTPS-ссылка на mmproj, для работы с изображениями" }
        }
        background: Rectangle { color: Theme.panel2; border.color: Theme.border; radius: 6 }
    }
    Dialog { width: 400; id: deleteDialog; modal: true; anchors.centerIn: parent; title: "Удалить файл модели?"; standardButtons: Dialog.Yes | Dialog.Cancel; onAccepted: bridge.deleteModel(page.v(bridge.selectedModel,"id",""))
        contentItem: Text { text: "Файл модели будет удалён. История тестов останется."; color: Theme.text; wrapMode: Text.WordWrap }
        background: Rectangle { color: Theme.panel2; border.color: Theme.border; radius: 6 }
    }
}
