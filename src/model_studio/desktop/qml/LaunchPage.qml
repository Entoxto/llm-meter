import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "."

Item {
    id: page
    objectName: "launchPage"
    property var bridge
    property var host
    property bool manual: false
    property string editingProfileName: ""
    readonly property var userProfiles: bridge.userLaunchProfiles || []
    readonly property string modelId: v(bridge.selectedModel, "id", "")
    onModelIdChanged: editingProfileName = ""

    function showManual(open, profileName) {
        editingProfileName = profileName || ""
        manual = open
        Qt.callLater(() => { viewport.contentItem.contentY = 0 })
    }
    function suggestedProfileName() {
        const kv = bridge.selectedModel.backend === "gguf" ? v(bridge.draft, "kv_type", "") : ""
        return [contextLabel(bridge.draft.context), kv.toUpperCase()].filter(Boolean).join(" · ")
    }
    function userProfileDetails(cfg) {
        const parts = ["Окно " + contextLabel(cfg.context)]
        if (cfg.managed) {
            parts.push(modeDetails(cfg))
            if (cfg.mmproj) parts.push("Изображения вкл.")
        }
        if (cfg.reasoning && cfg.reasoning !== "auto")
            parts.push(cfg.reasoning === "off" ? "Рассуждения выкл." : cfg.reasoning_budget
                ? "Рассуждения " + contextLabel(cfg.reasoning_budget) : "Рассуждения вкл.")
        return parts.filter(Boolean).join(" · ")
    }
    readonly property var matchingProfile: profiles.find(row => row.exact_current) || ({})
    Action {
        id: openProjectInOpenCode
        text: page.bridge.openCodeMode === "tui" ? "OpenCode в терминале" : "OpenCode в браузере"
        enabled: page.startable() && !page.bridge.busy
        onTriggered: page.bridge.startFor("opencode")
    }
    component LaunchMetric: ColumnLayout {
        required property string label
        required property string value
        spacing: 2
        Text { text: parent.label; color: Theme.muted; font.pixelSize: 12 }
        Text { text: parent.value; color: Theme.text; font.pixelSize: 16; font.bold: true }
    }
    function openSaveProfile() {
        profileName.text = editingProfileName || suggestedProfileName()
        saveProfileDialog.open()
    }

    Shortcut {
        sequence: "Escape"
        enabled: page.visible && page.manual && !saveProfileDialog.visible && !deleteProfileDialog.visible
            && !contextDialog.visible && !reasoningSelect.popup.visible
            && !kvCacheSelect.popup.visible && !launchModelSelect.popupVisible && !page.host.modalDialogOpen
        onActivated: page.showManual(false)
    }
    readonly property var profiles: {
        let rows = [], seen = new Set()
        for (let rec of (bridge.goalProfiles || []).concat(bridge.recommendations || [])) {
            if (rec.available && rec.result_id && !seen.has(rec.result_id)) {
                rows.push(rec)
                seen.add(rec.result_id)
            }
        }
        return rows
    }
    readonly property bool needsModel: !host.launchableModels.length && !host.running()
    readonly property bool catalogPending: bridge.catalogStatus === "loading" || bridge.catalogStatus === "refreshing"

    property int customContext: 100000
    function v(o,k,d) { let x=o && o[k]; return x===undefined || x===null || x==="" ? d : x }
    function shown(x,s) { return x===undefined || x===null || x==="" ? "—" : (typeof x==="number" && Number.isFinite(x) ? x.toLocaleString(Qt.locale("ru_RU"), "f", s===" с" ? 3 : 2) : String(x))+(s||"") }
    function contextLabel(x) { let n=Number(x); return x===undefined || x===null || x==="" ? "—" : Number.isFinite(n) && n>=1024 ? (n%1024===0 ? n/1024 : Math.round(n/1000))+"K" : String(x) }
    function modeDetails(rec) {
        if (!rec) return ""
        let parts=[]
        if (rec.mtp===true || rec.mtp===false) parts.push("MTP " + (rec.mtp ? "вкл." : "выкл."))
        if (rec.mtp===true && rec.draft!==undefined && rec.draft!==null && rec.draft!=="") parts.push("Draft " + rec.draft)
        if (rec.kv_type) parts.push("KV " + ({f16:"F16",q8_0:"Q8",q4_0:"Q4"}[String(rec.kv_type).toLowerCase()] || String(rec.kv_type).toUpperCase()))
        return parts.join("  •  ")
    }
    function expertCacheLabel(mib) {
        return mib > 0 ? "Кэш экспертов " + Number((mib / 1024).toFixed(2)).toLocaleString(Qt.locale("ru_RU"), "g", 3) + " ГиБ" : ""
    }
    function supports(cap) { return (v(bridge.selectedModel,"capabilities",[]) || []).indexOf(cap)>=0 }
    readonly property var reasoningOptions: [
        {text:"Off",mode:"off",budget:0}, {text:"2K",mode:"on",budget:2048},
        {text:"4K",mode:"on",budget:4096}, {text:"8K",mode:"on",budget:8192},
        {text:"Auto",mode:"auto",budget:0}, {text:"On · без лимита",mode:"on",budget:0}]
    function reasoningSupported(option) {
        return option.mode==="auto" || (supports("reasoning") && (!option.budget ||
            (supports("reasoning-budget") && v(bridge.selectedModel,"backend","")==="gguf")))
    }
    function reasoningIndex() {
        let budget=Number(v(bridge.draft,"reasoning_budget",0)), mode=v(bridge.draft,"reasoning","auto")
        return Math.max(0,reasoningOptions.findIndex(function(o) { return o.mode===mode && o.budget===budget }))
    }
    function startable() { return !!v(bridge.selectedModel,"id","") && !!v(bridge.selectedModel,"available",false) && v(bridge.selectedModel,"testable",true) }
    ScrollView {
        id: viewport
        anchors.fill: parent; clip: true
        ScrollBar.horizontal.policy: ScrollBar.AsNeeded
        contentWidth: pageBody.width + 2 * Theme.pagePadding
        ColumnLayout {
            id: pageBody
            width: Math.max(650, page.width - 2 * Theme.pagePadding); x: Theme.pagePadding; spacing: 15
            Item { Layout.preferredHeight: 4 }
            StudioButton {
                objectName: "backFromManualLaunchButton"
                visible: page.manual
                text: "Назад"; iconName: "arrow-left"; subtle: true
                Accessible.description: "Вернуться к запуску с текущим черновиком настроек."
                onClicked: page.showManual(false)
            }
            Text { text: manual && !page.needsModel ? "Ручная настройка" : "Запуск модели"; color: Theme.text; font.pixelSize: 28; font.bold: true; font.family: "Segoe UI" }
            Text {
                objectName: "launchCatalogStatus"
                visible: page.needsModel || manual || page.catalogPending
                text: page.needsModel ? page.catalogPending ? "Проверяем установленные модели и среды запуска…"
                    : bridge.catalogStatus === "error" ? "Не удалось загрузить список моделей."
                    : "Добавьте файл GGUF или подключите Ollama в настройках."
                    : manual ? "Изменения применятся при запуске модели." : "Обновляем список моделей…"
                color: Theme.muted; font.pixelSize: 15; wrapMode: Text.WordWrap; Layout.fillWidth: true
            }
            RowLayout { visible: page.needsModel; spacing: 10
                StudioButton { visible: !page.catalogPending && bridge.catalogStatus !== "error"; text: "Добавить файл GGUF…"; iconName: "plus"; primary: true; onClicked: bridge.addModelFile() }
                StudioButton { visible: bridge.catalogStatus === "error"; text: "Повторить проверку"; iconName: "refresh"; onClicked: bridge.refresh() }
                StudioButton { text: "Открыть библиотеку"; onClicked: host.navigate(2) }
            }
            GridLayout {
                id: modelHeader
                readonly property bool compact: page.width < 720
                visible: !page.needsModel
                Layout.fillWidth: true
                Layout.maximumWidth: Math.max(0, page.width - 2 * Theme.pagePadding)
                columns: compact ? 2 : 5
                columnSpacing: 19; rowSpacing: 10
                ColumnLayout { Layout.columnSpan: modelHeader.compact ? 2 : 1; Layout.fillWidth: true; spacing: 4
                    RowLayout { Layout.fillWidth: true
                        Text { text: "Модель"; color: Theme.text; font.pixelSize: 14; Layout.fillWidth: true }
                        StudioButton { objectName: "renameLaunchModelButton"; text: "Переименовать"; buttonHeight: 26; subtle: true
                            enabled: !!bridge.selectedModel.id; onClicked: host.editModelName(bridge.selectedModel) }
                    }
                    SearchSelect { id: launchModelSelect; objectName: "modelSelect"; Layout.fillWidth: true; entries: host.launchableModels; selectedId: page.v(bridge.selectedModel,"id",""); placeholder: "Выберите модель"; iconName: "cube"; onSelected: (id) => bridge.selectModel(id) }
                }
                Rectangle { visible: !modelHeader.compact; Layout.preferredWidth: 1; Layout.preferredHeight: 54; color: Theme.border }
                ColumnLayout { Layout.preferredWidth: 176; Layout.minimumWidth: 0; spacing: 7
                    Text { text: "Движок"; color: Theme.text; font.pixelSize: 14 }
                    Text { text: page.v(bridge.selectedModel,"runtime_name",page.v(bridge.draft,"runtime_name","Нет данных")); color: Theme.muted; font.pixelSize: 14; Layout.fillWidth: true; elide: Text.ElideRight }
                }
                Rectangle { visible: !modelHeader.compact; Layout.preferredWidth: 1; Layout.preferredHeight: 54; color: Theme.border }
                ColumnLayout {
                    Layout.minimumWidth: statusRow.implicitWidth
                    Layout.preferredWidth: Math.max(Layout.minimumWidth, host.running() ? 246 : 176)
                    spacing: 4
                    Text { text: "Статус"; color: Theme.text; font.pixelSize: 14 }
                    RowLayout {
                        id: statusRow
                        Layout.alignment: Qt.AlignLeft
                        spacing: 8
                        Rectangle { Layout.preferredWidth: 9; Layout.preferredHeight: 9; radius: 5; color: host.statusColor() }
                        Text {
                            objectName: "launchModelStatus"
                            text: host.statusText(); color: host.statusColor(); font.pixelSize: 14
                            Layout.minimumWidth: Math.ceil(implicitWidth) + 1
                            wrapMode: Text.NoWrap
                        }
                        StudioButton { objectName: "stopModelByStatus"; action: host.stopModelAction; visible: host.running(); danger: true; buttonHeight: 31
                            Accessible.description: "Остановить сессию и выгрузить модель из памяти" }
                    }
                    Text { visible: host.running(); text: page.v(bridge.session,"model_name",""); textFormat: Text.PlainText; color: Theme.muted; font.pixelSize: 12; Layout.fillWidth: true; elide: Text.ElideRight }
                }
            }
            Text { visible: !!page.v(bridge.session,"error",""); text: page.v(bridge.session,"error",""); color: Theme.muted; font.pixelSize: 12; Layout.fillWidth: true; wrapMode: Text.WordWrap }
            Flow {
                visible: !page.manual && !page.needsModel
                Layout.fillWidth: true; Layout.maximumWidth: modelHeader.Layout.maximumWidth; spacing: 10
                StudioButton { objectName: "startChatButton"; text: "Начать чат"; iconName: "message"; primary: true
                    enabled: page.startable() && !bridge.busy; onClicked: bridge.startFor("chat") }
                StudioButton { objectName: "openCodeButton"; action: openProjectInOpenCode; iconName: "external-link" }
                StudioButton { objectName: "codexButton"; text: "В Codex"; iconName: "external-link"
                    Accessible.description: "Запустить модель и открыть переключатель Codex для подтверждения"
                    enabled: page.startable() && !page.bridge.busy; onClicked: page.bridge.startFor("codex") }
                StudioButton { objectName: "tuneButton"; text: "Подобрать настройки"; iconName: "adjustments"
                    enabled: page.startable(); onClicked: host.openModelResearch(bridge.selectedModel.id, "adaptive") }
                StudioButton { objectName: "openManualLaunchButton"; text: "Настроить вручную"; iconName: "adjustments"; subtle: true; onClicked: page.showManual(true) }
            }
            ColumnLayout {
                visible: !page.manual && !page.needsModel && page.userProfiles.length > 0
                Layout.fillWidth: true; spacing: 8

                Text { text: "Мои профили"; color: Theme.text; font.pixelSize: 18; font.bold: true }
                Repeater {
                    model: page.userProfiles
                    delegate: StudioCard {
                        id: savedProfile
                        required property var modelData
                        readonly property bool available: modelData.available !== false
                        Layout.fillWidth: true
                        implicitHeight: savedProfileBody.implicitHeight + 20
                        border.color: modelData.current ? Theme.violet : Theme.border

                        RowLayout {
                            id: savedProfileBody
                            x: 10; y: 10; width: parent.width - 20; spacing: 8
                            ColumnLayout {
                                Layout.fillWidth: true; Layout.minimumWidth: 0; spacing: 3
                                Text {
                                    text: savedProfile.modelData.name
                                        + (!savedProfile.available ? " · недоступен" : savedProfile.modelData.active
                                            ? " · запущен" : savedProfile.modelData.current ? " · выбран" : "")
                                    textFormat: Text.PlainText
                                    color: Theme.text; font.bold: true; Layout.fillWidth: true; elide: Text.ElideRight
                                }
                                Text {
                                    text: page.userProfileDetails(savedProfile.modelData.config || ({}))
                                    color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap
                                }
                                Text {
                                    objectName: "unavailableLaunchProfileReason"
                                    visible: !savedProfile.available
                                    text: savedProfile.modelData.unavailable_reason || "Проверьте параметры среды выполнения для этого профиля."
                                    textFormat: Text.PlainText
                                    color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap
                                }
                            }
                            StudioButton {
                                objectName: "applySavedLaunchProfileButton"
                                text: "Применить"
                                visible: savedProfile.available && !savedProfile.modelData.current
                                enabled: !bridge.busy && !bridge.launchProfilesBusy
                                opacity: enabled ? 1 : 0.55
                                Accessible.description: "Перенести профиль в параметры запуска."
                                onClicked: bridge.selectLaunchProfile(savedProfile.modelData.id)
                            }
                            StudioButton {
                                objectName: "editSavedLaunchProfileButton"
                                text: "Редактировать"; subtle: true
                                visible: savedProfile.available
                                enabled: !bridge.busy && !bridge.launchProfilesBusy
                                opacity: enabled ? 1 : 0.55
                                onClicked: {
                                    const profile = savedProfile.modelData
                                    if (bridge.selectLaunchProfile(profile.id)) page.showManual(true, profile.name)
                                }
                            }
                            ToolButton {
                                objectName: "deleteSavedLaunchProfileButton"
                                enabled: !bridge.busy && !bridge.launchProfilesBusy
                                Accessible.name: "Удалить профиль " + savedProfile.modelData.name
                                ToolTip.visible: hovered
                                ToolTip.text: "Удалить профиль"
                                contentItem: StudioIcon { name: "trash"; width: 18; height: 18 }
                                onClicked: {
                                    deleteProfileDialog.profileId = savedProfile.modelData.id
                                    deleteProfileDialog.profileName = savedProfile.modelData.name
                                    deleteProfileDialog.open()
                                }
                            }
                        }
                    }
                }
            }
            ColumnLayout {
                visible: !page.manual && !page.needsModel; Layout.fillWidth: true; spacing: 8
                RowLayout { Layout.fillWidth: true
                    Text { text: "Рекомендации по замерам"; color: Theme.text; font.pixelSize: 18; font.bold: true; Layout.fillWidth: true }
                    StudioButton { text: "История замеров"; iconName: "chart-bar"; subtle: true
                        onClicked: host.openModelResults(bridge.selectedModel.id, "") }
                }
                StudioCard {
                    visible: page.profiles.length === 0
                    Layout.fillWidth: true; implicitHeight: emptyProfile.implicitHeight + 28
                    ColumnLayout { id: emptyProfile; x: 16; y: 14; width: parent.width - 32; spacing: 5
                        Text { text: bridge.recommendationsLoading ? "Проверяем сохранённые замеры…" : "Пока нет проверенного профиля"; color: Theme.text; font.bold: true; font.pixelSize: 15 }
                        Text { visible: !bridge.recommendationsLoading; text: "Можно начать с текущими настройками или подобрать профиль для своей задачи."
                            Layout.fillWidth: true; wrapMode: Text.Wrap; color: Theme.muted }
                    }
                }
                Repeater {
                    model: page.profiles
                    delegate: StudioCard {
                        id: profileCard
                        required property var modelData
                        Layout.fillWidth: true; implicitHeight: profileBody.implicitHeight + 24
                        border.color: modelData.exact_current ? Theme.violet : Theme.border
                        ColumnLayout {
                            id: profileBody
                            x: 16; y: 12; width: parent.width - 32; spacing: 9
                            RowLayout {
                                Layout.fillWidth: true
                                ColumnLayout {
                                    Layout.fillWidth: true; spacing: 3
                                    Text { text: profileCard.modelData.title; color: Theme.text; font.pixelSize: 17; font.bold: true }
                                    Text {
                                        text: ["Окно " + page.contextLabel(profileCard.modelData.context),
                                            page.modeDetails(profileCard.modelData), page.expertCacheLabel(profileCard.modelData.expert_cache_mib),
                                            profileCard.modelData.partial ? "Предварительный результат" : ""].filter(Boolean).join("  ·  ")
                                        color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.Wrap
                                    }
                                }
                                StudioButton {
                                    objectName: "explainLaunchProfileButton"
                                    text: "Почему так?"
                                    visible: !!profileCard.modelData.decision_job_id
                                    subtle: true
                                    Accessible.description: "Открыть сравнение настроек в результатах подбора OpenCode."
                                    onClicked: host.openModelResults(bridge.selectedModel.id, profileCard.modelData.result_id,
                                                                     profileCard.modelData.decision_job_id)
                                }
                                StudioButton {
                                    text: profileCard.modelData.exact_current ? "Профиль выбран" : "Применить профиль"
                                    enabled: !profileCard.modelData.exact_current && !bridge.busy
                                    Accessible.description: "Использовать эти настройки при следующем запуске модели."
                                    onClicked: bridge.applyRecommendation(profileCard.modelData.key)
                                }
                            }
                            Flow {
                                Layout.fillWidth: true; spacing: 24
                                LaunchMetric { label: profileCard.modelData.key === "opencode" ? "Генерация в короткой задаче" : "Генерация"; value: host.metric(profileCard.modelData.decode_tps, " ток/с"); visible: profileCard.modelData.decode_tps != null }
                                LaunchMetric { label: profileCard.modelData.first_tool_seconds != null ? "До вызова инструмента" : "До первого токена"
                                    value: host.metric(profileCard.modelData.first_tool_seconds ?? profileCard.modelData.ttft_seconds, " с")
                                    visible: profileCard.modelData.first_tool_seconds != null || profileCard.modelData.ttft_seconds != null }
                                LaunchMetric { label: profileCard.modelData.deep_verified_input > 0 && profileCard.modelData.deep_verified_input === profileCard.modelData.tested_input ? "История с проверкой 3/3" : "Вход с проверкой фактов"; value: Number(profileCard.modelData.tested_input || 0).toLocaleString(Qt.locale("ru_RU"), "f", 0) + " токенов"
                                    visible: profileCard.modelData.tested_input > 0 }
                            }
                        }
                    }
                }
            }
            RowLayout { visible: page.manual && !page.needsModel; Layout.fillWidth: true; Layout.preferredHeight: Math.max(manualContent.implicitHeight+32,testContent.implicitHeight+32,450); spacing: 13
            StudioCard { Layout.fillWidth: true; Layout.preferredWidth: 616; Layout.fillHeight: true
                ColumnLayout { id: manualContent; anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top; anchors.margins: 16; spacing: 16
                    RowLayout {
                        Layout.fillWidth: true
                        Text { text: "Основные параметры"; color: Theme.text; font.pixelSize: 18; font.bold: true; Layout.fillWidth: true }
                        StudioButton {
                            objectName: "openSaveLaunchProfileButton"
                            text: "Сохранить профиль"
                            enabled: !bridge.busy && !bridge.launchProfilesBusy && page.startable(); onClicked: page.openSaveProfile()
                        }
                    }
                    RowLayout { Text { text: "Контекст"; color: Theme.text; font.pixelSize: 14 }
                        ParameterHelp { title: "Контекст"; explanation: "Сколько токенов помещается в запрос и ответ вместе. Большее окно вмещает больше файлов и истории и обычно требует больше памяти." } }
                    Flow { Layout.fillWidth: true; spacing: 8
                        Repeater { model: [32768,65536,98304,131072,262144].filter(n => n <= (bridge.selectedModel.context_limit || 262144))
                            StudioButton { required property int modelData; text: page.contextLabel(modelData); primary: Number(page.v(bridge.draft,"context",0))===modelData; onClicked: bridge.setDraft("context",modelData) }
                        }
                        StudioButton { text: "Свой"; onClicked: contextDialog.open() }
                    }
                    RowLayout { visible: page.v(bridge.selectedModel,"backend","")==="gguf"; Layout.fillWidth: true; spacing: 12
                        Text { text: "Изображения"; color: Theme.text; font.pixelSize: 14; Layout.preferredWidth: 136 }
                        Switch { objectName: "visionSwitch"; checked: !!page.v(bridge.draft,"vision",false); enabled: page.startable(); onToggled: {
                            if (checked && !page.v(bridge.selectedModel,"mmproj_available",false)) {
                                bridge.chooseProjector()
                                checked=Qt.binding(function() { return !!page.v(bridge.draft,"vision",false) })
                            } else bridge.setDraft("vision",checked)
                        } }
                        Text { text: page.v(bridge.selectedModel,"mmproj_available",false) ? (page.v(bridge.draft,"vision",false) ? "mmproj будет подключён" : "Только текст") : "Нужен совместимый mmproj"; color: Theme.muted; font.pixelSize: 12; Layout.fillWidth: true; Layout.minimumWidth: 0; wrapMode: Text.WordWrap }
                        StudioButton { text: page.v(bridge.selectedModel,"mmproj_path","") ? "Изменить…" : "Выбрать…"; iconName: "folder"; onClicked: bridge.chooseProjector() }
                    }
                    RowLayout { Layout.fillWidth: true; spacing: 16
                        RowLayout { Layout.preferredWidth: 146; Text { text: "Рассуждения"; color: Theme.text } ParameterHelp { title: "Рассуждения"; explanation: "Модель может тратить токены на обдумывание. Больший бюджет иногда помогает на сложных задачах и увеличивает ожидание ответа." } }
                        ComboBox { id: reasoningSelect; objectName: "reasoningSelect"; model: page.reasoningOptions; textRole: "text"; currentIndex: page.reasoningIndex(); Layout.preferredWidth: 176
                            delegate: ItemDelegate { required property var modelData; required property int index
                                objectName: "reasoningOption"+index; width: reasoningSelect.width; text: modelData.text
                                enabled: page.reasoningSupported(modelData); opacity: enabled ? 1 : 0.4
                                highlighted: reasoningSelect.highlightedIndex===index
                            }
                            onActivated: function(index) {
                                let option=page.reasoningOptions[index]
                                if (page.reasoningSupported(option)) bridge.setReasoning(option.mode,option.budget)
                                currentIndex=Qt.binding(function() { return page.reasoningIndex() })
                            }
                        }
                        Text { text: page.supports("reasoning-budget") ? "Бюджет в токенах · Auto — выбор модели" : page.supports("reasoning") ? "Числовой бюджет не поддерживается" : "Доступен только Auto"; color: Theme.muted; font.pixelSize: 12; Layout.fillWidth: true; wrapMode: Text.WordWrap }
                    }
                    RowLayout { Layout.fillWidth: true; spacing: 16
                        RowLayout { Layout.preferredWidth: 146; Text { text: "Ускорение MTP"; color: Theme.text } ParameterHelp { title: "Ускорение MTP"; explanation: "Модель пробует предсказать несколько токенов за шаг. Эффект на скорость генерации зависит от модели и задачи." } }
                        Switch { checked: !!page.v(bridge.draft,"mtp",false); enabled: page.supports("mtp"); onToggled: bridge.setDraft("mtp",checked) }
                        Text { text: page.v(bridge.selectedModel,"mtp_reason","Поддержка MTP пока не определена."); color: Theme.muted; font.pixelSize: 12; Layout.fillWidth: true; wrapMode: Text.WordWrap }
                    }
                    RowLayout { Layout.fillWidth: true; spacing: 16
                        RowLayout { Layout.preferredWidth: 146; Text { text: "Шаг MTP"; color: Theme.text } ParameterHelp { title: "Шаг MTP (Draft)"; explanation: "Сколько токенов модель пробует предсказать за шаг. Если ошибается часто, увеличение шага замедляет ответ." } }
                        SpinBox { from: 1; to: 16; value: Number(page.v(bridge.draft,"draft",2)); enabled: page.supports("mtp") && !!page.v(bridge.draft,"mtp",false); onValueModified: bridge.setDraft("draft",value); Layout.preferredWidth: 104 }
                    }
                    Rectangle { Layout.fillWidth: true; height: 1; color: Theme.border }
                    RowLayout { Layout.fillWidth: true
                        Text { text: "Дополнительно"; color: Theme.text; font.pixelSize: 15; font.bold: true; Layout.fillWidth: true }
                        StudioButton { text: advanced.visible ? "Свернуть" : "Развернуть"; iconName: "chevron-down"; subtle: true; onClicked: advanced.visible=!advanced.visible }
                    }
                    ColumnLayout { id: advanced; visible: false; Layout.fillWidth: true; spacing: 10
                        RowLayout { Text { text: "Точность KV-кэша"; color: Theme.text } ParameterHelp { title: "Точность KV-кэша"; explanation: "Здесь модель хранит историю. F16 сохраняет больше точности. Q8 и Q4 занимают меньше памяти и могут помочь вместить длинный ввод." } ComboBox { id: kvCacheSelect; objectName: "kvCacheSelect"; model: page.supports("kv-cache") ? ["f16","q8_0","q4_0"] : ["f16"]; currentIndex: Math.max(0,model.indexOf(page.v(bridge.draft,"kv_type","f16"))); onActivated: bridge.setDraft("kv_type",currentText) } Text { text: page.supports("kv-cache") ? "Поддерживается сервером" : "Экономный KV не подтверждён"; color: Theme.muted } }
                        RowLayout { Text { text: "Слои на GPU"; color: Theme.text } ParameterHelp { title: "Слои на GPU"; explanation: "Сколько слоёв движок постарается разместить на видеокарте. Большее значение может ускорить модель, если хватает видеопамяти." } SpinBox { from: 0; to: 999; value: Number(page.v(bridge.draft,"gpu_layers",0)); onValueModified: bridge.setDraft("gpu_layers",value) } }
                    }
                }
            }
            StudioCard { Layout.preferredWidth: Math.min(280,page.width*0.30); Layout.fillHeight: true
                ColumnLayout { id: testContent; anchors.fill: parent; anchors.margins: 16; spacing: 10
                    Text { visible: !quickTest.visible; text: "Результаты для этих настроек"; color: Theme.text; font.pixelSize: 17; font.bold: true; wrapMode: Text.WordWrap; Layout.fillWidth: true }
                    StudioCard { visible: !quickTest.visible; Layout.fillWidth: true; Layout.preferredHeight: 168; color: Theme.panel2
                        ColumnLayout { anchors.fill: parent; anchors.margins: 14; spacing: 10
                            StudioIcon { name: page.v(bridge.matchingResult,"id","") ? "check" : "info-circle"; width: 26; height: 26; Layout.alignment: Qt.AlignHCenter }
                            Text { text: page.v(bridge.matchingResult,"id","") ? "Подходящий замер сохранён" : "Эта конфигурация ещё не тестировалась"; color: Theme.text; font.pixelSize: 14; font.bold: true; wrapMode: Text.WordWrap; horizontalAlignment: Text.AlignHCenter; Layout.fillWidth: true }
                            Text { text: page.v(bridge.matchingResult,"id","") ? host.metric(bridge.matchingResult.decode_tps, " ток/с") + " · до ответа " + host.metric(bridge.matchingResult.cold_ttft, " с") : "Один тест покажет скорость ответа и время работы с историей до 24K."; color: Theme.muted; font.pixelSize: 13; wrapMode: Text.WordWrap; horizontalAlignment: Text.AlignHCenter; Layout.fillWidth: true }
                        }
                    }
                    QuickBenchmark { id: quickTest; bridge: page.bridge; host: page.host; Layout.fillWidth: true }
                    Text { visible: !host.running() || !bridge.busy; Layout.fillWidth: true; wrapMode: Text.WordWrap
                        text: "6 ходов по 128 токенов. История растёт с 4K до 24K."
                        color: Theme.muted; font.pixelSize: 12 }
                    StudioButton { text: "Протестировать"; iconName: "player-play"; Layout.fillWidth: true; enabled: !bridge.busy && page.startable(); onClicked: bridge.runBenchmark() }
                    Item { Layout.fillHeight: true }
                    StudioButton { text: host.running() ? "Применить настройки" : "Запустить модель"; iconName: "check"; primary: true; Layout.fillWidth: true; enabled: !bridge.busy && page.startable(); onClicked: bridge.startModel() }
                }
            }
            }
            RowLayout { visible: !page.manual && !page.needsModel; Layout.fillWidth: true; Layout.topMargin: 10; spacing: 12
                StudioCard { Layout.fillWidth: true; Layout.fillHeight: true; Layout.preferredHeight: currentContent.implicitHeight + 32
                    ColumnLayout { id: currentContent; anchors.fill: parent; anchors.margins: 16; spacing: 10
                        Text { text: host.running() ? "Запущенная модель" : "Параметры запуска"; color: Theme.text; font.pixelSize: 18; font.bold: true }
                        Item { Layout.fillWidth: true; Layout.preferredHeight: currentDetails.implicitHeight
                            ColumnLayout { id: currentDetails; anchors.fill: parent; spacing: 7
                                Text { text: host.running() ? host.modelName() : page.v(bridge.matchingResult,"model_name",page.v(bridge.selectedModel,"name","Нет данных")); color: Theme.text; font.pixelSize: 15; font.bold: true; Layout.fillWidth: true; elide: Text.ElideRight }
                                Text { visible: !host.running(); text: ["Окно " + page.contextLabel(bridge.draft.context), page.modeDetails(bridge.draft), page.expertCacheLabel(bridge.draftExpertCacheMiB), (bridge.selectedModel.backend === "gguf" ? (bridge.draft.vision ? "С изображениями" : "Только текст") : "")].filter(Boolean).join("  ·  "); color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.Wrap }
                                Text { visible: host.running(); text: "Вся система"; color: Theme.muted; font.pixelSize: 12; font.bold: true }
                                RowLayout { visible: host.running() || bridge.matchingResult.decode_tps != null || page.matchingProfile.decode_tps != null; Layout.fillWidth: true; spacing: 16
                                    ColumnLayout { Layout.fillWidth: true; spacing: 2
                                        Text { text: host.running() ? "GPU · занято / всего" : "Скорость ответа"; color: Theme.muted; font.pixelSize: 12 }
                                        Text { text: host.running() ? page.shown(page.v(bridge.telemetry,"gpu_used_gb",null)," ГиБ") + " / " + page.shown(page.v(bridge.telemetry,"gpu_total_gb",null)," ГиБ") : host.metric(bridge.matchingResult.decode_tps ?? page.matchingProfile.decode_tps, " ток/с"); color: Theme.text; font.pixelSize: 16; font.bold: true; Layout.fillWidth: true; elide: Text.ElideRight }
                                    }
                                    ColumnLayout { visible: host.running(); Layout.fillWidth: true; spacing: 2
                                        Text { text: "RAM · занято / всего"; color: Theme.muted; font.pixelSize: 12 }
                                        Text { text: page.shown(page.v(bridge.telemetry,"ram_used_gb",null)," ГиБ") + " / " + page.shown(page.v(bridge.telemetry,"ram_total_gb",null)," ГиБ"); color: Theme.text; font.pixelSize: 16; font.bold: true; Layout.fillWidth: true; elide: Text.ElideRight }
                                    }
                                }
                                Text {
                                    visible: !host.running() && bridge.matchingResult.vram_gb != null
                                    text: "Пиковая занятость GPU-памяти · " + host.metric(bridge.matchingResult.vram_gb, " ГиБ")
                                        + (bridge.matchingResult.device_total_gib > 0 ? " из " + host.metric(bridge.matchingResult.device_total_gib, " ГиБ") : "")
                                    Accessible.description: "Занятость памяти всего GPU по замеру NVIDIA."
                                    color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap
                                }
                                RowLayout {
                                    readonly property var memory: host.running() ? bridge.telemetry : bridge.matchingResult
                                    id: modelMemory
                                    visible: memory.model_vram_gb != null
                                    Layout.fillWidth: true; spacing: 4
                                    Text {
                                        text: (modelMemory.memory.tensor_vram_only ? "Веса на GPU" : "Память модели на GPU")
                                            + " · " + host.metric(modelMemory.memory.model_vram_gb, " ГиБ")
                                        color: Theme.text; font.pixelSize: 14; font.bold: true
                                        Layout.fillWidth: true; wrapMode: Text.WordWrap
                                    }
                                    ParameterHelp {
                                        visible: modelMemory.memory.tensor_vram_only === true
                                        title: "Веса на GPU"
                                        explanation: "Это объём весов модели на GPU. Кэш экспертов, память контекста, вычислительные буферы и изображения учитываются отдельно."
                                    }
                                }
                                Text {
                                    visible: host.running() && bridge.telemetry.model_ram_gb != null
                                    text: "RAM модели · " + host.metric(bridge.telemetry.model_ram_gb, " ГиБ")
                                    color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap
                                }
                                Text { visible: host.running(); text: "Загрузка GPU " + page.shown(page.v(bridge.telemetry,"gpu_utilization",null),"%") + "  •  Размещение: " + page.shown(page.v(bridge.telemetry,"offload",null)); color: Theme.muted; font.pixelSize: 12; Layout.fillWidth: true; elide: Text.ElideRight }
                                Text {
                                    visible: !host.running() && !bridge.matchingResult.id && !page.matchingProfile.result_id
                                    text: "Для этих настроек пока нет сопоставимого замера."
                                    color: Theme.muted; font.pixelSize: 12; Layout.fillWidth: true; wrapMode: Text.WordWrap
                                }
                                StudioButton { text: host.running() ? "Применить настройки" : "Запустить сервер"; iconName: "player-play"; enabled: page.startable() && !bridge.busy; onClicked: bridge.startModel() }
                            }
                        }
                    }
                }
                StudioCard { Layout.fillWidth: true; Layout.fillHeight: true; Layout.preferredHeight: workContent.implicitHeight + 32
                    ColumnLayout { id: workContent; anchors.fill: parent; anchors.margins: 16; spacing: 10
                        Text { text: "Проект OpenCode"; color: Theme.text; font.pixelSize: 18; font.bold: true }
                        Text { visible: !bridge.selectedProject.path; text: "Выберите папку, с которой будет работать OpenCode."; Layout.fillWidth: true; wrapMode: Text.WordWrap; color: Theme.muted }
                        RowLayout { Layout.fillWidth: true; spacing: 8
                            SearchSelect { Layout.fillWidth: true; entries: bridge.projects || []; selectedId: page.v(bridge.selectedProject,"id",""); placeholder: "Выберите проект"; iconName: "search"; onSelected: (id) => bridge.selectProject(id) }
                            StudioButton { text: "Обзор…"; iconName: "folder"; Accessible.description: "Выбрать папку проекта OpenCode"; onClicked: bridge.openProjectFolder() }
                        }
                        Text { visible: !!bridge.selectedProject.path; text: bridge.selectedProject.path || ""; Layout.fillWidth: true; elide: Text.ElideMiddle; color: Theme.muted; font.pixelSize: 12 }
                        Flow {
                            Layout.fillWidth: true; spacing: 9
                            ButtonGroup { id: openCodeModeGroup }
                            RadioButton {
                                objectName: "openCodeBrowserModeButton"
                                text: "Браузер"; ButtonGroup.group: openCodeModeGroup
                                checked: bridge.openCodeMode !== "tui"
                                enabled: !bridge.busy && !bridge.openCodePreferencesSaving
                                onClicked: bridge.setOpenCodeMode("web")
                            }
                            RadioButton {
                                objectName: "openCodeTerminalModeButton"
                                text: "Терминал"; ButtonGroup.group: openCodeModeGroup
                                checked: bridge.openCodeMode === "tui"
                                enabled: !bridge.busy && !bridge.openCodePreferencesSaving
                                onClicked: bridge.setOpenCodeMode("tui")
                            }
                        }
                        RowLayout {
                            Layout.fillWidth: true; spacing: 4
                            CheckBox {
                                objectName: "allowOpenCodeSubagentsCheckBox"
                                text: "Разрешить субагентов"
                                checked: bridge.openCodeAllowSubagents
                                enabled: !bridge.busy && !bridge.openCodePreferencesSaving
                                onClicked: bridge.setOpenCodeAllowSubagents(checked)
                            }
                            ParameterHelp {
                                title: "Субагенты OpenCode"
                                explanation: "OpenCode сможет поручать части задачи другим агентам. Настройка применяется при следующем запуске."
                            }
                        }
                        Flow { Layout.fillWidth: true; spacing: 8
                            StudioButton { objectName: "openSelectedProjectButton"; action: openProjectInOpenCode; iconName: "external-link" }
                            StudioButton { text: "Остановить веб-сервер"; iconName: "x"; visible: !!page.v(bridge.openCode,"pid",0); enabled: !bridge.busy; onClicked: bridge.stopOpenCode() }
                        }
                        Text { visible: !!page.v(bridge.openCode,"pid",0); text: page.v(page.v(bridge.openCode,"browser",{}),"message",""); color: page.v(page.v(bridge.openCode,"browser",{}),"status","") === "ready" ? Theme.green : Theme.muted; font.pixelSize: 12; Layout.fillWidth: true; wrapMode: Text.WordWrap }
                    }
                }
            }
            Item { Layout.preferredHeight: 13 }
        }
    }
    Dialog {
        id: saveProfileDialog
        objectName: "saveLaunchProfileDialog"
        width: Math.min(440, page.width - 32); anchors.centerIn: parent
        title: "Сохранить профиль"; modal: true; closePolicy: Popup.CloseOnEscape
        readonly property string existingName: visible && profileName.text.trim()
            ? page.bridge.launchProfileNameConflict(profileName.text) : ""

        function save() {
            if (!page.bridge.launchProfilesBusy && profileName.text.trim() && page.bridge.saveLaunchProfile(profileName.text, !!existingName)) {
                page.editingProfileName = profileName.text.trim()
                close()
            }
        }
        onOpened: { profileName.forceActiveFocus(); profileName.selectAll() }

        background: Rectangle { color: Theme.panel2; border.color: Theme.border; radius: 6 }
        contentItem: ColumnLayout {
            spacing: 10
            Text { text: "Имя профиля"; color: Theme.text }
            StudioField {
                id: profileName
                objectName: "launchProfileNameField"
                Accessible.name: "Имя профиля"
                Layout.fillWidth: true; selectByMouse: true
                onAccepted: if (!saveProfileDialog.existingName) saveProfileDialog.save()
            }
            Text {
                visible: !!saveProfileDialog.existingName
                text: "Профиль «" + saveProfileDialog.existingName + "» уже есть. Его можно заменить или сохранить настройки под другим именем."
                textFormat: Text.PlainText
                color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap
            }
            RowLayout {
                Layout.fillWidth: true
                Item { Layout.fillWidth: true }
                StudioButton { text: "Отмена"; onClicked: saveProfileDialog.reject() }
                StudioButton {
                    objectName: "confirmSaveLaunchProfileButton"
                    text: saveProfileDialog.existingName ? "Заменить профиль" : "Сохранить"
                    primary: true; enabled: !!profileName.text.trim() && !bridge.busy && !bridge.launchProfilesBusy
                    onClicked: saveProfileDialog.save()
                }
            }
        }
    }

    Dialog {
        id: deleteProfileDialog
        objectName: "deleteLaunchProfileDialog"
        property string profileId: ""
        property string profileName: ""
        width: Math.min(430, page.width - 32); anchors.centerIn: parent
        title: "Удалить профиль?"; modal: true
        closePolicy: Popup.CloseOnEscape
        background: Rectangle { color: Theme.panel2; border.color: Theme.border; radius: 6 }
        contentItem: ColumnLayout {
            spacing: 10
            Text {
                text: "Удалить профиль «" + deleteProfileDialog.profileName + "»?"
                textFormat: Text.PlainText; color: Theme.text; Layout.fillWidth: true; wrapMode: Text.WordWrap
            }
            RowLayout {
                Layout.fillWidth: true
                Item { Layout.fillWidth: true }
                StudioButton { text: "Отмена"; onClicked: deleteProfileDialog.reject() }
                StudioButton {
                    objectName: "confirmDeleteLaunchProfileButton"
                    text: "Удалить"; danger: true; enabled: !bridge.busy && !bridge.launchProfilesBusy
                    onClicked: if (bridge.deleteLaunchProfile(deleteProfileDialog.profileId)) deleteProfileDialog.accept()
                }
            }
        }
    }

    Dialog { width: 400; id: contextDialog; title: "Свой контекст"; modal: true; standardButtons: Dialog.Ok | Dialog.Cancel; anchors.centerIn: parent; onAccepted: bridge.setDraft("context",customContext)
        contentItem: SpinBox { from: 1024; to: 1048576; value: page.customContext; editable: true; onValueModified: page.customContext=value }
        background: Rectangle { color: Theme.panel2; border.color: Theme.border; radius: 6 }
    }
}
