import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "."

Item {
    id: page
    objectName: "researchPage"
    property var bridge
    property var host
    property string view: "builder"
    property int planIndex: 0
    property var planSelection: ({})
    property string resultId: ""
    property string preferredResultId: ""
    readonly property var activeJob: bridge.research || ({})
    property double jobStartedAt: 0
    property double clockNow: 0
    function durationLabel(seconds) {
        let value = Math.max(0, Math.round(seconds))
        return value >= 60 ? Math.floor(value / 60) + " мин " + (value % 60) + " с" : value + " с"
    }
    function estimateRange(estimate, ageSeconds = 0) {
        const upper = estimate.estimate_max_seconds
        if (!(upper > 0)) return ""
        const high = Math.ceil((upper - ageSeconds) / 60)
        const low = Math.max(0, Math.round(((estimate.estimate_min_seconds || 0) - ageSeconds) / 60))
        if (high === 1) return "до минуты"
        if (low === 0) return "до " + high + " мин"
        return "около " + (low === high ? high : low + "–" + high) + " мин"
    }
    Timer { interval: 1000; repeat: true; running: page.running; onTriggered: page.clockNow = Date.now() }
    readonly property string activeJobId: String(activeJob.job_id || activeJob.id || "")
    readonly property bool adaptive: draft.mode === "adaptive"
    readonly property var selectedJob: (bridge.experimentJobs || []).find(job => job.id === bridge.experimentScope) || ({})
    readonly property var selectedJobPlan: selectedJob.plan || ({})
    readonly property bool openCodeResult: selectedJobPlan.mode === "adaptive" && selectedJobPlan.goal === "opencode"
    readonly property bool interactiveOpenCode: selectedJob.selection_policy === "opencode_interactive_v2"
    property bool resultDetails: false
    onWinnerIdChanged: {
        page.resultDetails = false
        if (view === "results" && winnerId) {
            preferredResultId = winnerId
            resultId = winnerId
            Qt.callLater(page.syncResultSelection)
        }
    }
    readonly property string winnerId: val(selectedJob, "winner_result_id", "")
    readonly property var adaptiveWinner: results.find(row => row.id === winnerId) || ({})
    readonly property var currentWindowCandidate: selectedJob.current_window_candidate || ({})
    property string planFilter: "all"
    readonly property var draft: bridge.researchDraft || ({})
    readonly property var preview: bridge.researchPreview || ({status:"empty", rows:[]})
    readonly property var planRows: preview.rows || []
    readonly property var results: {
        const saved = bridge.experimentResults || []
        if (!running || !activeJobId || bridge.experimentScope !== activeJobId) return saved
        return (activeJob.results || []).filter(row => !saved.some(item => item.id === row.id)).concat(saved)
    }
    readonly property bool ready: val(preview,"status","") === "ready"
    readonly property bool allKnown: ready && Number(val(preview,"checks_total",0)) === 0 && Number(val(preview,"total",0)) > 0
    readonly property bool running: ["running","starting","cancelling"].indexOf(val(bridge.research,"status","")) >= 0
    function val(o,k,d) { let x=o && o[k]; return x===undefined || x===null || x==="" ? d : x }
    function arr(o,k) { let x=val(o,k,[]); return x && typeof x.length==="number" ? Array.prototype.slice.call(x) : [] }
    function context(n) { let x=Number(n); return Number.isFinite(x) && x>=1024 ? (x%1024===0 ? x/1024 : Math.round(x/1024))+"K" : String(n || "—") }
    function contextChoices() {
        const limit = Number(val(draft, "model_context_limit", 0))
        const values = [4096, 8192, 16384, 32768, 65536, 98304, 131072]
            .filter(value => !limit || value <= limit)
        if (limit && values.indexOf(limit) < 0) values.push(limit)
        return values.map(value => ({text: context(value), value: value}))
    }
    function kv(k) { return ({f16:"F16",q8_0:"Q8",q4_0:"Q4"})[String(k).toLowerCase()] || String(k || "—").toUpperCase() }
    function mtp(n) { return Number(n)===0 ? "Выкл." : "Draft "+n }
    function planMtp(r) { return val(r,"mtp",false) ? mtp(val(r,"draft",1)) : mtp(0) }
    function fmt(n,p) { let x=Number(n); return n===undefined || n===null || n==="" || !Number.isFinite(x) ? "—" : x.toLocaleString(Qt.locale("ru_RU"),"f",p===undefined ? 1 : p) }
    function displayDate(value) {
        let date = new Date(value)
        return Number.isFinite(date.getTime()) ? Qt.formatDateTime(date, "dd.MM.yyyy hh:mm") : value
    }
    function longVerified(r) { let x=val(r,"long_context",{}); return x && x.validated===true }
    function tokenCount(value) {
        return typeof value === "number" && Number.isFinite(value)
            ? value.toLocaleString(Qt.locale("ru_RU"), "f", 0) + " токенов" : ""
    }
    function savedProfile(cfg, row) {
        const window = tokenCount(val(cfg, "context", row.context))
        const runtime = val(cfg, "runtime_name", cfg.backend === "ollama" ? "Ollama" : cfg.backend === "llama.cpp" ? "llama.cpp" : "")
        const execution = [runtime, cfg.managed === true ? "под управлением студии"
            : cfg.managed === false ? "внешний сервер" : ""].filter(Boolean).join(" · ")
        const first = []
        if (window) first.push("Окно " + window)
        if (cfg.managed === true && cfg.kv_type) first.push("Память KV " + kv(cfg.kv_type))
        if (cfg.managed === true && typeof cfg.mtp === "boolean")
            first.push(cfg.mtp ? "MTP вкл." + (cfg.draft > 0 ? ", Draft " + cfg.draft : "") : "MTP выкл.")
        const second = []
        if ((cfg.managed === true || cfg.backend === "ollama") && cfg.reasoning) {
            const mode = ({auto: "авто", off: "выкл.", on: "вкл."})[cfg.reasoning] || cfg.reasoning
            second.push("Рассуждение " + mode + (cfg.reasoning_budget > 0 ? ", бюджет " + tokenCount(cfg.reasoning_budget) : ""))
        }
        if (cfg.managed === true && ("mmproj" in cfg)) second.push("Изображения " + (cfg.mmproj ? "вкл." : "выкл."))
        if (cfg.managed === true && typeof cfg.gpu_layers === "number")
            second.push(cfg.gpu_layers === 99 ? "Слои GPU: авто" : cfg.gpu_layers === 0 ? "Слои GPU: 0 (CPU)" : "Слои GPU: " + cfg.gpu_layers)
        if (row.requested_expert_cache_mib > 0) second.push("Кэш экспертов " + fmt(row.requested_expert_cache_mib / 1024, 2) + " ГиБ")
        return [first.join(" · "), second.join(" · "), execution].filter(Boolean).join("\n")
    }
    function longInputText(proof, tested, fallback, accepted) {
        const parts = []
        const fullCount = tokenCount(val(proof, "accepted_tokens", accepted))
        const observed = tokenCount(val(proof, "reported_prompt_tokens", null))
        if (proof.validated === true) parts.push(fullCount ? "Длинный вход подтверждён: " + fullCount : "Длинный вход подтверждён")
        else if (proof.input_verified === true) parts.push(fullCount ? "Ввод принят полностью: " + fullCount : "Ввод принят полностью")
        else if (proof.input_verified === false) parts.push(observed ? "Полнота ввода не подтверждена. Среда сообщила: " + observed : "Полнота ввода не подтверждена")
        if (typeof proof.facts_found === "number" && typeof proof.facts_required === "number" && proof.facts_required > 0)
            parts.push("Найдено контрольных фактов: " + proof.facts_found + "/" + proof.facts_required)
        if (proof.validated === false) parts.push("Проверка длинного входа не пройдена")
        if (parts.length) return parts.join(" · ")
        const exercised = tokenCount(tested)
        return [exercised ? "В рабочей задаче обработано до " + exercised : "", fallback || "Длинный вход не проверен"]
            .filter(Boolean).join(". ")
    }
    function chosenProof() {
        const proof = selectedJob.long_input_attempt || adaptiveWinner.long_context || ({})
        return selectedJob.winner_long_context_verified && proof.validated === undefined
            ? Object.assign({}, proof, {validated: true}) : proof
    }
    function comparisonText() {
        return arr(selectedJob, "context_comparison").filter(row => row.context > 0 && typeof row.seconds === "number")
            .map(row => context(row.context) + " (" + tokenCount(row.context) + ") — " + fmt(row.seconds, 2) + " с").join("  ·  ")
    }
    function profileHeadline(cfg, row) {
        const window = val(cfg, "context", row.context)
        return [window ? "Окно " + context(window) : "", cfg.managed && cfg.kv_type ? "KV " + kv(cfg.kv_type) : "",
            cfg.managed && typeof cfg.mtp === "boolean" ? (cfg.mtp ? "MTP · " + planMtp(cfg) : "MTP выкл.") : ""]
            .filter(Boolean).join("  ·  ")
    }
    function searchOutcome() {
        const job = selectedJob
        const original = val(job, "reason", "")
        const reason = original.split(/(?<=\.)\s+/).filter(part =>
            !(job.winner_long_context_verified && /^Подтверждён полезный ввод [\d ]+ токенов\.?$/.test(part))
            && !(job.largest_observed_context && /^Наибольшее выделенное окно [\d ]+ токенов\.?$/.test(part))
        ).join(" ")
        const limit = tokenCount(selectedJobPlan.resolved_max_context)
        return [reason, limit && !original.startsWith("Предел") ? "Предел подбора: " + limit : ""]
            .filter(Boolean).join("\n")
    }

    component ResultMetric: ColumnLayout {
        required property string label
        required property string value
        property color valueColor: Theme.text
        property string explanation: ""
        id: metricBlock
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        Layout.alignment: Qt.AlignTop
        spacing: 3
        Text {
            text: metricBlock.label; color: Theme.muted; font.pixelSize: 12
            Accessible.description: metricBlock.explanation
            Layout.fillWidth: true; wrapMode: Text.WordWrap
            HoverHandler { id: metricHelpHover }
            ToolTip.visible: metricHelpHover.hovered && !!metricBlock.explanation
            ToolTip.delay: 450
            ToolTip.text: metricBlock.explanation
        }
        Text {
            text: metricBlock.value; color: metricBlock.valueColor; font.pixelSize: 17; font.bold: true
            Layout.fillWidth: true; wrapMode: Text.WordWrap
        }
    }

    component ResultDetail: Text {
        visible: !!text
        color: Theme.muted
        font.pixelSize: 13
        Layout.fillWidth: true
        wrapMode: Text.WordWrap
    }

    component GpuMemorySummary: ColumnLayout {
        id: memory
        required property var row
        required property var ui
        visible: row.vram_gb != null || row.model_vram_gb != null
        Layout.fillWidth: true
        spacing: 4

        Text {
            visible: memory.row.vram_gb != null
            text: "Пиковая занятость GPU-памяти · " + memory.ui.metric(memory.row.vram_gb, " ГиБ")
                + (memory.row.device_total_gib > 0 ? " из " + memory.ui.metric(memory.row.device_total_gib, " ГиБ") : "")
            Accessible.description: "Занятость памяти всего GPU по замеру NVIDIA."
            color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap
        }
        RowLayout {
            visible: memory.row.model_vram_gb != null
            Layout.fillWidth: true; spacing: 4
            Text {
                text: (memory.row.tensor_vram_only ? "Веса на GPU" : "Память модели на GPU")
                    + " · " + memory.ui.metric(memory.row.model_vram_gb, " ГиБ")
                color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap
            }
            ParameterHelp {
                visible: memory.row.tensor_vram_only === true
                title: "Веса на GPU"
                explanation: "Это объём весов модели на GPU. Кэш экспертов, память контекста, вычислительные буферы и изображения учитываются отдельно."
            }
        }
    }
    function studyId() { let jobs=val(bridge,"experimentJobs",[]); let active=activeJobId; return jobs.some(job => job.id === active) ? active : jobs.length ? jobs[0].id : "" }
    function currentJob() { return selectedJob }
    function selectedReport() { let id=val(selectedResult(),"id",""); if (id) bridge.selectResult(id); bridge.copyExperimentReport("selected") }
    function selectedExport() { let id=val(selectedResult(),"id",""); if (id) bridge.selectResult(id); bridge.exportExperimentReport("selected") }
    function reasoningIndex() { let c=val(draft,"config",{}), mode=val(c,"reasoning","auto"), budget=Number(val(c,"reasoning_budget",0)); return mode==="off" ? 0 : mode==="auto" ? 4 : budget===2048 ? 1 : budget===4096 ? 2 : budget===8192 ? 3 : 5 }
    function reasoningAllowed(o) { return o.mode==="auto" || arr(draft,"capabilities").indexOf("reasoning")>=0 && (!o.budget || arr(draft,"capabilities").indexOf("reasoning-budget")>=0) }
    function statusLabel(s) { return s==="history" ? "Из истории" : s==="measure" ? "Проверить" : s==="unavailable" ? "Недоступно" : "Не выбрано" }
    function stateColor(s) { return s==="history" ? Theme.green : s==="measure" ? "#a97cff" : Theme.faint }
    function selectedPlan() { return val(planSelection,"key","") ? planSelection : planRows.length ? planRows[Math.min(planIndex,planRows.length-1)] : ({}) }
    function selectedResult() {
        const id = preferredResultId || (resultId && results.some(row => row.id === resultId) ? resultId : winnerId)
        return results.find(row => row.id === id) || results[0] || ({})
    }
    function openResearch(modelId, mode) {
        if (modelId && modelId !== draft.model_id) bridge.selectResearchModel(modelId)
        else bridge.ensureResearchDraft()
        if (mode === "adaptive" && modelId === val(bridge.selectedModel, "id", ""))
            bridge.setResearchOption("use_launch_config", true)
        if (mode) bridge.setResearchOption("mode", mode)
        view = "builder"
    }
    function showActiveResults() {
        const id = activeJobId
        const modelId = val(activeJob, "model_id",
            val(val(val(activeJob,"plan",{}),"base_config",{}),"model_id",
            val(val(activeJob,"config",{}),"model_id","")))
        if (modelId && modelId !== bridge.historyModelId) bridge.selectHistoryModel(modelId)
        if (id) bridge.setExperimentScope(id)
        showResults(val(activeJob,"winner_result_id",""))
    }
    function showFinishedResults() {
        if (view === "progress" && !running && !bridge.busy) showActiveResults()
    }
    function showResults(preferredId) {
        viewport.contentItem.contentY = 0
        preferredResultId = preferredId || ""
        resultId = preferredResultId || winnerId || (results.some(row => row.id === resultId) ? resultId : String(val(results[0],"id","")))
        view = "results"
        Qt.callLater(page.syncResultSelection)
    }
    readonly property var verdict: bridge.experimentVerdict || ({})
    function conclusion() {
        if (selectedJobPlan.mode === "adaptive") {
            if (!adaptiveWinner.id) return val(selectedJob, "reason", "Для выбранной цели ещё нет подтверждённого варианта.")
            const cfg = adaptiveWinner.config || ({})
            return "Для " + (selectedJobPlan.goal === "opencode" ? "OpenCode" : selectedJobPlan.goal === "documents" ? "документов" : "чата")
                + " выбран контекст " + context(val(cfg,"context",adaptiveWinner.context)) + " · " + kv(cfg.kv_type) + " · MTP " + planMtp(cfg)
                + (selectedJob.winner_reason ? ". " + selectedJob.winner_reason : ".")
        }
        let winner = page.verdict.speed
        if (winner && winner.comparable_count > 1)
            return "Наибольшая измеренная скорость генерации: " + page.context(winner.context) + " · "
                    + page.kv(winner.kv_type) + " · MTP " + page.planMtp(winner)
                    + " · " + host.metric(winner.decode_tps, " ток/с") + " при генерации."
        if (winner) return "Есть один сопоставимый замер. Для вывода о лучшей конфигурации нужен ещё один вариант."
        return "Замеры показывают скорость каждой конфигурации. Для сравнения нужны сопоставимые сценарии."
    }
    function timingConclusion(row) {
        let input = row.prefill_seconds, output = row.decode_seconds
        if (!(input > 0) || !(output > 0)) return ""
        let share = Math.round(100 * input / (input + output))
        return "Обработка входа заняла " + share + "% времени вычислений."
    }
    function start() { if (!ready) return; bridge.startExperiment() }
    Component.onCompleted: { bridge.ensureResearchDraft(); if (running) view="progress" }
    onPreviewChanged: planSelection=({})
    onResultsChanged: {
        if (results.length) {
            if (preferredResultId && results.some(row => row.id === page.preferredResultId))
                resultId = preferredResultId
            else if (!results.some(row => row.id === page.resultId))
                resultId = String(results[0].id)
            Qt.callLater(page.syncResultSelection)
        }
    }
    function syncResultSelection() {
        if (page.view === "results" && page.resultId !== page.val(bridge.selectedResult,"id","")
                && page.results.some(row => row.id === page.resultId))
            bridge.selectResult(page.resultId)
    }
    onVisibleChanged: if (visible && view !== "results") bridge.ensureResearchDraft()
    onViewChanged: {
        if (view === "builder") {
            bridge.ensureResearchDraft()
            if (draft.model_id && draft.model_id !== bridge.historyModelId) bridge.selectHistoryModel(draft.model_id)
        }
    }
    onRunningChanged: if (running) {
        jobStartedAt = Date.now(); clockNow = jobStartedAt
        view = "progress"
    }
    Connections {
        target: page.bridge
        function onChanged() {
            if (page.view === "progress" && !page.bridge.busy && !page.running && page.activeJobId)
                Qt.callLater(page.showFinishedResults)
        }
    }

    ScrollView {
        id: viewport
        anchors.fill: parent
        clip: true
        ScrollBar.horizontal.policy: ScrollBar.AsNeeded
        contentWidth: body.width + 2 * Theme.pagePadding
        ColumnLayout {
            id: body
            x: Theme.pagePadding
            width: Math.max(page.view === "plan" ? 780 : 505,
                            page.width - 2 * Theme.pagePadding - 12)
            spacing: 12
            Item { Layout.preferredHeight: 3 }
            StudioButton { visible: page.view==="plan"; text: "К параметрам"; iconName: "arrow-left"; subtle: true; onClicked: page.view="builder" }
            ColumnLayout { spacing: 2
                Text { text: page.view==="plan" ? "План измерений" : page.view==="results" ? "Результаты" : page.view==="progress" ? "Текущий тест" : "Подбор настроек"; color: Theme.text; font.pixelSize: 28; font.bold: true }
                Text {
                    visible: page.view === "plan" || page.view === "results"
                    text: page.view==="results" ? "Сравните конфигурации и выберите подходящую для запуска."
                        : "Проверьте сочетания и источники результатов."
                    color: Theme.muted; font.pixelSize: 13; Layout.fillWidth: true; wrapMode: Text.WordWrap
                }
            }
            QuickBenchmark {
                bridge: page.bridge; host: page.host; Layout.fillWidth: true
                visible: !!test.status && (active || page.view !== "results" || page.resultId !== result.id)
            }
            RowLayout { Layout.fillWidth: true; spacing: 12
                Button { id: builderTab; objectName: "newExperimentTab"; text: "Новое исследование"; Layout.preferredWidth: 164; Layout.preferredHeight: 36; onClicked: page.view="builder"
                    contentItem: Text { text: builderTab.text; color: page.view==="builder" ? Theme.text : Theme.muted; font.pixelSize: 14; font.bold: page.view==="builder"; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter }
                    background: Item { Rectangle { anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom; height: 3; color: "#8e63ff"; visible: page.view==="builder" } }
                }
                Button { id: resultsTab; objectName: "experimentResultsTab"; text: "Результаты"; Layout.preferredWidth: 112; Layout.preferredHeight: 36; onClicked: page.showResults()
                    contentItem: Text { text: resultsTab.text; color: page.view==="results" ? Theme.text : Theme.muted; font.pixelSize: 14; font.bold: page.view==="results"; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter }
                    background: Item { Rectangle { anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom; height: 3; color: "#8e63ff"; visible: page.view==="results" } }
                }
                StudioButton { visible: page.running && page.view !== "progress"; text: "Текущий прогресс"; primary: page.view==="progress"; onClicked: page.view="progress" }
                Item { Layout.fillWidth: true }
                StudioButton { objectName: "researchJobsButton"; visible: page.view !== "progress"; text: "Задания"; iconName: "database"; onClicked: jobsDialog.open() }
            }
            StudioCard { visible: page.view!=="progress" && page.view!=="results"; Layout.fillWidth: true; Layout.preferredHeight: 62
                RowLayout { anchors.fill: parent; anchors.margins: 11; spacing: 12
                    SearchSelect { Layout.preferredWidth: Math.min(295, body.width * 0.34); entries: (bridge.models || []).filter(model => model.available && model.testable !== false)
                        selectedId: String(page.val(page.draft,"model_id",""))
                        placeholder: "Выберите модель"; iconName: "cube"
                        onSelected: id => bridge.selectResearchModel(id) }
                    Rectangle { visible: body.width >= 610; Layout.preferredWidth: 1; Layout.fillHeight: true; color: Theme.border }
                    ColumnLayout {
                        readonly property var cfg: page.draft.config || ({})
                        id: conditions
                        Layout.fillWidth: true; Layout.minimumWidth: 0; spacing: 2
                        Text {
                            text: page.val(conditions.cfg, "runtime_name", "Авто")
                            Layout.fillWidth: true; visible: body.width >= 610
                            color: Theme.text; font.pixelSize: 13; elide: Text.ElideRight
                        }
                        Text {
                            text: "Рассуждения " + ({auto: "авто", on: "вкл.", off: "выкл."}[conditions.cfg.reasoning] || "авто")
                                + "  ·  " + (conditions.cfg.mmproj ? "С изображениями" : "Только текст")
                                + "  ·  Слои GPU " + (Number(conditions.cfg.gpu_layers) === 99 ? "авто" : page.val(conditions.cfg, "gpu_layers", "авто"))
                            visible: body.width >= 610; Layout.fillWidth: true
                            color: Theme.muted; font.pixelSize: 12; elide: Text.ElideRight
                        }
                    }
                    StudioButton { text: "Условия"; iconName: "settings"; subtle: true; onClicked: conditionsDialog.open() }
                }
            }
            RowLayout {
                visible: page.view === "builder"
                StudioButton { text: "Автоподбор"; primary: page.adaptive; onClicked: bridge.setResearchOption("mode", "adaptive") }
                StudioButton { text: "Ручной режим"; primary: !page.adaptive; onClicked: bridge.setResearchOption("mode", "manual") }
            }
            AdaptiveResearch { page: page; visible: page.view==="builder" && page.adaptive }
            GridLayout { id: manualGrid; visible: page.view==="builder" && !page.adaptive
                Layout.fillWidth: true; columns: body.width < 750 ? 1 : 2; columnSpacing: 12; rowSpacing: 12
                StudioCard { Layout.fillWidth: true; Layout.preferredWidth: 650; Layout.preferredHeight: Math.max(498,builderContent.implicitHeight+30)
                    ColumnLayout { id: builderContent; anchors.fill: parent; anchors.margins: 15; spacing: 7
                        Text { text: "Конструктор эксперимента"; color: Theme.text; font.pixelSize: 20; font.bold: true }
                        Text { text: "Что сравнить"; color: Theme.text; font.pixelSize: 15; font.bold: true }
                        ColumnLayout { Layout.fillWidth: true; spacing: 0
                            Repeater { model: [
                                {key:"contexts",label:"Контекст",choices:page.contextChoices()},
                                {key:"kv_types",label:"Память контекста",choices:[{text:"F16",value:"f16"},{text:"Q8",value:"q8_0"},{text:"Q4",value:"q4_0"}]},
                                {key:"mtp_variants",label:"Ускорение MTP",choices:[{text:"Выкл.",value:0},{text:"Draft 1",value:1},{text:"Draft 2",value:2},{text:"Draft 4",value:4}]}
                            ]
                                delegate: Rectangle { id: optionRow; required property var modelData; Layout.fillWidth: true; Layout.preferredHeight: Math.max(59,choiceFlow.childrenRect.height+16); color: Theme.panel2; border.color: Theme.border
                                    property var selected: page.arr(page.draft,modelData.key)
                                    function label(v) { return modelData.key==="contexts" ? page.context(v) : modelData.key==="kv_types" ? page.kv(v) : page.mtp(v) }
                                    RowLayout { anchors.fill: parent; anchors.margins: 8; spacing: 7
                                        Text { text: optionRow.modelData.label; color: Theme.text; font.pixelSize: 12; font.bold: true; Layout.preferredWidth: 130 }
                                        Flow { id: choiceFlow; Layout.fillWidth: true; spacing: 4
                                            Repeater { model: optionRow.selected
                                                delegate: Rectangle { required property var modelData; width: tag.implicitWidth+18; height: 27; radius: 4; color: Theme.violet2; border.color: Theme.violet
                                                    Text { id: tag; anchors.centerIn: parent; text: optionRow.label(modelData)+" ×"; color: Theme.text; font.pixelSize: 11 }
                                                    MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: { let a=optionRow.selected.slice(); let i=a.indexOf(modelData); if (i>=0 && a.length>1) { a.splice(i,1); page.bridge.setResearchOption(optionRow.modelData.key,a) } } }
                                                }
                                            }
                                        }
                                        Text { text: optionRow.selected.length+" знач."; color: Theme.muted; font.pixelSize: 11 }
                                        StudioButton { objectName: "researchEdit"+optionRow.modelData.key; text: "Изменить"; subtle: true; buttonHeight: 29; onClicked: chooser.open() }
                                    }
                                    Popup { id: chooser; objectName: "researchChoicePopup"+optionRow.modelData.key; x: Math.max(0,optionRow.width-width); y: optionRow.height+3; width: 260; padding: 11; closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
                                        background: Rectangle { color: Theme.panel2; border.color: Theme.violet; radius: 6 }
                                        contentItem: ColumnLayout { spacing: 4
                                            Text { text: optionRow.modelData.label; color: Theme.text; font.bold: true }
                                            Repeater { model: optionRow.modelData.choices
                                                delegate: ResearchCheck { required property var modelData; text: modelData.text; checked: optionRow.selected.indexOf(modelData.value)>=0
                                                    enabled: checked || optionRow.modelData.key==="contexts" || optionRow.modelData.key==="kv_types" && (modelData.value==="f16" || page.arr(page.draft,"capabilities").indexOf("kv-cache")>=0) || optionRow.modelData.key==="mtp_variants" && (modelData.value===0 || page.arr(page.draft,"capabilities").indexOf("mtp")>=0)
                                                    onClicked: { let a=optionRow.selected.slice(); let i=a.indexOf(modelData.value); if (checked && i<0) a.push(modelData.value); if (!checked && i>=0 && a.length>1) a.splice(i,1); page.bridge.setResearchOption(optionRow.modelData.key,a) }
                                                }
                                            }
                                            RowLayout { Layout.fillWidth: true; visible: optionRow.modelData.key!=="kv_types"
                                                TextField { id: customValue; Layout.fillWidth: true; placeholderText: optionRow.modelData.key==="contexts" ? "Токены" : "Draft 1–32"; validator: IntValidator { bottom: 1; top: optionRow.modelData.key==="contexts" ? Number(page.val(page.draft,"model_context_limit",2097152)) : 32 } }
                                                StudioButton { text: "+"; buttonHeight: 28; enabled: customValue.acceptableInput && (optionRow.modelData.key==="contexts" || page.arr(page.draft,"capabilities").indexOf("mtp")>=0); onClicked: { let a=optionRow.selected.slice(); let n=Number(customValue.text); if (a.indexOf(n)<0) { a.push(n); a.sort(function(x,y){return x-y}); page.bridge.setResearchOption(optionRow.modelData.key,a) } customValue.text="" } }
                                            }
                                            Text { visible: optionRow.modelData.key==="mtp_variants" && page.arr(page.draft,"capabilities").indexOf("mtp")<0; text: page.val(page.draft,"mtp_reason","MTP недоступен для модели."); color: Theme.muted; font.pixelSize: 11; wrapMode: Text.WordWrap; Layout.fillWidth: true }
                                        }
                                    }
                                }
                            }
                        }
                        Text { text: "Одно значение фиксируем. Несколько — сравниваем все сочетания."; color: Theme.faint; font.pixelSize: 11 }
                        Text { text: "Что проверить"; color: Theme.text; font.pixelSize: 15; font.bold: true }
                        ResearchCheck { text: "Агентский сценарий"; checked: page.val(page.val(page.draft,"checks",{}),"speed",true); onClicked: bridge.setResearchOption("checks",{speed:checked,long_context:page.val(page.val(page.draft,"checks",{}),"long_context",true)}) }
                        Text { text: "6 ходов · история 4–24K · меньше секунд — лучше"; color: Theme.muted; font.pixelSize: 11; Layout.leftMargin: 36 }
                        ResearchCheck { text: "Работа на полном контексте"; checked: page.val(page.val(page.draft,"checks",{}),"long_context",true); onClicked: bridge.setResearchOption("checks",{speed:page.val(page.val(page.draft,"checks",{}),"speed",true),long_context:checked}) }
                        Text { text: "Длинный вход без усечения"; color: Theme.muted; font.pixelSize: 11; Layout.leftMargin: 36 }
                        Item { Layout.fillHeight: true }
                        Rectangle { Layout.fillWidth: true; Layout.preferredHeight: 1; color: Theme.border }
                        RowLayout { Layout.fillWidth: true
                            StudioIcon { name: "settings" }
                            Text { text: "Повторов на вариант: " + page.val(page.draft,"runs",1); color: Theme.muted; font.pixelSize: 11; Layout.fillWidth: true }
                            StudioButton { text: "Изменить"; subtle: true; buttonHeight: 29; onClicked: conditionsDialog.open() }
                        }
                    }
                }
                StudioCard { Layout.preferredWidth: body.width < 830 ? 302 : 330; Layout.fillWidth: manualGrid.columns === 1; Layout.preferredHeight: 498
                    ColumnLayout { anchors.fill: parent; anchors.margins: 15; spacing: 11
                        Text { text: "План исследования"; color: Theme.text; font.pixelSize: 19; font.bold: true }
                        Text { text: page.ready ? "Конфигураций: " + page.val(page.preview,"total",0) : page.val(page.preview,"status","")==="error" ? "Проверьте параметры" : "Сверяем с историей…"; color: page.val(page.preview,"status","")==="error" ? Theme.red : "#a97cff"; font.pixelSize: 22; font.bold: true; Layout.fillWidth: true; wrapMode: Text.WordWrap }
                        Text { text: "Окна: " + page.arr(page.draft,"contexts").length + "  ·  Форматы KV: " + page.arr(page.draft,"kv_types").length + "  ·  MTP: " + page.arr(page.draft,"mtp_variants").length; color: Theme.muted; font.pixelSize: 12; wrapMode: Text.WordWrap; Layout.fillWidth: true }
                        Repeater { model: [{label:"Уже проверены",key:"known",icon:"check"},{label:"Нужно дополнить",key:"supplement",icon:"refresh"},{label:"Новые",key:"new",icon:"plus"}]
                            delegate: RowLayout { required property var modelData; Layout.fillWidth: true; spacing: 9
                                StudioIcon { name: modelData.icon; width: 17; height: 17 }
                                Text { text: page.val(page.preview,modelData.key,"—"); color: Theme.text; font.pixelSize: 16; font.bold: true; Layout.preferredWidth: 22 }
                                Text { text: modelData.label; color: Theme.muted; font.pixelSize: 12; Layout.fillWidth: true }
                            }
                        }
                        Rectangle { Layout.fillWidth: true; Layout.preferredHeight: 1; color: Theme.border }
                        Text { text: "Осталось выполнить"; color: Theme.muted; font.pixelSize: 12; font.bold: true }
                        Text { text: "Агентских сценариев: " + page.val(page.preview,"speed_checks","—"); color: Theme.text; font.pixelSize: 12 }
                        Text { text: "Проверок длинного входа: " + page.val(page.preview,"long_checks","—"); color: Theme.text; font.pixelSize: 12 }
                        StudioButton { text: "Посмотреть план →"; subtle: true; enabled: page.ready && page.planRows.length>0; onClicked: page.view="plan" }
                        Item { Layout.fillHeight: true }
                        ResearchCheck { text: "Использовать готовые результаты"; checked: page.val(page.draft,"skip_existing",true); onClicked: bridge.setResearchOption("skip_existing",checked) }
                        Text { visible: page.arr(page.preview,"warnings").length>0; text: page.arr(page.preview,"warnings").join("\n"); color: Theme.muted; font.pixelSize: 11; wrapMode: Text.WordWrap; Layout.fillWidth: true }
                        Text { text: page.ready ? "Готовые результаты сохраняются автоматически." : page.val(page.preview,"status","")==="error" ? page.val(page.preview,"error","Ошибка расчёта") : "Ожидайте расчёта плана перед запуском."; color: Theme.muted; font.pixelSize: 11; wrapMode: Text.WordWrap; Layout.fillWidth: true }
                        StudioButton { objectName: "startExperimentButton"; Layout.fillWidth: true; text: !page.ready ? "План ещё не готов" : page.allKnown ? "Посмотреть результаты" : "Запустить проверки (" + page.val(page.preview,"checks_total",0) + ")"; iconName: page.allKnown ? "chart-bar" : "player-play"; primary: true; enabled: page.ready && !bridge.busy && (page.allKnown || Number(page.val(page.preview,"checks_total",0))>0); onClicked: page.start() }
                    }
                }
            }
            RowLayout { visible: page.view==="plan"; Layout.fillWidth: true; spacing: 11
                ColumnLayout { Layout.fillWidth: true; spacing: 8
                    Text { text: page.val(page.draft,"model_name","Модель")+"  •  "+page.val(page.preview,"total",0)+" конфигураций  •  "+page.val(page.preview,"checks_total",0)+" новых проверок"; color: Theme.muted; font.pixelSize: 14 }
                    RowLayout {
                        StudioButton { text: "Все "+page.planRows.length; primary: page.planFilter==="all"; subtle: page.planFilter!=="all"; buttonHeight: 29; onClicked: page.planFilter="all" }
                        StudioButton { text: "Требуют проверки"; primary: page.planFilter==="pending"; subtle: page.planFilter!=="pending"; buttonHeight: 29; onClicked: page.planFilter="pending" }
                    }
                    StudioCard { Layout.fillWidth: true; Layout.preferredHeight: 445
                        ColumnLayout { anchors.fill: parent; anchors.margins: 7; spacing: 0
                            Rectangle { Layout.fillWidth: true; Layout.preferredHeight: 34; color: Theme.panel2
                                RowLayout { anchors.fill: parent; anchors.leftMargin: 8; spacing: 6
                                    Text { text: "Контекст"; color: Theme.muted; Layout.preferredWidth: 70; font.pixelSize: 11 }
                                    Text { text: "Память"; color: Theme.muted; Layout.preferredWidth: 65; font.pixelSize: 11 }
                                    Text { text: "MTP"; color: Theme.muted; Layout.preferredWidth: 75; font.pixelSize: 11 }
                                    Text { text: "Сценарий, с"; color: Theme.muted; Layout.fillWidth: true; font.pixelSize: 11 }
                                    Text { text: "Длинный вход"; color: Theme.muted; Layout.fillWidth: true; font.pixelSize: 11 }
                                }
                            }
                            ListView { Layout.fillWidth: true; Layout.fillHeight: true; clip: true; ScrollBar.vertical: ScrollBar {} model: page.planFilter==="all" ? page.planRows : page.planRows.filter(function(r){return r.speed_status==="measure" || r.long_status==="measure"})
                                delegate: Rectangle { required property var modelData; required property int index; width: ListView.view.width; height: 32; color: page.val(page.selectedPlan(),"key","")===page.val(modelData,"key","") ? Theme.violet2 : index%2 ? Theme.panel2 : "transparent"
                                    RowLayout { anchors.fill: parent; anchors.leftMargin: 8; spacing: 6
                                        Text { text: page.context(modelData.context); color: Theme.text; Layout.preferredWidth: 70; font.pixelSize: 12 }
                                        Text { text: page.kv(modelData.kv_type); color: Theme.text; Layout.preferredWidth: 65; font.pixelSize: 12 }
                                        Text { text: page.planMtp(modelData); color: Theme.text; Layout.preferredWidth: 75; font.pixelSize: 12 }
                                        Text { text: "●  "+page.statusLabel(modelData.speed_status); color: page.stateColor(modelData.speed_status); Layout.fillWidth: true; font.pixelSize: 11 }
                                        Text { text: "●  "+page.statusLabel(modelData.long_status); color: page.stateColor(modelData.long_status); Layout.fillWidth: true; font.pixelSize: 11 }
                                    }
                                    MouseArea { anchors.fill: parent; onClicked: { page.planIndex=index; page.planSelection=modelData } }
                                }
                            }
                        }
                    }
                }
                StudioCard { Layout.preferredWidth: 295; Layout.preferredHeight: 515
                    ColumnLayout { anchors.fill: parent; anchors.margins: 14; spacing: 11
                        Text { text: page.context(page.val(page.selectedPlan(),"context",0))+"  •  "+page.kv(page.val(page.selectedPlan(),"kv_type",""))+"  •  "+page.planMtp(page.selectedPlan()); color: Theme.text; font.pixelSize: 17; font.bold: true }
                        Text { text: "Сценарий: "+page.statusLabel(page.val(page.selectedPlan(),"speed_status","off")); color: page.stateColor(page.val(page.selectedPlan(),"speed_status","off")); font.pixelSize: 13 }
                        Text { text: "Длинный вход: "+page.statusLabel(page.val(page.selectedPlan(),"long_status","off")); color: page.stateColor(page.val(page.selectedPlan(),"long_status","off")); font.pixelSize: 13 }
                        Text { text: page.val(page.selectedPlan(),"speed_status","")==="history" ? "Сопоставимый замер сценария найден в истории." : "Будет выполнен новый замер при выбранных условиях."; color: Theme.muted; font.pixelSize: 12; wrapMode: Text.WordWrap; Layout.fillWidth: true }
                        Rectangle { Layout.fillWidth: true; Layout.preferredHeight: 1; color: Theme.border }
                        Text { text: "Общие условия"; color: Theme.text; font.pixelSize: 13; font.bold: true }
                        Text { text: "Среда: "+page.val(page.val(page.draft,"config",{}),"runtime_name","—")+"\nРассуждение: "+page.val(page.val(page.draft,"config",{}),"reasoning","Auto")+"\nGPU: "+page.val(page.val(page.draft,"config",{}),"gpu_layers","Auto"); color: Theme.muted; font.pixelSize: 12; lineHeight: 1.4 }
                        Rectangle { Layout.fillWidth: true; Layout.preferredHeight: 1; color: Theme.border }
                        Text { text: page.val(page.preview,"speed_checks",0)+" агентских сценариев  •  "+page.val(page.preview,"long_checks",0)+" проверок длинного входа"; color: Theme.muted; font.pixelSize: 12; wrapMode: Text.WordWrap; Layout.fillWidth: true }
                        Item { Layout.fillHeight: true }
                        StudioButton { Layout.fillWidth: true; primary: true; enabled: page.ready && !bridge.busy; text: page.allKnown ? "Посмотреть результаты" : "Запустить проверки (" + page.val(page.preview,"checks_total",0) + ")"; iconName: "player-play"; onClicked: page.start() }
                        StudioButton { Layout.fillWidth: true; text: "Вернуться к параметрам"; onClicked: page.view="builder" }
                    }
                }
            }
            StudioCard { visible: page.view==="progress"; Layout.fillWidth: true; Layout.preferredHeight: progressContent.implicitHeight + 40
                ColumnLayout { id: progressContent; width: parent.width - 40; x: 20; y: 20; spacing: 10
                    Text { text: page.activeJob.stage ? ({
                        baseline: "Базовый замер", moe_cache: "Сравнение кэша экспертов на GPU",
                        acceleration: "Проверка ускорения", kv: "Сравнение памяти контекста",
                        context: "Поиск рабочего контекста", placement: "Проверка размещения слоёв",
                        confirmation: "Повторная проверка финалиста", long_input: "Проверка длинного ввода",
                        restoring: "Восстанавливаем исходную сессию"
                    })[page.activeJob.stage] || "Проверяем конфигурацию" : "Проверяем конфигурацию"; color: Theme.text; font.pixelSize: 20; font.bold: true }
                    Text {
                        text: page.val(page.activeJob,"reason",page.val(page.activeJob,"phase","Подготовка"))
                        color: Theme.muted; font.pixelSize: 14; Layout.fillWidth: true; wrapMode: Text.WordWrap
                    }
                    Text {
                        property var cfg: page.val(bridge.research,"config",{})
                        visible: !!cfg.context
                        text: "Запрашиваемое окно " + page.context(cfg.context) + " · " + page.kv(cfg.kv_type) + " · MTP " + page.planMtp(cfg)
                        color: Theme.text; font.pixelSize: 14
                    }
                    Text {
                        visible: page.activeJob.stage === "long_input" && page.activeJob.target_input_tokens > 0
                        text: "Целевой объём истории в этом замере: " + page.tokenCount(page.activeJob.target_input_tokens)
                        color: Theme.text; Layout.fillWidth: true; wrapMode: Text.WordWrap
                    }
                    Text {
                        readonly property real age: Math.max(0, page.clockNow / 1000 - (page.activeJob.estimate_at || page.clockNow / 1000))
                        visible: page.activeJob.scope === "adaptive"
                        text: "Прошло " + page.durationLabel((page.clockNow - page.jobStartedAt) / 1000)
                            + (page.activeJob.stage === "restoring" ? "" : page.activeJob.estimate_max_seconds > age
                               ? "  ·  Осталось " + page.estimateRange(page.activeJob, age) : "  ·  Уточним время после текущего шага")
                            + (page.activeJob.budget_seconds ? "  ·  Лимит задания " + page.durationLabel(page.activeJob.budget_seconds) : "")
                        color: Theme.text; font.pixelSize: 13; Layout.fillWidth: true; wrapMode: Text.Wrap
                    }
                    RowLayout {
                        id: progressSummary
                        Layout.fillWidth: true; spacing: 16
                        readonly property var finished: page.arr(page.activeJob, "results")
                        readonly property int reused: finished.filter(row => row.reused).length
                        readonly property var latest: finished.slice().reverse().find(row =>
                            !row.reused && row.status === "completed" && row.decode_tps > 0) || ({})
                        ResultMetric { label: "Новых результатов"; value: String(progressSummary.finished.length - progressSummary.reused) }
                        ResultMetric { label: "Из истории"; value: String(progressSummary.reused) }
                        ResultMetric {
                            visible: !!progressSummary.latest.id
                            label: "Последняя генерация · " + page.context(progressSummary.latest.context)
                            value: page.host.metric(progressSummary.latest.decode_tps, " ток/с")
                            explanation: "Скорость выдачи токенов в последнем завершённом замере без времени на чтение входа."
                            Layout.preferredWidth: 210
                        }
                    }
                    Text { visible: !!bridge.research.detail; text: bridge.research.detail || ""; color: Theme.text; font.pixelSize: 13 }
                    ProgressBar { Layout.fillWidth: true; indeterminate: !page.activeJob.total || page.activeJob.scope === "adaptive"; from: 0; to: 1; value: Math.max(0,Math.min(1,Number(page.val(bridge.research,"progress",0)))) }
                    Text { text: "Замеры сохраняются автоматически. После остановки можно продолжить из раздела «Задания»."; color: Theme.muted; font.pixelSize: 13; wrapMode: Text.WordWrap; Layout.fillWidth: true }
                    RowLayout { StudioButton { text: "Промежуточные результаты"; iconName: "chart-bar"; enabled: page.arr(page.activeJob,"results").length > 0; onClicked: page.showActiveResults() } StudioButton { text: "Задания"; iconName: "database"; onClicked: jobsDialog.open() } Item { Layout.fillWidth: true } StudioButton { text: "Остановить"; danger: true; iconName: "x"; onClicked: stopDialog.open() } }
                }
            }
            ColumnLayout { visible: page.view==="results"; Layout.fillWidth: true; spacing: 10
                StudioCard {
                    id: resultScope
                    Layout.fillWidth: true
                    implicitHeight: resultFilters.implicitHeight + 16
                    GridLayout {
                        id: resultFilters
                        x: 8; y: 8; width: parent.width - 16
                        columns: width >= 620 ? 2 : 1
                        columnSpacing: 12; rowSpacing: 4
                        SearchSelect {
                            Layout.preferredWidth: 205
                            entries: bridge.models || []
                            selectedId: bridge.historyModelId
                            placeholder: "Выберите модель"; iconName: "cube"
                            onSelected: id => bridge.selectHistoryModel(id)
                        }
                        RowLayout {
                            Layout.fillWidth: true; spacing: 9
                            RadioButton { text: "Это исследование"; checked: page.val(bridge,"experimentScope","model")!=="model"; enabled: !!page.studyId(); onClicked: bridge.setExperimentScope(page.studyId()) }
                            RadioButton { text: "Все результаты модели"; checked: page.val(bridge,"experimentScope","model")==="model"; onClicked: bridge.setExperimentScope("model") }
                            Item { Layout.fillWidth: true }
                            Text {
                                text: "Замеров: " + page.results.length + (page.val(page.currentJob(),"errors_count",0)>0
                                    ? " · с ошибкой: " + page.currentJob().errors_count : "")
                                color: page.val(page.currentJob(),"errors_count",0)>0 ? Theme.red : Theme.muted
                                font.pixelSize: 12
                            }
                        }
                    }
                }
                ResultDetail {
                    visible: !page.adaptiveWinner.id && (page.selectedJob.partial === true || (page.selectedJob.summary || {}).partial === true)
                    text: "Частичный результат. Завершённые замеры сохранены."
                }
                StudioCard {
                    id: currentCandidateCard
                    readonly property var candidate: page.currentWindowCandidate
                    visible: !!candidate.id
                    Layout.fillWidth: true
                    implicitHeight: currentCandidateBody.implicitHeight + 28
                    ColumnLayout {
                        id: currentCandidateBody
                        x: 16; y: 14; width: parent.width - 32; spacing: 10
                        Text { text: "Актуальный предварительный профиль OpenCode"; color: Theme.text; font.pixelSize: 19; font.bold: true; Layout.fillWidth: true; wrapMode: Text.WordWrap }
                        Text { text: page.profileHeadline(currentCandidateCard.candidate.config || ({}), currentCandidateCard.candidate); color: Theme.text; font.pixelSize: 16; font.bold: true }
                        RowLayout {
                            Layout.fillWidth: true
                            ResultMetric { label: "Генерация"; value: host.metric(currentCandidateCard.candidate.decode_tps, " ток/с") }
                            ResultMetric {
                                label: "Задача с инструментом"; value: host.metric(currentCandidateCard.candidate.scenario_seconds, " с")
                                explanation: "Время короткой задачи OpenCode с вызовом инструмента и ответом на его результат."
                            }
                        }
                        ResultDetail { text: "Профиль пересчитан по сохранённым замерам. В прежнем исследовании проверка истории не подтвердила профиль." }
                        Flow {
                            Layout.fillWidth: true; spacing: 8
                            StudioButton {
                                objectName: "launchCurrentWindowCandidateButton"
                                text: "Запустить в OpenCode"; primary: true
                                enabled: !bridge.busy && currentCandidateCard.candidate.status === "completed"
                                onClicked: bridge.launchResult(currentCandidateCard.candidate.id, "opencode")
                            }
                            StudioButton {
                                objectName: currentCandidateCard.visible ? "adaptiveResultDetailsButton" : ""
                                text: page.resultDetails ? "Скрыть детали и прежний профиль" : "Детали и прежний профиль"
                                subtle: true; onClicked: page.resultDetails = !page.resultDetails
                            }
                        }
                        ResultDetail {
                            visible: page.resultDetails && !!text
                            text: page.savedProfile(currentCandidateCard.candidate.config || ({}), currentCandidateCard.candidate)
                        }
                    }
                }
                StudioCard {
                    id: winnerCard
                    readonly property var cfg: page.adaptiveWinner.config || ({})
                    readonly property var proof: page.chosenProof()
                    readonly property bool verifiedHistory: proof.validated === true
                    readonly property var verifiedInput: page.val(proof, "accepted_tokens", page.selectedJob.winner_long_context_accepted_tokens)
                    readonly property int deepInput: page.selectedJob.deep_verified_input || 0
                    readonly property bool showDeepInput: deepInput > (verifiedHistory ? verifiedInput || 0 : 0)
                    readonly property bool previous: !!page.currentWindowCandidate.id
                    readonly property var decisions: page.arr(page.selectedJob, "decision_items")
                    visible: !!page.adaptiveWinner.id && (!previous || page.resultDetails)
                    Layout.fillWidth: true
                    implicitHeight: choiceBody.implicitHeight + 28

                    ColumnLayout {
                        id: choiceBody
                        x: 16; y: 14; width: parent.width - 32; spacing: 11
                        Text {
                            text: !page.openCodeResult ? "Подходящий профиль"
                                : winnerCard.previous ? "Прежний предварительный профиль OpenCode"
                                : !winnerCard.verifiedHistory ? "Предварительный профиль OpenCode"
                                : page.interactiveOpenCode ? "Подобранный профиль OpenCode" : "Сохранённый профиль OpenCode"
                            color: Theme.text; font.pixelSize: 19; font.bold: true
                            Layout.fillWidth: true; wrapMode: Text.WordWrap
                        }
                        Text {
                            text: page.profileHeadline(winnerCard.cfg, page.adaptiveWinner)
                            font.pixelSize: 16; font.bold: true; color: Theme.text
                            Layout.fillWidth: true; wrapMode: Text.WordWrap
                        }
                        ResultDetail {
                            visible: page.openCodeResult && !page.interactiveOpenCode
                            text: "Замер сохранён по прежней методике."
                        }
                        GridLayout {
                            Layout.fillWidth: true; columnSpacing: 14; rowSpacing: 8
                            columns: choiceBody.width >= 600 ? 3 : 2
                            ResultMetric { label: "Генерация"; value: host.metric(page.adaptiveWinner.decode_tps, " ток/с") }
                            ResultMetric {
                                label: page.openCodeResult ? "Задача с инструментом" : "Вся задача"
                                value: host.metric(page.adaptiveWinner.scenario_seconds, " с")
                                explanation: page.interactiveOpenCode ? "Время короткой задачи OpenCode с вызовом инструмента и ответом на его результат." : ""
                            }
                            ResultMetric {
                                visible: page.openCodeResult || winnerCard.verifiedHistory
                                label: page.openCodeResult ? "Факты найдены в истории" : "Проверенный вход"
                                value: winnerCard.showDeepInput ? page.tokenCount(winnerCard.deepInput)
                                    : winnerCard.verifiedHistory ? page.tokenCount(winnerCard.verifiedInput) || "Подтверждена"
                                    : "Не подтверждена"
                                valueColor: winnerCard.verifiedHistory || winnerCard.showDeepInput ? Theme.green : Theme.text
                                explanation: winnerCard.showDeepInput ? "В длинной сессии с этими настройками модель нашла все три факта на указанной глубине."
                                    : page.openCodeResult
                                    ? "Объём истории, при котором профиль извлёк контрольные факты."
                                        + (winnerCard.proof.facts_required > 0 && typeof winnerCard.proof.facts_found === "number"
                                            ? " Найдено: " + winnerCard.proof.facts_found + "/" + winnerCard.proof.facts_required + "." : "")
                                    : ""
                            }
                        }
                        Flow {
                            Layout.fillWidth: true; spacing: 8
                            StudioButton {
                                objectName: "launchAdaptiveWinnerButton"
                                primary: !winnerCard.previous; subtle: winnerCard.previous
                                enabled: !bridge.busy && page.adaptiveWinner.status === "completed"
                                text: winnerCard.previous ? "Запустить прежний профиль"
                                    : page.openCodeResult ? "Запустить в OpenCode" : "Запустить и открыть чат"
                                onClicked: bridge.launchResult(page.adaptiveWinner.id, page.openCodeResult ? "opencode" : "chat")
                            }
                            StudioButton {
                                objectName: "openDeepSessionButton"
                                visible: page.openCodeResult && !winnerCard.previous
                                    && (page.selectedJob.deep_session_supported === true || !!(page.selectedJob.deep_session || {}).result_id)
                                text: (page.selectedJob.deep_session || {}).result_id ? "Результат длинной сессии" : "Проверить длинную сессию"
                                subtle: true
                                onClicked: deepSessionDialog.show(page.winnerId, page.selectedJob.deep_session, page.selectedJob.deep_session_supported === true)
                            }
                            StudioButton {
                                objectName: winnerCard.previous ? "" : "adaptiveResultDetailsButton"
                                visible: !winnerCard.previous
                                text: page.resultDetails ? "Скрыть детали" : "Детали исследования"
                                subtle: true; onClicked: page.resultDetails = !page.resultDetails
                            }
                        }
                        ColumnLayout {
                            objectName: "adaptiveDecisionSummary"
                            visible: winnerCard.decisions.length > 0
                            Layout.fillWidth: true; spacing: 9
                            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.border }
                            RowLayout {
                                Layout.fillWidth: true; spacing: 12
                                Text {
                                    text: "Почему эти настройки"
                                    font.bold: true; font.pixelSize: 16; color: Theme.text
                                }
                                Text {
                                    text: "Короткая задача с инструментом"
                                    color: Theme.muted; font.pixelSize: 12; Layout.fillWidth: true
                                    horizontalAlignment: Text.AlignRight; wrapMode: Text.WordWrap
                                }
                            }
                            Repeater {
                                model: winnerCard.decisions
                                delegate: RowLayout {
                                    id: decision
                                    required property var modelData
                                    Layout.fillWidth: true; spacing: 12
                                    RowLayout {
                                        Layout.alignment: Qt.AlignTop
                                        Layout.minimumWidth: 144; Layout.maximumWidth: 144
                                        spacing: 4
                                        Text {
                                            text: decision.modelData.label
                                            font.pixelSize: 13; font.bold: true; color: Theme.text
                                            Layout.fillWidth: true; wrapMode: Text.WordWrap; textFormat: Text.PlainText
                                        }
                                        ParameterHelp {
                                            title: decision.modelData.label
                                            explanation: {
                                                switch (decision.modelData.key) {
                                                case "window":
                                                    return "Окно задаёт, сколько текста помещается в сеанс. При близком времени задачи выбираем большее окно. Допуск — 2 с или 7,5% от меньшего времени, если это больше."
                                                case "mtp":
                                                    return "MTP предсказывает несколько токенов за шаг. При близком времени задачи выбираем MTP, если генерация быстрее более чем на 7,5% в двух замерах с сопоставимыми ответами."
                                                case "kv":
                                                    return "Кэш KV хранит данные о предыдущих токенах. Сжатие экономит память, но может снизить точность. Предпочитаем F16, пока нет заметного выигрыша во времени или размещении модели."
                                                default:
                                                    return "Кэш экспертов держит часть весов модели на GPU. Больший кэш может ускорить работу, но оставляет меньше видеопамяти для контекста."
                                                }
                                            }
                                        }
                                    }
                                    ColumnLayout {
                                        Layout.fillWidth: true; Layout.minimumWidth: 0; spacing: 2
                                        Text {
                                            text: decision.modelData.headline
                                            color: Theme.text; font.pixelSize: 13
                                            Layout.fillWidth: true; wrapMode: Text.WordWrap; textFormat: Text.PlainText
                                        }
                                        Text {
                                            text: decision.modelData.detail; visible: !!text
                                            color: Theme.muted; font.pixelSize: 12
                                            Layout.fillWidth: true; wrapMode: Text.WordWrap; textFormat: Text.PlainText
                                        }
                                    }
                                }
                            }
                        }
                        Rectangle { visible: page.resultDetails; Layout.fillWidth: true; implicitHeight: 1; color: Theme.border }
                        ColumnLayout {
                            visible: page.resultDetails
                            Layout.fillWidth: true; spacing: 6
                            Text { text: "Настройки и замеры"; color: Theme.text; font.bold: true }
                            ResultDetail { text: page.savedProfile(winnerCard.cfg, page.adaptiveWinner) }
                            ResultDetail {
                                text: [
                                    page.selectedJob.winner_first_tool_seconds != null ? "До начала вызова инструмента: " + host.metric(page.selectedJob.winner_first_tool_seconds, " с") : "",
                                    page.selectedJob.winner_first_tool_completed_seconds != null ? "До готового вызова: " + host.metric(page.selectedJob.winner_first_tool_completed_seconds, " с") : "",
                                    page.selectedJob.winner_followup_seconds != null ? "До начала ответа после инструмента: " + host.metric(page.selectedJob.winner_followup_seconds, " с") : "",
                                    page.adaptiveWinner.cold_ttft != null ? "Первый токен короткого сценария: " + host.metric(page.adaptiveWinner.cold_ttft, " с") : ""
                                ].filter(Boolean).join(" · ")
                            }
                            GpuMemorySummary { row: page.adaptiveWinner; ui: host }
                            ResultDetail {
                                text: [
                                    page.tokenCount(page.selectedJob.winner_history_target_tokens) ? "Цель проверки истории в автоподборе: " + page.tokenCount(page.selectedJob.winner_history_target_tokens) : "",
                                    page.tokenCount(page.selectedJob.winner_followup_cached_tokens) ? "Из кэша на следующем шаге: " + page.tokenCount(page.selectedJob.winner_followup_cached_tokens) : ""
                                ].filter(Boolean).join(" · ")
                            }
                            ResultDetail {
                                text: {
                                    const proof = winnerCard.proof
                                    if (winnerCard.verifiedHistory) {
                                        return proof.facts_required > 0 && typeof proof.facts_found === "number"
                                            ? "Найдено контрольных фактов: " + proof.facts_found + "/" + proof.facts_required : ""
                                    }
                                    return page.longInputText(proof, page.selectedJob.winner_tested_input_tokens,
                                        page.selectedJob.winner_long_context_reason, winnerCard.verifiedInput)
                                }
                            }
                        }
                        Text {
                            visible: page.resultDetails
                            text: winnerCard.decisions.length ? "Как проходил подбор" : "Почему выбран этот профиль"
                            color: Theme.text; font.bold: true
                        }
                        ResultDetail {
                            visible: page.resultDetails && page.selectedJob.largest_observed_context > 0
                            text: "Максимальное окно среди проверенных конфигураций: "
                                + page.tokenCount(page.selectedJob.largest_observed_context)
                        }
                        ResultDetail {
                            visible: page.resultDetails && !!text
                            text: page.selectedJob.winner_reason || (page.openCodeResult && !winnerCard.verifiedHistory
                                ? "Профиль выбран по короткому сценарию." : "")
                        }
                        Text {
                            visible: page.resultDetails && !!text
                            text: {
                                const saved = page.val(page.selectedJob, "window_reason", page.val(page.selectedJobPlan, "window_reason", ""))
                                const source = page.val(page.selectedJob, "window_source", page.val(page.selectedJobPlan, "window_source", ""))
                                const anchor = page.val(page.selectedJob, "window_anchor_context", page.selectedJobPlan.window_anchor_context)
                                const start = page.val(page.selectedJob, "window_first_context", page.selectedJobPlan.window_first_context)
                                if (saved || !start) return saved
                                return (source === "history" && anchor > 0 ? "Быстрое окно по истории: " + page.context(anchor) + ". " : "")
                                    + "Стартовое окно плана: " + page.context(start) + "."
                            }
                            color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap
                        }
                        Text {
                            visible: page.resultDetails && !!text
                            text: {
                                const attempt = page.selectedJob.capacity_long_input_attempt || ({})
                                const window = page.tokenCount(attempt.requested_context)
                                const reason = page.val(attempt, "reason", page.val(page.selectedJob, "capacity_long_context_reason", ""))
                                if (!window) return reason
                                const counters = page.longInputText(attempt, null, reason, null)
                                return "Отдельная проверка на окне " + window + " — " + counters
                            }
                            color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap
                        }
                        ColumnLayout {
                            visible: page.interactiveOpenCode && page.resultDetails
                            Layout.fillWidth: true; spacing: 4
                            readonly property var pair: page.arr(page.selectedJob, "mtp_control_pair")
                            id: mtpComparison
                            Text {
                                text: "Контрольный замер MTP · " + page.context(winnerCard.cfg.context)
                                color: Theme.text; font.bold: true; Layout.fillWidth: true; wrapMode: Text.WordWrap
                            }
                            Text {
                                visible: !mtpComparison.pair.length
                                text: "На выбранном окне парного замера нет."
                                color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap
                            }
                            Text {
                                visible: mtpComparison.pair.length === 2
                                text: {
                                    const pair = mtpComparison.pair
                                    if (pair.length !== 2) return ""
                                    switch (page.selectedJob.mtp_time_assessment) {
                                    case "tied":
                                        return "Длительности сценария сопоставимы. Практический допуск — 2 с или 7,5% от меньшего времени, если это больше."
                                    case "off_faster":
                                        return "С выключенным MTP сценарий уложился в меньшее время в обоих парных замерах."
                                    case "on_faster":
                                        return "С Draft " + pair[1].draft + " сценарий уложился в меньшее время в обоих парных замерах."
                                    default:
                                        return "Преимущество по длительности сценария не подтверждено повторной парой."
                                    }
                                }
                                color: Theme.text; Layout.fillWidth: true; wrapMode: Text.WordWrap
                            }
                            Repeater {
                                model: mtpComparison.pair
                                delegate: ColumnLayout {
                                    id: mtpSample
                                    required property var modelData
                                    function metrics(sample) {
                                        return "сценарий " + page.fmt(sample.seconds, 2) + " с"
                                            + " · генерация " + host.metric(sample.decode_tps, " ток/с")
                                            + (sample.runs > 0 ? " · прогонов: " + sample.runs : "")
                                    }
                                    Layout.fillWidth: true; spacing: 2
                                    Text {
                                        text: (mtpSample.modelData.mtp ? "Draft " + mtpSample.modelData.draft : "MTP выкл.")
                                            + " · " + mtpSample.metrics(mtpSample.modelData)
                                        color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap
                                    }
                                    Text {
                                        visible: !!mtpSample.modelData.confirmation
                                        text: visible ? "Контрольный повтор · " + mtpSample.metrics(mtpSample.modelData.confirmation) : ""
                                        color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap
                                    }
                                }
                            }
                        }
                        ColumnLayout {
                            visible: page.resultDetails && !!windowTimes.text; Layout.fillWidth: true; spacing: 3
                            Text { text: "Время задачи с одинаковыми остальными настройками"; font.bold: true; color: Theme.text; Layout.fillWidth: true; wrapMode: Text.WordWrap }
                            Text { id: windowTimes; text: page.comparisonText(); color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap }
                        }
                        StudioButton {
                            id: argsToggle
                            visible: page.resultDetails && winnerCard.cfg.managed === true && page.arr(winnerCard.cfg, "extra_args").length > 0
                            checkable: true; subtle: true
                            text: checked ? "Скрыть дополнительные аргументы" : "Показать дополнительные аргументы"
                        }
                        Text {
                            visible: argsToggle.visible && argsToggle.checked
                            text: page.arr(winnerCard.cfg, "extra_args").map(arg => /\s/.test(arg) ? JSON.stringify(arg) : arg).join(" ")
                            textFormat: Text.PlainText
                            color: Theme.muted; font.family: "Consolas"; Layout.fillWidth: true; wrapMode: Text.Wrap
                        }
                    }
                }
                ResultDetail {
                    visible: page.selectedJobPlan.mode === "adaptive" && (!page.adaptiveWinner.id || page.resultDetails) && !!text
                    text: page.searchOutcome()
                }
                Text {
                    visible: page.selectedJobPlan.mode === "adaptive" && (!page.adaptiveWinner.id || page.resultDetails) && !!text
                    text: {
                        const windows = page.arr(page.selectedJob, "earlier_larger_contexts").filter(n => n > 0).map(n => page.context(n))
                        return windows.length ? "В прошлых замерах открывались окна " + windows.join(", ")
                            + ". В этот подбор они не входили." : ""
                    }
                    Layout.fillWidth: true; wrapMode: Text.WordWrap; color: Theme.muted
                }
                Text { visible: !page.results.length; text: "Нет сохранённых результатов для выбранной модели или исследования."; color: Theme.muted; font.pixelSize: 14 }
                Text { visible: page.results.length > 0 && !page.adaptiveWinner.id; text: page.conclusion(); color: Theme.text; font.pixelSize: 14; font.bold: true
                    Layout.fillWidth: true; wrapMode: Text.WordWrap }
                GridLayout {
                    visible: page.results.length > 0 && (!page.adaptiveWinner.id || page.resultDetails)
                    Layout.fillWidth: true
                    columns: viewport.availableWidth >= 810 ? 2 : 1
                    columnSpacing: 9; rowSpacing: 9
                    StudioCard { Layout.fillWidth: true; Layout.alignment: Qt.AlignTop; Layout.preferredHeight: 440
                        ColumnLayout { anchors.fill: parent; anchors.margins: 7; spacing: 0
                            RowLayout { Layout.fillWidth: true; Layout.preferredHeight: 50
                                ColumnLayout { Layout.fillWidth: true; Layout.minimumWidth: 0; spacing: 1
                                    Text { text: "Сравнение конфигураций"; color: Theme.text; font.pixelSize: 16; font.bold: true; Layout.fillWidth: true; elide: Text.ElideRight }
                                    Text { text: "Выберите строку для подробностей"; color: Theme.muted; font.pixelSize: 11; Layout.fillWidth: true; elide: Text.ElideRight }
                                }
                                StudioButton { text: "Копировать"; iconName: "copy"; onClicked: copyMenu.open()
                                    Menu { id: copyMenu; y: parent.height
                                        MenuItem { text: "Итог исследования"; onTriggered: bridge.copyExperimentReport("study") }
                                        MenuItem { text: "Сводку по модели"; onTriggered: bridge.copyExperimentReport("model") }
                                        MenuItem { text: "Всю историю модели"; onTriggered: bridge.copyExperimentReport("history") }
                                        MenuSeparator {}
                                        MenuItem { text: "Выбранный замер"; onTriggered: page.selectedReport() }
                                        MenuItem { text: "Показанные результаты"; onTriggered: bridge.copyExperimentReport("shown") }
                                    }
                                }
                                StudioButton { text: "Сохранить…"; iconName: "download"; onClicked: saveMenu.open()
                                    Menu { id: saveMenu; y: parent.height
                                        MenuItem { text: "Итог исследования"; onTriggered: bridge.exportExperimentReport("study") }
                                        MenuItem { text: "Сводку по модели"; onTriggered: bridge.exportExperimentReport("model") }
                                        MenuItem { text: "Выбранный замер"; onTriggered: page.selectedExport() }
                                    }
                                }
                            }
                            Rectangle { Layout.fillWidth: true; Layout.preferredHeight: 34; color: Theme.panel2
                                RowLayout { anchors.fill: parent; anchors.leftMargin: 6; spacing: 5
                                    Text { text: "Контекст"; color: Theme.muted; Layout.preferredWidth: 64; font.pixelSize: 11 }
                                    Text { text: "Память"; color: Theme.muted; Layout.preferredWidth: 52; font.pixelSize: 11 }
                                    Text { text: "MTP"; color: Theme.muted; Layout.preferredWidth: 67; font.pixelSize: 11 }
                                    Text { text: "Сценарий, с"; color: Theme.muted; Layout.fillWidth: true; font.pixelSize: 11 }
                                    Text { text: "Ток/с"; color: Theme.muted; Layout.preferredWidth: 48; font.pixelSize: 11 }
                                    Text { text: "Пик, ГиБ"; color: Theme.muted; Layout.preferredWidth: 50; font.pixelSize: 11 }
                                    Text { text: "Длинный вход"; color: Theme.muted; Layout.preferredWidth: 92; font.pixelSize: 11 }
                                }
                            }
                            ListView { Layout.fillWidth: true; Layout.fillHeight: true; clip: true; ScrollBar.vertical: ScrollBar {} model: page.results
                                delegate: Rectangle { required property var modelData; required property int index; width: ListView.view.width; height: 28; color: String(page.val(modelData,"id",""))===page.resultId ? Theme.violet2 : index%2 ? Theme.panel2 : "transparent"
                                    property var cfg: page.val(modelData,"config",{})
                                    RowLayout { anchors.fill: parent; anchors.leftMargin: 6; spacing: 5
                                        Text { text: page.context(page.val(modelData,"context",page.val(cfg,"context",0))); color: Theme.text; Layout.preferredWidth: 64; font.pixelSize: 11 }
                                        Text { text: page.kv(page.val(cfg,"kv_type","")); color: Theme.text; Layout.preferredWidth: 52; font.pixelSize: 11 }
                                        Text { text: page.mtp(page.val(cfg,"mtp",false) ? page.val(cfg,"draft",1) : 0); color: Theme.text; Layout.preferredWidth: 67; font.pixelSize: 11 }
                                        Text { text: page.fmt(modelData.scenario_seconds); color: Theme.text; Layout.fillWidth: true; font.pixelSize: 11 }
                                        Text { text: page.fmt(modelData.decode_tps); color: Theme.text; Layout.preferredWidth: 48; font.pixelSize: 11 }
                                        Text { text: page.fmt(modelData.vram_gb); color: Theme.text; Layout.preferredWidth: 50; font.pixelSize: 11 }
                                        Text {
                                            property var proof: modelData.id === page.winnerId ? page.chosenProof() : page.val(modelData,"long_context",{})
                                            text: modelData.deep_session_view ? "Сессия" : proof.validated === true ? "Проверен" : proof.validated === false ? "Не пройден" : "—"
                                            color: proof.validated === true ? Theme.green : proof.validated === false ? Theme.muted : Theme.faint
                                            Layout.preferredWidth: 92; font.pixelSize: 11
                                        }
                                    }
                                    MouseArea { anchors.fill: parent; onClicked: { page.preferredResultId=""; page.resultId=String(page.val(modelData,"id","")); bridge.selectResult(page.resultId) } }
                                }
                            }
                        }
                    }
                    StudioCard { Layout.preferredWidth: 265; Layout.fillWidth: viewport.availableWidth < 810; Layout.alignment: Qt.AlignTop; Layout.preferredHeight: Math.max(440, resultDetailsBody.implicitHeight+28)
                        ColumnLayout { id: resultDetailsBody; anchors.fill: parent; anchors.margins: 14; spacing: 9
                            Text { text: page.context(page.val(page.selectedResult(),"context",page.val(page.val(page.selectedResult(),"config",{}),"context",0)))+"  •  "+page.kv(page.val(page.val(page.selectedResult(),"config",{}),"kv_type",""))+"  •  "+page.mtp(page.val(page.val(page.selectedResult(),"config",{}),"mtp",false) ? page.val(page.val(page.selectedResult(),"config",{}),"draft",1) : 0); color: Theme.text; font.pixelSize: 16; font.bold: true; Layout.fillWidth: true; elide: Text.ElideRight }
                            Text { text: host.metric(page.selectedResult().decode_tps, " ток/с"); color: Theme.text; font.pixelSize: 21; font.bold: true }
                            Text { text: "Весь сценарий   " + host.metric(page.selectedResult().scenario_seconds, " с"); color: Theme.text; font.pixelSize: 13 }
                            Text { visible: page.selectedResult().cold_ttft > 0
                                text: "До первого токена   " + host.metric(page.selectedResult().cold_ttft, " с")
                                color: Theme.muted; font.pixelSize: 12 }
                            Text { visible: page.selectedResult().prefill_seconds > 0
                                text: "Вход   " + host.metric(page.selectedResult().prefill_seconds, " с")
                                      + "   ·   Генерация   " + host.metric(page.selectedResult().decode_seconds, " с")
                                color: Theme.muted; font.pixelSize: 12 }
                            Text { text: page.timingConclusion(page.selectedResult()); visible: !!text; Layout.fillWidth: true
                                wrapMode: Text.WordWrap; color: Theme.text; font.pixelSize: 12 }
                            GpuMemorySummary { row: page.selectedResult(); ui: host }
                            StudioButton {
                                objectName: "openStoredDeepSessionButton"
                                visible: !!(page.selectedResult().deep_session_view || {}).result_id
                                text: "Открыть сравнение длинной сессии"
                                onClicked: {
                                    const saved = page.selectedResult().deep_session_view
                                    const linkedId = saved.source_winner_result_id || saved.winner_result_id
                                    deepSessionDialog.show(linkedId, saved, !!linkedId && saved.needs_fact_check === true)
                                }
                            }
                            Text { text: page.longInputText(page.selectedResult().id === page.winnerId ? page.chosenProof() : page.val(page.selectedResult(),"long_context",{}), null, "", null)
                                color: page.longVerified(page.selectedResult()) ? Theme.green : Theme.muted; font.pixelSize: 12
                                Layout.fillWidth: true; wrapMode: Text.WordWrap }
                            Rectangle { Layout.fillWidth: true; Layout.preferredHeight: 1; color: Theme.border }
                            Text { text: page.val(page.selectedResult(),"benchmark_label","")==="Архивный замер" ? "Архивный замер — вне новых рекомендаций" : (page.val(page.selectedResult(),"speed_status","")==="history" || page.val(page.selectedResult(),"reused",false) ? "Сценарий из истории" : "Новый замер сценария")+"\n"+(page.displayDate(page.val(page.selectedResult(),"speed_created_at","") || page.val(page.selectedResult(),"created_at",""))); color: Theme.muted; font.pixelSize: 11; wrapMode: Text.WordWrap; Layout.fillWidth: true }
                            Text { visible: !!page.val(page.selectedResult(),"long_result_id",""); text: "Длинный вход: "+page.val(page.selectedResult(),"long_created_at","сохранённый замер"); color: Theme.muted; font.pixelSize: 11; wrapMode: Text.WordWrap; Layout.fillWidth: true }
                            Text { text: page.val(page.val(page.selectedResult(),"config",{}),"runtime_name",""); color: Theme.muted; font.pixelSize: 11; wrapMode: Text.WordWrap; Layout.fillWidth: true }
                            Text { visible: page.val(page.selectedResult(),"status","completed")!=="completed" || !!page.val(page.selectedResult(),"error",""); text: page.val(page.selectedResult(),"error",page.val(page.selectedResult(),"status","")); color: Theme.red; font.pixelSize: 11; wrapMode: Text.WordWrap; Layout.fillWidth: true }
                            Item { Layout.fillHeight: true }
                            StudioButton { visible: !page.adaptiveWinner.id; Layout.fillWidth: true; text: "Использовать для запуска"; iconName: "player-play"; primary: true; enabled: !bridge.busy && !!page.val(page.selectedResult(),"id","") && page.val(page.selectedResult(),"status","completed")==="completed"; onClicked: bridge.applyExperimentResult(page.val(page.selectedResult(),"id","")) }
                            StudioButton { visible: !page.adaptiveWinner.id; Layout.fillWidth: true; text: "Запустить в чате"; enabled: !bridge.busy && page.selectedResult().status === "completed"; onClicked: bridge.launchResult(page.selectedResult().id, "chat") }
                            StudioButton { visible: !page.adaptiveWinner.id; Layout.fillWidth: true; text: "Запустить в OpenCode"; enabled: !bridge.busy && page.selectedResult().status === "completed"; onClicked: bridge.launchResult(page.selectedResult().id, "opencode") }
                            StudioButton { Layout.fillWidth: true; text: "Создать похожее исследование"; iconName: "copy"; onClicked: { bridge.cloneExperiment(); page.view="builder" } }
                            StudioButton { Layout.fillWidth: true; text: "Открыть папку отчётов"; iconName: "folder"; subtle: true; onClicked: bridge.openReports() }
                        }
                    }
                }
            }
            Text { visible: page.val(page.preview,"status","")==="error" && page.view==="builder"; text: page.val(page.preview,"error",""); color: Theme.red; font.pixelSize: 12; wrapMode: Text.WordWrap; Layout.fillWidth: true }
        }
    }
    DeepSessionDialog { id: deepSessionDialog; page: page }
    Dialog { id: conditionsDialog; objectName: "researchConditionsDialog"; title: "Общие условия исследования"; modal: true; anchors.centerIn: parent; width: Math.min(480,page.width-40); standardButtons: Dialog.Close
        background: Rectangle { color: Theme.panel2; border.color: Theme.border; radius: 7 }
        contentItem: ColumnLayout { spacing: 8
            Text { text: "Эти параметры одинаковы для всех сочетаний."; color: Theme.muted; font.pixelSize: 12 }
            Text { text: "Среда выполнения"; color: Theme.text; font.pixelSize: 12 }
            ComboBox { Layout.fillWidth: true; model: page.val(page.draft,"runtime_options",[]); textRole: "text"; valueRole: "value"; currentIndex: Math.max(0,indexOfValue(page.val(page.draft,"runtime_id",""))); onActivated: bridge.setResearchOption("runtime_id",currentValue) }
            RowLayout { Layout.fillWidth: true
                Text { text: "Рассуждение"; color: Theme.muted; font.pixelSize: 12; Layout.fillWidth: true }
                ComboBox { id: reasoningBox; model: [{text:"Off",mode:"off",budget:0},{text:"2K",mode:"on",budget:2048},{text:"4K",mode:"on",budget:4096},{text:"8K",mode:"on",budget:8192},{text:"Auto",mode:"auto",budget:0},{text:"On · без лимита",mode:"on",budget:0}]; textRole: "text"; currentIndex: page.reasoningIndex()
                    delegate: ItemDelegate { required property var modelData; required property int index; width: reasoningBox.width; text: modelData.text; enabled: page.reasoningAllowed(modelData); contentItem: Text { text: modelData.text; color: enabled ? Theme.text : Theme.faint; font.pixelSize: 12 } }
                    onActivated: { let o=model[index]; if (page.reasoningAllowed(o)) { bridge.setResearchOption("reasoning",o.mode); if (o.budget) bridge.setResearchOption("reasoning_budget",o.budget) } else currentIndex=Qt.binding(function(){ return page.reasoningIndex() }) }
                }
                ResearchCheck { text: "Изображения"; checked: !!page.val(page.val(page.draft,"config",{}),"mmproj",""); enabled: page.val(page.draft,"vision_available",false); onClicked: bridge.setResearchOption("vision",checked) }
            }
            RowLayout { Text { text: "Слои GPU (99 = Auto)"; color: Theme.muted; font.pixelSize: 12; Layout.fillWidth: true } SpinBox { from: 0; to: 999; value: Number(page.val(page.val(page.draft,"config",{}),"gpu_layers",99)); onValueModified: bridge.setResearchOption("gpu_layers",value) } }
            RowLayout { Text { text: "Повторы"; color: Theme.muted; font.pixelSize: 12; Layout.fillWidth: true } SpinBox { from: 1; to: 10; value: Number(page.val(page.draft,"runs",1)); onValueModified: bridge.setResearchOption("runs",value) } }
            StudioButton { Layout.fillWidth: true; text: "Копировать настройки запуска"; iconName: "copy"; onClicked: bridge.copyLaunchToResearch() }
        }
    }
    Dialog { width: 400; id: stopDialog; title: "Остановить исследование?"; modal: true; anchors.centerIn: parent; standardButtons: Dialog.Yes | Dialog.Cancel; onAccepted: bridge.cancelResearch()
        contentItem: Text { text: "Завершённые замеры останутся в истории. Задание можно продолжить позже."; color: Theme.text; wrapMode: Text.WordWrap }
        background: Rectangle { color: Theme.panel2; border.color: Theme.border; radius: 6 }
    }
    Dialog {
        id: jobsDialog
        title: "Задания"
        modal: true
        anchors.centerIn: parent
        width: Math.min(680, page.width - 40)
        height: Math.min(480, page.height - 40)
        background: Rectangle { color: Theme.panel; border.color: Theme.border; radius: 8 }
        header: RowLayout {
            Text {
                Layout.leftMargin: 16; Layout.fillWidth: true; Layout.minimumWidth: 0
                text: "Задания · " + page.val((page.bridge.models || []).find(m => m.id === page.bridge.historyModelId), "name", "Выбранная модель")
                color: Theme.text; font.bold: true; font.pixelSize: 18; elide: Text.ElideRight
            }
            StudioButton { text: "Закрыть"; subtle: true; onClicked: jobsDialog.close() }
        }
        contentItem: ListView {
            id: jobList
            clip: true; spacing: 7
            model: page.bridge.experimentJobs || []
            ScrollBar.vertical: ScrollBar {}
            Text {
                anchors.centerIn: parent; visible: jobList.count === 0
                text: "Для этой модели пока нет заданий."; color: Theme.muted
            }
            delegate: Rectangle {
                id: jobItem
                required property var modelData
                readonly property var plan: modelData.plan || ({})
                readonly property bool canResume: ["cancelled", "stopped", "interrupted", "failed"].includes(modelData.status)
                readonly property string statusLabel: ({
                    completed: modelData.partial ? "Частичный результат" : "Завершено",
                    cancelled: "Остановлено", stopped: "Остановлено", interrupted: "Прервано",
                    failed: "Ошибка", running: "Выполняется", pending: "В очереди"
                })[modelData.status] || "Архив"
                width: ListView.view.width - 12
                height: row.implicitHeight + 24
                color: Theme.panel2; border.color: Theme.border; radius: 6
                RowLayout {
                    id: row
                    x: 12; y: 12; width: parent.width - 24; spacing: 8
                    ColumnLayout {
                        Layout.fillWidth: true; Layout.minimumWidth: 0; spacing: 4
                        RowLayout {
                            Text {
                                text: jobItem.plan.mode === "adaptive"
                                    ? ({opencode: "OpenCode", chat: "Чат", documents: "Длинный документ"})[jobItem.plan.goal] || "Автоподбор"
                                    : jobItem.plan.scope === "experiment" ? "Эксперимент" : "Измерение"
                                color: Theme.text; font.bold: true; font.pixelSize: 14
                            }
                            Text {
                                text: jobItem.statusLabel
                                color: jobItem.modelData.status === "failed" ? Theme.red
                                    : jobItem.modelData.status === "completed" && !jobItem.modelData.partial ? Theme.green : Theme.muted
                                font.pixelSize: 12
                            }
                        }
                        Text {
                            text: page.displayDate(jobItem.modelData.created_at)
                                + "  ·  Шагов: " + (jobItem.modelData.completed_steps || []).length
                                + (jobItem.modelData.errors_count ? "  ·  Ошибок: " + jobItem.modelData.errors_count : "")
                            color: Theme.muted; font.pixelSize: 12; Layout.fillWidth: true; wrapMode: Text.Wrap
                        }
                    }
                    StudioButton {
                        text: "Результаты"; buttonHeight: 32
                        onClicked: {
                            page.bridge.setExperimentScope(jobItem.modelData.id)
                            page.showResults()
                            jobsDialog.close()
                        }
                    }
                    StudioButton {
                        visible: jobItem.canResume; enabled: !page.bridge.busy; primary: true
                        text: "Продолжить"; iconName: "refresh"; buttonHeight: 32
                        onClicked: { page.bridge.resumeResearch(jobItem.modelData.id); jobsDialog.close() }
                    }
                }
            }
        }
    }
}
