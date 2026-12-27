"""Presentation bridge. Slow work stays in workers; snapshots stay in Qt."""
from __future__ import annotations

from dataclasses import replace
import datetime as dt
import json
import os
import re
from pathlib import Path
import statistics
import threading
import time

from PySide6.QtCore import QObject, Property, Signal, Slot, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QFileDialog

from model_studio.catalog import Catalog
from model_studio.chat import ChatService
from model_studio.configuration import LaunchConfig
from model_studio.session import SessionController
from model_studio.storage import Store
from model_studio.storage.store import launch_profile_name
from model_studio.integrations import opencode
from .workers import Workers


def qt_value(value):
    """Keep opaque file IDs exact across Python → QVariant → JavaScript."""
    if isinstance(value, dict):
        return {key: qt_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [qt_value(item) for item in value]
    if type(value) is int and abs(value) > 2**53 - 1:
        return str(value)
    return value


def normalize_profile(profile):
    """Import managed MTP flags into explicit settings, preserving unrelated args."""
    args = list(profile.get("extra_args") or [])
    remaining, mtp, draft = [], False, 2
    index = 0
    while index < len(args):
        value = args[index]
        if value in ("--spec-type", "--spec-draft-n-max") and index + 1 < len(args):
            if value == "--spec-type":
                if args[index + 1] != "draft-mtp":
                    raise ValueError("Этот тип speculative decoding пока не поддерживается: " + args[index + 1])
                mtp = True
            else:
                draft = int(args[index + 1])
            index += 2
        else:
            remaining.append(value)
            index += 1
    return remaining, mtp, draft


_NAMED_PROFILE_VALIDATION = {
    "Model is required.": "В профиле не указана модель.",
    "Context must be an integer between 1 and 2147483647.": "В профиле сохранён недопустимый размер контекста.",
    "GPU layers must be a nonnegative integer.": "В профиле сохранено недопустимое число слоёв на GPU.",
    "Unsupported KV cache type.": "Формат KV в профиле не поддерживается.",
    "Reasoning must be auto, on, or off.": "В профиле сохранён недопустимый режим рассуждений.",
    "Reasoning budget must be a positive integer or None.": "В профиле сохранён недопустимый бюджет рассуждений.",
    "Reasoning budget cannot be used with reasoning off.": "Бюджет рассуждений нельзя применить при выключенных рассуждениях.",
    "This runtime does not support a numeric reasoning budget.": "Среда профиля не поддерживает заданный бюджет рассуждений.",
    "Draft tokens must be positive.": "Число черновых токенов MTP должно быть положительным.",
    "Vision projector path must be text.": "В профиле сохранён неверный путь к модулю изображений.",
    "Each extra argument must be nonempty text.": "В профиле сохранены неверные дополнительные аргументы запуска.",
    "Ollama uses an external service; llama-server launch options do not apply.": "Профиль Ollama содержит параметры запуска llama-server.",
    "Managed llama.cpp requires an executable.": "В профиле не указан исполняемый файл llama-server.",
    "External llama.cpp launch options cannot be applied by this app.": "Профиль содержит параметры, которые задаются на внешнем сервере llama.cpp.",
    "MTP requires an explicitly verified runtime capability.": "В профиле включён MTP, но поддержка MTP этой средой не подтверждена.",
    "KV quantization requires an explicitly verified runtime capability.": "Поддержка выбранного формата KV этой средой не подтверждена.",
    "Manual reasoning requires an explicitly verified runtime capability.": "Поддержка ручного режима рассуждений этой средой не подтверждена.",
}


class Studio(QObject):
    changed = Signal()
    closeReady = Signal()
    confirmationRequested = Signal(str)
    messageAccepted = Signal()

    def __init__(self, store: Store, paths: dict, legacy_root: Path, initialize=True, auto_import=False):
        super().__init__()
        self.store, self.paths, self.legacy_root = store, paths, legacy_root
        self._auto_import = auto_import
        self.catalog = Catalog(store)
        self.workers = Workers()
        self.core = SessionController(paths["logs"], self._session_event)
        self.chat_service = ChatService(store, self.core, self._session_event)
        self._values = dict(models=[], selectedModel={}, draft={"context": 32768, "mtp": False,
            "draft": 2, "reasoning": "auto", "reasoning_budget": None, "kv_type": "f16", "gpu_layers": 99, "vision": False},
            session=self.core.snapshot, results=[], recommendations=[], goalProfiles=[], libraryProgress={},
            catalogStatus="loading" if initialize else "ready", catalogPreview=[],
            launchProfileRows=[],
            telemetry={}, projects=[],
            selectedProject={}, conversations=[], messages=[], research={}, quickBenchmark={}, deepSession={}, settings={},
            selectedResult={}, matchingResult={}, draftExpertCacheMiB=0, researchJobs=[], researchResults=[], pendingImages=[], openCode={}, pendingOpenCodePreferences={}, hasMoreResults=False,
            hasMoreConversations=False, busy=False, notice="", error="", page=0)
        self._pending = {}
        self._session_pending = False
        self._conversation_id = None
        self._conversation_revision = 0
        self._loading_conversation = False
        self._closing = False
        self._closed = False
        self._launch_override = None
        self._launch_draft_before_profile = None
        self._launch_profiles_revision = 0
        self._research_cancel = threading.Event()
        self._deep_cancel = threading.Event()
        self._history_research_id = None
        self._hash_cancel = threading.Event()
        self._telemetry_pending = False
        self._confirmed_operation = None
        self._environment = None
        self._environment_key = None
        self._recommendation_model_id = None
        self._verified_tool_model = None
        self._recommendation_results = []
        self._recommendation_revision = 0
        self._hash_attempted = set()
        self._last_telemetry = 0.0
        from .experiments import ExperimentPresentation
        self.experiments = ExperimentPresentation(self)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._pump)
        self._timer.start(40)
        if initialize:
            # Build the window before the catalog worker competes with its QML bindings.
            QTimer.singleShot(0, self, lambda: self._submit("load", lambda: self._load(preview=True), self._loaded))

    def _get(name, qt_type, notify=changed):
        return Property(qt_type, lambda self: qt_value(self._values[name]), notify=notify)

    models = _get("models", "QVariantList")
    selectedModel = _get("selectedModel", "QVariantMap")
    draft = _get("draft", "QVariantMap")
    session = _get("session", "QVariantMap")
    results = _get("results", "QVariantList")
    recommendations = _get("recommendations", "QVariantList")
    goalProfiles = _get("goalProfiles", "QVariantList")
    libraryProgress = _get("libraryProgress", "QVariantMap")
    catalogStatus = _get("catalogStatus", str)
    catalogPreview = _get("catalogPreview", "QVariantList")

    @Property(bool, notify=changed)
    def recommendationsLoading(self):
        return "environment" in self._pending or any(name.startswith("recommendation_history:") for name in self._pending)

    telemetry = _get("telemetry", "QVariantMap")
    projects = _get("projects", "QVariantList")
    selectedProject = _get("selectedProject", "QVariantMap")
    conversations = _get("conversations", "QVariantList")
    pendingImages = _get("pendingImages", "QVariantList")
    openCode = _get("openCode", "QVariantMap")

    def _open_code_preference(self, key):
        return self._values["pendingOpenCodePreferences"].get(key, self.settings.get(key))

    @Property(str, notify=changed)
    def openCodeMode(self):
        return "tui" if self._open_code_preference("opencode_mode") == "tui" else "web"

    @Property(bool, notify=changed)
    def openCodeAllowSubagents(self):
        return self._open_code_preference("opencode_allow_subagents") is True

    @Property(bool, notify=changed)
    def openCodePreferencesSaving(self):
        return bool(self._values["pendingOpenCodePreferences"])

    research = _get("research", "QVariantMap")
    quickBenchmark = _get("quickBenchmark", "QVariantMap")
    deepSession = _get("deepSession", "QVariantMap")
    settings = _get("settings", "QVariantMap")
    selectedResult = _get("selectedResult", "QVariantMap")
    matchingResult = _get("matchingResult", "QVariantMap")
    draftExpertCacheMiB = _get("draftExpertCacheMiB", int)
    researchJobs = _get("researchJobs", "QVariantList")
    researchResults = _get("researchResults", "QVariantList")
    researchDraft = _get("researchDraft", "QVariantMap")
    researchPreview = _get("researchPreview", "QVariantMap")
    historyModelId = _get("historyModelId", str)
    experimentResults = _get("experimentResults", "QVariantList")
    experimentJobs = _get("experimentJobs", "QVariantList")
    experimentScope = _get("experimentScope", str)
    experimentVerdict = _get("experimentVerdict", "QVariantMap")
    hasMoreResults = _get("hasMoreResults", bool)
    hasMoreConversations = _get("hasMoreConversations", bool)
    busy = _get("busy", bool)
    notice = _get("notice", str)
    error = _get("error", str)

    @Property(bool, notify=changed)
    def launchProfilesBusy(self):
        return "launch_profiles_write" in self._pending

    @staticmethod
    def _launch_profile_signature(config):
        return {key: value for key, value in config.items() if key not in ("capabilities", "runtime_name")}

    def _named_profile_config(self, model, row):
        if not model or not model.get("available") or not model.get("testable", True):
            raise ValueError("Модель профиля отсутствует или недоступна для запуска.")
        try:
            config = LaunchConfig.from_dict(row["config"])
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            message = str(exc)
            translation = _NAMED_PROFILE_VALIDATION.get(message)
            if translation is None:
                if message.startswith("Unsupported backend: "):
                    translation = "Среда запуска профиля не поддерживается: " + message.removeprefix("Unsupported backend: ")
                elif message.startswith("Extra argument conflicts with managed setting: "):
                    translation = ("Дополнительный аргумент дублирует управляемую настройку: "
                                   + message.removeprefix("Extra argument conflicts with managed setting: "))
                else:
                    translation = "Сохранённые настройки профиля неполны или имеют неподдерживаемый формат."
            raise ValueError(translation) from exc
        backend = "ollama" if model["backend"] == "ollama" else "llama.cpp"
        if (row["model_id"] != model["id"] or config.model_id != model["id"]
                or config.backend != backend or config.managed != (model["backend"] == "gguf")):
            raise ValueError("Профиль относится к другой модели или среде запуска.")
        return replace(config, model=model.get("tag") or model.get("path") or model["name"])

    @staticmethod
    def _named_profile_unavailable(config):
        if config.managed and not Path(config.executable).is_file():
            return "Исполняемый файл этой среды запуска не найден."
        if config.mmproj and not Path(config.mmproj).is_file():
            return "Модуль изображений этого профиля не найден."
        return ""

    def _model_launch_profiles(self):
        model_id = self.selectedModel.get("id")
        return [row for row in self._values["launchProfileRows"] if row["model_id"] == model_id]

    @Property("QVariantList", notify=changed)
    def userLaunchProfiles(self):
        model = self._values["selectedModel"]
        records = self._model_launch_profiles()
        if not records:
            return []
        try:
            draft = self._launch_profile_signature(self._config().to_dict())
        except (ValueError, TypeError, OSError):
            draft = None
        session = self._values["session"]
        active = self._launch_profile_signature(session.get("config") or {}) if session.get("status") == "ready" else None
        result = []
        for record in records:
            config = record["config"] if isinstance(record.get("config"), dict) else {}
            signature = None
            try:
                matching = self._named_profile_config(model, record)
                unavailable = self._named_profile_unavailable(matching)
                signature = self._launch_profile_signature(matching.to_dict())
            except (KeyError, OSError, TypeError, ValueError) as exc:
                unavailable = str(exc)
            context = config.get("context", 0)
            summary = f"{context:,} токенов".replace(",", " ") if type(context) is int else ""
            if config.get("managed"):
                summary += " · " + str(config.get("kv_type", "f16")).upper()
            if config.get("mtp"):
                summary += f" · MTP {config.get('draft', 2)}"
            if config.get("mmproj"):
                summary += " · изображения"
            result.append({**record, "config": config, "summary": summary, "available": not unavailable,
                           "unavailable_reason": unavailable,
                           "current": signature is not None and signature == draft,
                           "active": signature is not None and signature == active})
        return qt_value(result)

    def _find_launch_profile_name(self, name):
        _, key = launch_profile_name(name)
        return next((row for row in self._model_launch_profiles()
                     if launch_profile_name(row["name"])[1] == key), None)

    @Slot(str, result=str)
    def launchProfileNameConflict(self, name):
        try:
            profile = self._find_launch_profile_name(name)
        except ValueError:
            return ""
        return profile["name"] if profile else ""

    def _write_launch_profiles(self, model_id, operation, notice):
        def work():
            operation()
            return self.store.launch_profiles(model_id)

        def done(records):
            self._launch_profiles_revision += 1
            rest = [row for row in self._values["launchProfileRows"] if row["model_id"] != model_id]
            self._update(launchProfileRows=rest + records, notice=notice)

        if not self._submit("launch_profiles_write", work, done):
            return False
        self._launch_profiles_revision += 1
        self._update(error="")
        return True

    @Slot(str, bool, result=bool)
    def saveLaunchProfile(self, name, replaceExisting=False):
        if self._closing or self.launchProfilesBusy:
            return False
        try:
            name, _ = launch_profile_name(name)
            existing = self._find_launch_profile_name(name)
            if existing and not replaceExisting:
                raise ValueError("Профиль с таким именем уже существует.")
            if replaceExisting and not existing:
                raise ValueError("Профиль для замены отсутствует. Обновите список.")
            config = self._config()
        except (OSError, ValueError, TypeError) as exc:
            self._update(error=str(exc))
            return False
        return self._write_launch_profiles(config.model_id, lambda: self.store.save_launch_profile(
            config.model_id, name, config, replace_existing=replaceExisting,
            expected_profile_id=existing["id"] if existing else None), "Профиль запуска сохранён.")

    @Slot(str, result=bool)
    def selectLaunchProfile(self, profile_id):
        model = self._values["selectedModel"]
        row = next((row for row in self._model_launch_profiles() if row["id"] == profile_id), None)
        if self._closing or row is None:
            return False
        try:
            config = self._named_profile_config(model, row)
            unavailable = self._named_profile_unavailable(config)
            if unavailable:
                raise ValueError(unavailable)
        except (KeyError, OSError, ValueError, TypeError) as exc:
            self._update(error=str(exc))
            return False
        self._apply_launch_draft(model, config.to_dict(), override=config)
        self._update(error="", notice="Профиль перенесён в черновик запуска.")
        return True

    @Slot(str, result=bool)
    def deleteLaunchProfile(self, profile_id):
        row = next((row for row in self._model_launch_profiles() if row["id"] == profile_id), None)
        if self._closing or self.launchProfilesBusy or row is None:
            return False
        model_id = row["model_id"]
        return self._write_launch_profiles(model_id, lambda: self.store.delete_launch_profile(model_id, profile_id),
                                           "Профиль удалён.")

    def _clear_launch_override(self):
        if self._launch_draft_before_profile is not None:
            self._values["draft"] = self._launch_draft_before_profile
        self._launch_draft_before_profile = None
        self._launch_override = None

    def _apply_launch_draft(self, model, config, *, override=None):
        """Apply controls shared by saved profiles and benchmark results, without starting runtime."""
        if override is None:
            self._clear_launch_override()
        else:
            if self._launch_override is None:
                self._launch_draft_before_profile = dict(self._values["draft"])
            self._launch_override = override
        self._select(model)
        self._values["draft"].update({key: config[key] for key in self._values["draft"] if key in config})
        self._values["draft"].update(vision=bool(config.get("mmproj")), reasoning_budget=config.get("reasoning_budget"))
        self._environment = None
        self._refresh_recommendations()
        self._capture_environment()
        self.changed.emit()

    def _image_view(self, value):
        value = dict(value)
        path = Path(value.get("path", ""))
        path = path if path.is_absolute() else self.store.path.parent / path
        root = (self.store.path.parent / "attachments").resolve()
        value["preview_url"] = QUrl.fromLocalFile(str(path.resolve())).toString() if path.resolve().is_relative_to(root) else ""
        return value

    @Property("QVariantList", notify=changed)
    def messages(self):
        result = []
        for message in self._values["messages"]:
            message = dict(message)
            message["images"] = [self._image_view(v) for v in (message.get("metadata") or {}).get("attachments", [])]
            result.append(message)
        return qt_value(result)

    @Property(int, notify=changed)
    def page(self):
        return self._values["page"]

    @page.setter
    def page(self, value):
        self._values["page"] = max(0, min(4, value))
        self.changed.emit()

    @Property(bool, notify=changed)
    def needsCloseConfirmation(self):
        return not self._closing and (self.busy or self.session.get("status") == "ready")

    def _update(self, **values):
        self._values.update(values)
        self.changed.emit()

    def _submit(self, name, function, done=None, session=False):
        if self._closing or name in self._pending:
            return False
        if session and self._session_pending:
            self._update(error="Дождитесь завершения текущей операции или остановите её.")
            return False
        self._pending[name] = (done, session)
        if session:
            self._session_pending = True
            self._hash_cancel.set()
            self._update(busy=True, error="")
        self.workers.submit(name, function, session)
        return True

    def _session_event(self, event, payload):
        self.workers.events.put((event, payload))

    def _pump(self):
        dirty = False
        for _ in range(500):
            if self.workers.events.empty():
                break
            event, data = self.workers.events.get()
            dirty = True
            if event in ("done", "failed"):
                callback, was_session = self._pending.pop(data["name"], (None, False))
                if was_session:
                    self._session_pending = any(v[1] for v in self._pending.values())
                    self._values["busy"] = self._session_pending
                if event == "failed":
                    self._values["error"] = data["message"]
                    if data["name"] == "load":
                        self._values["catalogStatus"] = "ready" if self._values["catalogStatus"] == "refreshing" else "error"
                    if data["name"] == "benchmark":
                        cancelled = self._research_cancel.is_set()
                        self._values["quickBenchmark"].update(status="cancelled" if cancelled else "error",
                            phase="Тест остановлен." if cancelled else data["message"])
                        if cancelled:
                            self._values["error"] = ""
                    if data["name"] in ("deep_session", "deep_session_preflight"):
                        cancelled = self._deep_cancel.is_set()
                        self._values["deepSession"].update(
                            status="cancelled" if cancelled else "error",
                            message="Проверка длинной сессии остановлена." if cancelled else data["message"])
                        if cancelled:
                            self._values["error"] = ""
                    if data["name"] == "research" and self.researchDraft:
                        self.experiments.invalidate()
                        self._reload_history()
                    if data["name"] == "messages:" + str(self._conversation_revision):
                        self._loading_conversation = False
                elif callback:
                    try:
                        callback(data["value"])
                    except Exception as exc:
                        self._values["error"] = str(exc)
                        if data["name"] == "load":
                            self._values["catalogStatus"] = "ready" if self._values["catalogStatus"] == "refreshing" else "error"
                if data["name"] == "launch_profiles_write" and self._closing:
                    if event == "done":
                        self._begin_shutdown()
                    else:
                        self._closing = False
                if data["name"] == "shutdown":
                    if event == "done":
                        self._closed = True
                        self.workers.shutdown()
                        self.closeReady.emit()
                    else:
                        self._closing = False
            elif event == "catalog_preview":
                self._values["catalogPreview"] = data["models"]
            elif event == "session":
                # core snapshot is authoritative; late queued states cannot regress it.
                snapshot = self.core.snapshot
                selected = next((m for m in self.models if m["id"] == (snapshot.get("config") or {}).get("model_id")), {})
                snapshot["model_name"] = selected.get("name") or Path(snapshot.get("model") or "").name
                self._values["session"] = snapshot
            elif event in ("text", "reasoning"):
                if self.messages and self.messages[-1].get("status") == "streaming":
                    key = "text" if event == "text" else "reasoning"
                    self._values["messages"][-1][key] += data.get("text", data.get(key, ""))
            elif event == "chat_started":
                self._conversation_id = data["conversation_id"]
                self._values["messages"] = data["messages"]
                self._values["pendingImages"] = []
                self.messageAccepted.emit()
            elif event in ("chat_unsaved", "chat_save_error"):
                partial = data.get("result", data)
                if self.messages and self.messages[-1].get("role") == "assistant":
                    self._values["messages"][-1].update(text=partial.get("text", self.messages[-1]["text"]),
                        reasoning=partial.get("reasoning", ""), status="error")
                self._values["error"] = "Не удалось сохранить ответ: " + str(data.get("save_error", data.get("message", "")))
            elif event == "error":
                self._values["error"] = data.get("message", str(data))
            elif event == "status":
                self._values["notice"] = data.get("message", data.get("text", data.get("value", ""))) if isinstance(data, dict) else str(data)
            elif event == "telemetry":
                self._values["telemetry"] = self._telemetry_view(data)
            elif event == "library_progress":
                self._values["libraryProgress"] = data
            elif event == "deep_session_progress":
                active = self._values["deepSession"]
                if active.get("status") == "running" and active.get("winner_result_id") == data.get("winner_result_id"):
                    active["message"] = data["message"]
            elif event == "research_started":
                self._values["research"] = {**data, "status": "running", "phase": "Начало исследования", "completed": 0, "progress": 0, "results": [], "estimate_at": time.time()}
                if data.get("scope") in ("experiment", "adaptive"):
                    self._values["experimentScope"] = data["job_id"]
            elif event == "research_progress":
                self._values["research"].update(data, status="running", phase=data.get("message") or ("Используем сохранённый замер" if data.get("reused") else "Проверяем конфигурацию"), completed=data.get("index", 1) - 1,
                    detail="", estimate_at=time.time(), progress=(data.get("index", 1) - 1) / max(1, data.get("total", 1)))
            elif event == "research_result":
                result = self._result_view(data["result"])
                result["reused"] = bool(data.get("reused"))
                self._values["research"].setdefault("results", []).append(result)
                if not any(r["id"] == result["id"] for r in self._values["results"]):
                    self._values["results"].insert(0, result)
            elif event == "research_check":
                self._values["research"].update(config=data.get("config", {}),
                    detail="", phase="Проверка длинного входа" if data.get("kind") == "long_context" else "Агентский сценарий")
            elif event == "opencode_stopped":
                self._values["openCode"] = {}
            elif event == "research_restoring":
                self._values["research"].update(status="running", stage="restoring", config={}, reason="Завершаем работу с моделью", detail="", phase="Восстанавливаем исходную сессию")
            elif event == "research_finished":
                self._values["research"].update(data)
                errors = []
                if data.get("error"):
                    errors.append("Исследование остановлено: " + str(data["error"]))
                if data.get("restore_error"):
                    errors.append("Не удалось восстановить сессию: " + str(data["restore_error"]))
                if errors:
                    self._values["error"] = "\n\n".join(errors)
            elif event == "progress":
                message = data.get("message") or ("Измерение: " + str(data.get("completed", 0)) + " / " + str(data.get("total", 0)))
                if "benchmark" in self._pending and self.quickBenchmark.get("status") == "running":
                    self._values["quickBenchmark"]["phase"] = message
                elif "research" in self._pending and self.research.get("status") == "running":
                    self._values["research"]["detail"] = message
                else:
                    self._values["notice"] = message
        open_code = opencode.status()
        if open_code is not None and open_code != self._values["openCode"]:
            self._values["openCode"] = open_code
            dirty = True
        if dirty:
            self.changed.emit()
        if not self._closing and not self.busy and self.session.get("status") in SessionController.POLLABLE_STATUSES and time.monotonic() - self._last_telemetry > 2:
            self._last_telemetry = time.monotonic()
            if self.session.get("status") == "ready" and "telemetry_poll" not in self._pending:
                client = self.core.client
                def measure():
                    from engine import Telemetry
                    if not client:
                        return {}
                    sample = Telemetry(client).snapshot()
                    sample["model_info"] = dict(getattr(client, "model_info", {}) or {})
                    return sample
                self._submit("telemetry_poll", measure, lambda v: self._update(telemetry=self._telemetry_view(v)))
            if "status_poll" not in self._pending:
                self._pending["status_poll"] = (None, False)
                self.workers.submit("status_poll", self.core.refresh_status, session=True)

    @staticmethod
    def _telemetry_view(sample):
        gpu = (sample.get("gpus") or [{}])[0]
        ram = sample.get("ram") or sample.get("system_ram") or {}
        info = sample.get("model_info") or {}
        return {"gpu_used_gb": round(gpu["used_bytes"] / 2**30, 1) if gpu.get("used_bytes") is not None else None,
                "gpu_total_gb": round(gpu["total_bytes"] / 2**30, 1) if gpu.get("total_bytes") is not None else None,
                "gpu_utilization": gpu.get("utilization_percent"), "ram_used_gb": round(ram["used_bytes"] / 2**30, 1) if ram.get("used_bytes") is not None else None,
                "ram_total_gb": round(ram["total_bytes"] / 2**30, 1) if ram.get("total_bytes") is not None else None,
                "model_vram_gb": round(info["vram_bytes"] / 2**30, 1) if info.get("vram_bytes") is not None else None,
                "model_ram_gb": round(info["ram_estimate_bytes"] / 2**30, 1) if info.get("ram_estimate_bytes") is not None else None,
                "tensor_vram_only": "model tensor buffers" in (info.get("memory_source") or ""),
                "offload": info.get("offload"), "model_memory_source": info.get("memory_source"),
                "source": "Сейчас · устройство / система", "raw": sample}

    def _load(self, *, preview=False):
        profile_revision = self._launch_profiles_revision
        settings = self.store.settings()
        if self._auto_import and not settings and (self.legacy_root / "settings.json").is_file():
            self.store.import_legacy(self.legacy_root)
            settings = self.store.settings()
        settings.setdefault("backend_hosts", {"Ollama": "http://127.0.0.1:11434", "llama.cpp": "http://127.0.0.1:8081"})
        settings["ollama_host"] = settings["backend_hosts"].get("Ollama", "http://127.0.0.1:11434")
        settings["llama_host"] = settings.get("managed_host") or settings["backend_hosts"].get("llama.cpp", "http://127.0.0.1:8081")
        settings["opencode_path"] = settings.get("opencode_exe", "")
        settings["reports_dir"] = str(self.paths["reports"])
        if preview:
            known = [{key: row.get(key) for key in ("id", "name", "path", "filename", "tag", "backend",
                                                   "size_bytes", "quantization", "testable", "parts")}
                     for row in self.store.models()]
            self._session_event("catalog_preview", {"models": known})
        conversations, results = self.store.conversations(limit=200), self.store.results(limit=200)
        models = self.catalog.scan(settings)
        from runtime_profiles import runtime_for
        from model_studio.backends.capabilities import runtime_capabilities
        detected = {}
        for model in models:
            if model.get("backend") != "gguf" or not model.get("available") or not model.get("testable", True):
                continue
            try:
                executable = runtime_for(settings, model.get("path", ""), settings.get("server_exe", ""))["executable"]
                if executable and executable not in detected:
                    detected[executable] = runtime_capabilities(executable, cache_dir=self.paths["cache"] / "runtime-capabilities")
            except ValueError:
                continue  # Selection exposes invalid profile settings to the user.
        settings["ollama_available"] = self.catalog.connections.get("ollama")
        settings["llama_available"] = bool(settings.get("server_exe") and Path(settings["server_exe"]).is_file())
        return {"settings": settings, "models": models, "runtimeCapabilities": detected, "projects": self.store.projects(),
                "conversations": conversations, "results": results, "researchJobs": self.store.research_jobs(),
                "hasMoreResults": len(results) == 200, "hasMoreConversations": len(conversations) == 200,
                "launchProfileRows": self.store.launch_profiles(), "_launch_profile_revision": profile_revision}

    def _loaded(self, value):
        if value.pop("_launch_profile_revision", self._launch_profiles_revision) != self._launch_profiles_revision:
            value.pop("launchProfileRows", None)
        self._values.update(value)
        self._values["results"] = [self._result_view(r) for r in value["results"]]
        chosen = self.selectedModel.get("id")
        row = next((r for r in self.models if r["id"] == chosen), None)
        if not row:
            available = {r["id"]: r for r in self.models if r.get("available") and r.get("testable", True)}
            row = next((available[r["model_id"]] for r in value["results"] if r.get("model_id") in available),
                       next(iter(available.values()), {}))
        self._select(row)
        if not self.selectedProject and self.projects:
            self._values["selectedProject"] = self.projects[0]
        self._values["notice"] = "; ".join(getattr(self.catalog, "errors", []) or [])
        if self.page == 3 and not self.historyModelId:
            self.experiments.ensure()
        self._update(catalogStatus="ready", catalogPreview=[])

    def _reload_history(self):
        def load():
            return {"results": self.store.results(limit=200), "conversations": self.store.conversations(limit=200),
                    "researchJobs": self.store.research_jobs(), "catalogModels": self.store.models()}
        def done(value):
            fresh = value.pop("catalogModels")
            def updated(model):
                row = next((r for r in fresh if r["id"] == model.get("id")), None)
                if row is None and model.get("path"):
                    row = next((r for r in fresh if r.get("path") == model["path"]), None)
                return {**model, **row} if row else model
            self._values["models"] = [updated(m) for m in self._values["models"]]
            self._values["selectedModel"] = updated(self._values["selectedModel"])
            value["results"] = [self._result_view(r) for r in value["results"]]
            self._values.update(value)
            self._values.update(hasMoreResults=len(value["results"]) == 200, hasMoreConversations=len(value["conversations"]) == 200)
            self._refresh_recommendations()
            self._load_recommendation_results()
            if self.historyModelId:
                self.experiments.load_results()
            self.changed.emit()
        self._submit("history", load, done)

    def _profile(self, model, settings=None):
        from runtime_profiles import runtime_for
        if model.get("backend") != "gguf":
            return {}
        settings = self.settings if settings is None else settings
        profile = runtime_for(settings, model.get("path", ""), settings.get("server_exe", ""))
        detected = self._values.get("runtimeCapabilities", {}).get(profile["executable"], [])
        profile["capabilities"] = list(dict.fromkeys([*profile.get("capabilities", []), *detected]))
        if "mtp" in profile["capabilities"]:
            profile["mtp_reason"] = "MTP настроен в профиле этой модели. Эффект проверяется замером."
        elif model.get("mtp_model_status") == "supported" and "mtp-runtime" in detected:
            profile["capabilities"].append("mtp")
            profile["mtp_reason"] = "В модели есть MTP, сервер поддерживает его. Эффект проверяется замером."
        elif model.get("mtp_model_status") == "supported":
            profile["mtp_reason"] = "В модели есть MTP, но выбранный сервер не подтвердил поддержку."
        elif model.get("mtp_model_status") == "unsupported":
            profile["mtp_reason"] = "В этом файле модели нет полного набора весов MTP."
        else:
            profile["mtp_reason"] = "Поддержка MTP для этого файла модели пока не определена."
        return profile

    def _select(self, model):
        changed = self.selectedModel.get("id") != model.get("id")
        model = dict(model)
        if self._launch_override and self._launch_override.model_id != model.get("id"):
            self._clear_launch_override()
        override = self._launch_override
        projector = override.mmproj if override else ""
        if model.get("backend") == "gguf" and not override:
            from runtime_profiles import model_key
            projector = next((value for path, value in self.settings.get("model_projectors", {}).items()
                              if model_key(path) == model_key(model.get("path", ""))), model.get("projector_path", ""))
        if model:
            model.update(mmproj_path=projector, mmproj_available=bool(projector and Path(projector).is_file()
                and (override or projector != model.get("projector_path") or model.get("projector_available", True))))
        if changed:
            self._values["draft"]["vision"] = False
            self._values["draft"].update(reasoning="auto", reasoning_budget=None, kv_type="f16")
        if model:
            try:
                profile = self._profile(model) if not override else {
                    "capabilities": list(override.capabilities), "name": override.runtime_name or override.backend,
                }
                _, mtp, draft = normalize_profile(profile)
                model.update(capabilities=profile.get("capabilities", []),
                             mtp_reason=profile.get("mtp_reason", "MTP недоступен через выбранную среду."),
                             runtime_name=profile.get("name", "Ollama" if model.get("backend") == "ollama" else "Внешний llama.cpp"))
                if "mtp" not in model["capabilities"]:
                    self._values["draft"]["mtp"] = False
                if not override and (changed or self.selectedModel.get("runtime_name") != model.get("runtime_name")):
                    self._values["draft"].update(mtp=mtp, draft=draft)
                    if model.get("backend") == "llama.cpp" and model.get("context_limit"):
                        self._values["draft"]["context"] = int(model["context_limit"])
                if changed:
                    saved = self.settings.get("applied_launch_profiles", {}).get(model["id"], {})
                    if saved:
                        options = {k: saved[k] for k in self._values["draft"] if k in saved}
                        caps = model["capabilities"]
                        if "mtp" not in caps:
                            options["mtp"] = False
                        if "kv-cache" not in caps:
                            options["kv_type"] = "f16"
                        if "reasoning" not in caps:
                            options["reasoning"] = "auto"
                        if "reasoning-budget" not in caps:
                            options["reasoning_budget"] = None
                        if not model["mmproj_available"]:
                            options["vision"] = False
                        self._values["draft"].update(options)
            except ValueError as exc:
                self._values["error"] = str(exc)
        self._values["selectedModel"] = model
        if changed:
            self._environment = None
            self._recommendation_model_id = None
            self._recommendation_results = []
        self._refresh_recommendations()
        self._load_recommendation_results()
        self._capture_environment()
        if model and model.get("backend") == "gguf" and model.get("available") and not model.get("identity_verified") and model["id"] not in self._hash_attempted and not self.busy:
            self._hash_attempted.add(model["id"])
            self.verifyModel(model["id"])

    def _capture_environment(self):
        if self.busy:
            return
        try:
            from model_studio.benchmarks import environment_snapshot
            config = self._config()
        except (ImportError, TypeError, ValueError):
            return
        projector_stamp = None
        if config.mmproj:
            try:
                stamp = Path(config.mmproj).stat()
                projector_stamp = (stamp.st_size, stamp.st_mtime_ns)
            except OSError:
                pass
        key = (config.model_id, config.backend, config.executable, config.host, config.mmproj, projector_stamp)
        if key == self._environment_key and self._environment is not None:
            return
        self._environment_key = key
        def done(value):
            if key == self._environment_key:
                self._environment = value
                self._values["settings"]["environment"] = str(value.get("hardware") or "Нет данных")
                self._refresh_recommendations()
                self.changed.emit()
            else:
                self._capture_environment()
        self._submit("environment", lambda: environment_snapshot(config), done)

    def _config(self, model=None, draft=None, profile=None):
        model = self.selectedModel if model is None else model
        if not model or not model.get("available") or not model.get("testable", True):
            raise ValueError("Выберите установленную модель.")
        using_launch_draft = draft is None
        override = self._launch_override
        if not using_launch_draft or profile is not None or (override and override.model_id != model["id"]):
            override = None
        draft = self.draft if draft is None else draft
        if override is not None:
            if override.managed and not Path(override.executable).is_file():
                raise ValueError("Исполняемый файл этой среды запуска не найден.")
            profile = {"extra_args": override.extra_args, "executable": override.executable,
                       "capabilities": override.capabilities, "name": override.runtime_name}
        else:
            profile = self._profile(model) if profile is None else profile
        extra, _, _ = normalize_profile(profile)
        ollama = model["backend"] == "ollama"
        managed = model["backend"] == "gguf"
        if managed and using_launch_draft and override is None:
            from model_studio.benchmarks.moe_cache import with_expert_cache_mib
            applied = self.settings.get("applied_launch_profiles", {}).get(model["id"], {})
            cache_override = applied.get("moe_cache_override") or {}
            if (cache_override.get("profile_id") == profile.get("id", "")
                    and cache_override.get("executable") == profile.get("executable")
                    and cache_override.get("base_extra_args") == extra):
                extra = with_expert_cache_mib(extra, cache_override.get("mib"))
        if managed and draft.get("vision") and (not model.get("mmproj_path") or model.get("mmproj_available") is False):
            raise ValueError("Сначала выберите модуль изображений mmproj.")
        return LaunchConfig(model=model.get("tag") or model.get("path") or model["name"],
            model_id=model["id"], backend="ollama" if ollama else "llama.cpp",
            context=int(draft["context"]), managed=managed,
            host=(override.host if override else (model.get("host") if not managed else self.settings.get("managed_host"))) or
                self.settings.get("backend_hosts", {}).get("Ollama" if ollama else "llama.cpp", "http://127.0.0.1:11434" if ollama else "http://127.0.0.1:8081"),
            executable=profile.get("executable", "") if managed else "",
            extra_args=tuple(extra), capabilities=tuple(profile.get("capabilities", [])),
            runtime_name=profile.get("name", "Ollama" if ollama else "llama.cpp"), mtp=bool(draft.get("mtp")) if managed else False,
            draft=int(draft.get("draft", 2)), reasoning=draft.get("reasoning", "auto"),
            reasoning_budget=draft.get("reasoning_budget"),
            gpu_layers=int(draft.get("gpu_layers", 99)) if managed else 99,
            kv_type=draft.get("kv_type", "f16") if managed else "f16",
            mmproj=model.get("mmproj_path", "") if managed and draft.get("vision") else "")

    @Property(bool, notify=changed)
    def selectedToolsVerified(self):
        model = self._values["selectedModel"]
        return bool(model.get("identity_verified") and self._verified_tool_model == (model.get("id"), model.get("digest")))

    def _load_recommendation_results(self):
        """Load all evidence for the selected model independently of UI pagination."""
        self._recommendation_revision += 1
        revision = self._recommendation_revision
        model_id = self.selectedModel.get("id")
        if not model_id:
            return
        def done(rows):
            if revision != self._recommendation_revision or self.selectedModel.get("id") != model_id:
                return
            self._recommendation_model_id = model_id
            self._recommendation_results = rows
            digest = self.selectedModel.get("digest")
            self._verified_tool_model = (model_id, digest) if digest and any(
                row.get("status") == "completed" and row.get("comparison_eligible") is True
                and (row.get("artifact") or {}).get("digest") == digest
                and (row.get("goal_evidence") or {}).get("tool_call_verified") is True
                and (row.get("goal_evidence") or {}).get("validated") is True for row in rows
            ) else None
            self._refresh_recommendations()
            self.changed.emit()
        self._submit("recommendation_history:" + str(revision),
                     lambda: self.store.results(model_id), done)

    def _refresh_recommendations(self):
        self._values["matchingResult"] = {}
        self._values["goalProfiles"] = []
        self._values["draftExpertCacheMiB"] = 0
        try:
            from model_studio.benchmarks.moe_cache import expert_cache_mib
            from model_studio.benchmarks.recommendations import recommendations, saved_goal_profiles
            config = self._config().to_dict()
            self._values["draftExpertCacheMiB"] = expert_cache_mib(config["extra_args"]) or 0
            digest = self.selectedModel.get("digest") if self.selectedModel.get("identity_verified") else None
            evidence = self._recommendation_results if self._recommendation_model_id == config.get("model_id") else self.results
            comparable = [r for r in evidence if digest and (r.get("artifact") or {}).get("digest") == digest]
            unverified = [r for r in evidence if r.get("model_id") == config.get("model_id")
                          and not (r.get("artifact") or {}).get("digest")]
            self._values["recommendations"] = recommendations([*comparable, *unverified], config, current_environment=self._environment)
            self._values["goalProfiles"] = saved_goal_profiles(comparable, self._values["researchJobs"], config, self._environment)
            from model_studio.benchmarks.deep_session_run import deep_session_supported, deep_session_summary
            by_id = {row["id"]: row for row in comparable if row.get("id")}
            for card in self._values["goalProfiles"] + self._values["recommendations"]:
                winner = by_id.get(card.get("result_id"))
                if winner and deep_session_supported(winner):
                    card["deep_session_supported"] = True
                    card.update(deep_session_summary(winner, comparable))
                    if card["deep_verified_input"] > (card.get("tested_input") or 0):
                        card["tested_input"] = card["deep_verified_input"]
            for result in comparable:
                requested = result.get("config") or result.get("effective_config") or {}
                environment = result.get("environment") or {}
                if (result.get("model_id") == config.get("model_id") and result.get("effective_config_verified")
                    and (result.get("workload") or {}).get("method") == "studio-agent-v1"
                    and result.get("comparison_eligible") and self._environment and self._environment.get("verified")
                    and all(environment.get(k) == self._environment.get(k) for k in ("backend", "runtime_build", "hardware", "driver"))
                    and (not config.get("mmproj") or (self._environment.get("projector_verified") and
                         (result.get("artifact", {}).get("projector") or {}).get("digest") == self._environment.get("projector_digest")))
                    and all(requested.get(k) == v for k, v in config.items() if k not in ("capabilities", "runtime_name"))
                    and result.get("status") == "completed"):
                    self._values["matchingResult"] = self._result_view(result)
                    break
        except (ImportError, ValueError, TypeError):
            self._values["recommendations"] = []

    @Slot()
    def refresh(self):
        if self._submit("load", self._load, self._loaded):
            self._environment = None
            self._update(catalogStatus="refreshing" if self.models else "loading")

    @Slot(str)
    def selectModel(self, model_id):
        self._select(next((m for m in self.models if m["id"] == model_id), {}))
        self.changed.emit()

    @Slot(str, "QVariant")
    def setDraft(self, key, value):
        if key in self.draft:
            self._values["draft"][key] = value
            if key == "reasoning":
                self._values["draft"]["reasoning_budget"] = None
            self._refresh_recommendations()
            if key == "vision":
                self._environment = None
                self._capture_environment()
            self.changed.emit()

    @Slot(str, int)
    def setReasoning(self, mode, budget):
        capabilities = self.selectedModel.get("capabilities", [])
        supported = mode in ("auto", "on", "off") and (mode == "auto" or "reasoning" in capabilities)
        supported = supported and (budget == 0 or (budget in (2048, 4096, 8192)
            and mode == "on" and self.selectedModel.get("backend") == "gguf"
            and "reasoning-budget" in capabilities))
        if not supported:
            self._update(error="Этот режим рассуждений не поддерживается выбранным runtime.")
            return
        self._values["draft"].update(reasoning=mode, reasoning_budget=budget or None)
        self._refresh_recommendations()
        self.changed.emit()

    @Slot()
    def startModel(self):
        try:
            config = self._config()
        except (ValueError, TypeError) as exc:
            self._update(error=str(exc)); return
        action = lambda: self._submit("start", lambda: self.core.start(config), session=True)
        self._apply_or_confirm(config, action)

    @Slot(str)
    def startFor(self, destination):
        if destination not in ("chat", "opencode", "codex") or self.busy:
            return
        try:
            config = self._config()
        except (ValueError, TypeError) as exc:
            self._update(error=str(exc))
            return
        open_code_options = {"mode": self.openCodeMode, "allow_subagents": self.openCodeAllowSubagents}
        project = self.selectedProject.get("path", "")
        if destination == "opencode" and not project:
            project = QFileDialog.getExistingDirectory(None, "Выберите папку проекта для OpenCode")
            if not project:
                return

        def start():
            saved = self.store.add_project(project) if destination == "opencode" else None
            return self.core.start(config), saved

        def ready(value):
            session, saved = value
            if session.get("status") != "ready" or session.get("config") != config.to_dict():
                return
            if destination == "chat":
                self.newChat()
            elif destination == "codex":
                from model_studio.integrations.codex import open_switcher
                self._submit("codex", lambda: open_switcher(self.paths["logs"], session["session_id"]),
                             lambda _: self._update(notice="Подтвердите выбор модели в переключателе Codex."))
            else:
                projects = [saved, *(p for p in self.projects if p["id"] != saved["id"])]
                self._update(selectedProject=saved, projects=projects)
                self.openOpenCode(**open_code_options)

        self._apply_or_confirm(config, lambda: self._submit("start", start, ready, session=True))

    @Slot(str, str)
    def launchResult(self, result_id, destination):
        if self.busy or destination not in ("chat", "opencode"):
            return
        sources = [*self.experimentResults, *self._recommendation_results, *self.results]
        row = next((r for r in sources if r.get("id") == result_id), {})
        self.experiments.apply_saved_result(row, after_apply=lambda: self.startFor(destination))

    @Slot(str, result=bool)
    def checkDeepSession(self, winner_id):
        if (self._closing or self.busy or not winner_id
                or self.deepSession.get("status") in ("checking", "awaiting_confirmation", "running")):
            return False
        from model_studio.benchmarks.deep_session_run import (
            deep_session_view, prepare_deep_session, run_deep_session,
        )

        stop = self._deep_cancel = threading.Event()
        baseline = {"winner_result_id": winner_id}

        def cancelled():
            self._update(deepSession={**baseline, "status": "cancelled",
                                      "message": "Проверка длинной сессии остановлена."})

        def completed(outcome):
            result = outcome["result"]
            if result is None:
                cancelled()
            else:
                message = ("Использован сохранённый замер длинной сессии." if outcome["reused"]
                           else "Проверка длинной сессии сохранена.")
                self._update(deepSession={**deep_session_view(result, winner_id=winner_id), "status": "completed", "message": message,
                                          "reused": outcome["reused"]})
                self._reload_history()
            if outcome.get("restore_error"):
                self._update(error="Не удалось восстановить исходную сессию: " + outcome["restore_error"])

        def begin():
            if stop.is_set() or self._closing:
                cancelled()
                return
            def progress(message):
                self._session_event("deep_session_progress", {**baseline, "message": message})

            self._values["deepSession"] = {**baseline, "status": "running",
                                           "message": "Начинаем проверку длинной сессии…"}
            if not self._submit("deep_session", lambda: run_deep_session(self.core, self.store, winner_id, stop, progress),
                                completed, session=True):
                cancelled()

        def ready(value):
            if stop.is_set() or self._closing:
                cancelled()
                return
            _, config, cached = value
            if cached:
                completed({"result": cached, "reused": True, "restore_error": None})
                return
            if self.busy:
                cancelled()
                return
            self._update(deepSession={**baseline, "status": "awaiting_confirmation",
                                      "message": "Проверяем, можно ли заменить активную сессию."})
            self._apply_or_confirm(config, begin, decline=cancelled,
                                   message="Для проверки будет временно остановлена текущая модель. "
                                           "Подключения прервутся; затем Студия восстановит исходную конфигурацию.")

        accepted = self._submit("deep_session_preflight", lambda: prepare_deep_session(self.core, self.store, winner_id, stop),
                                ready)
        if accepted:
            self._update(deepSession={**baseline, "status": "checking",
                                      "message": "Проверяем конфигурацию и ищем сохранённый замер…"}, error="")
        return accepted

    def _apply_or_confirm(self, config, action, *, decline=None, message=None):
        if self.busy:
            self._update(error="Сначала завершите текущую операцию.")
            return
        if self.session.get("status") == "ready" and self.session.get("config") != config.to_dict():
            self._confirmed_operation = (action, decline) if decline else action
            self.confirmationRequested.emit(message or "Будет остановлена текущая модель и запущена выбранная конфигурация. "
                                                       "Подключение OpenCode и других клиентов прервётся.")
        else:
            action()

    @Slot(bool)
    def confirmOperation(self, accepted):
        action, self._confirmed_operation = self._confirmed_operation, None
        if isinstance(action, tuple):
            action = action[0] if accepted else action[1]
        elif not accepted:
            action = None
        if action:
            action()

    @Slot(bool)
    def unloadModel(self, confirmed=False):
        if self.busy:
            if confirmed:
                self.cancel()
                if "unload" not in self._pending:
                    self._pending["unload"] = (None, True)
                    self.workers.submit("unload", self._unload_session, session=True)
                self._update(notice="Остановка операции и выгрузка модели…")
            return
        self._submit("unload", self._unload_session, session=True)

    def _unload_session(self):
        opencode.stop_web()
        self._session_event("opencode_stopped", {})
        return self.core.unload()

    @Slot()
    def cancel(self):
        self._research_cancel.set()
        self._deep_cancel.set()
        self._hash_cancel.set()
        self.core.cancel()
        if "benchmark" in self._pending:
            self._values["quickBenchmark"].update(status="cancelling", phase="Останавливаем тест…")
        self._update(notice="Остановка операции…")

    @Slot()
    def importLegacy(self):
        folder = QFileDialog.getExistingDirectory(None, "Папка прежнего LLM Meter", str(self.legacy_root))
        if folder:
            self._submit("import", lambda: self.store.import_legacy(folder), lambda _: self.refresh())

    @Slot()
    def addModelFolder(self):
        folder = QFileDialog.getExistingDirectory(None, "Папка с моделями GGUF")
        if folder:
            settings = dict(self.settings)
            settings["model_dirs"] = list(dict.fromkeys([*settings.get("model_dirs", []), folder]))
            self.saveSettings(settings)

    @Slot()
    def addModelFile(self):
        path, _ = QFileDialog.getOpenFileName(None, "Модель GGUF", "", "GGUF (*.gguf)")
        if path:
            settings = dict(self.settings)
            settings["known_files"] = list(dict.fromkeys([*settings.get("known_files", []), path]))
            self.saveSettings(settings)

    @Slot(str)
    def importModel(self, model_id):
        from .library import choose_library_import
        choose_library_import(self, model_id)

    @Slot()
    def chooseLibraryFolder(self):
        folder = QFileDialog.getExistingDirectory(None, "Папка для новых моделей GGUF",
                                                  self.settings.get("library_root", ""))
        if folder:
            self.saveSettings({"library_root": folder})

    @Slot(str, str)
    def downloadModel(self, urls, projector_url):
        from .library import choose_library_download
        choose_library_download(self, urls, projector_url)

    @Slot()
    def cancelLibraryTransfer(self):
        from .library import cancel_library_transfer
        cancel_library_transfer(self)

    @Slot(str)
    def deleteModel(self, model_id):
        active = (self.session.get("config") or {}).get("model_id")
        if model_id == active and self.session.get("status") == "ready":
            self._update(error="Сначала выгрузите эту модель."); return
        self._submit("delete_model", lambda: self.catalog.delete_model(model_id, dict(self.settings)), lambda _: self.refresh(), session=True)

    @Slot(str, str)
    def renameModel(self, model_id, name):
        def saved(row):
            self._values["models"] = [{**m, "name": row["name"], "alias": row["alias"]}
                                      if m["id"] == model_id else m for m in self._values["models"]]
            if self.selectedModel.get("id") == model_id:
                self._values["selectedModel"] = {**self.selectedModel, "name": row["name"], "alias": row["alias"]}
            if (self.session.get("config") or {}).get("model_id") == model_id:
                self._values["session"] = {**self.session, "model_name": row["name"]}
            for key in ("results", "researchResults", "experimentResults"):
                self._values[key] = [{**r, "model_name": row["name"]}
                                     if (r.get("display_model_id") or r.get("model_id")) == model_id else r
                                     for r in self._values.get(key, [])]
            if (self.selectedResult.get("display_model_id") or self.selectedResult.get("model_id")) == model_id:
                self._values["selectedResult"] = {**self.selectedResult, "model_name": row["name"]}
            if self.researchDraft.get("model_id") == model_id:
                self._values["researchDraft"]["model_name"] = row["name"]
            if (self.quickBenchmark.get("config") or {}).get("model_id") == model_id:
                self._values["quickBenchmark"]["model_name"] = row["name"]
            if self.matchingResult.get("model_id") == model_id:
                self._values["matchingResult"]["model_name"] = row["name"]
            self._values["settings"]["model_aliases"] = row.pop("_aliases")
            self._update(notice="Имя модели сохранено.")
        def save():
            row = self.store.rename_model(model_id, name)
            return {**row, "_aliases": self.store.settings().get("model_aliases", {})}
        self._submit("rename_model", save, saved)

    @Slot(str)
    def verifyModel(self, model_id):
        if self.busy:
            self._update(error="Проверка файла доступна после завершения текущей операции."); return
        if "hash" in self._pending:
            return
        cancel = self._hash_cancel = threading.Event()
        def verify():
            try:
                return self.catalog.hash_model(model_id, cancel)
            except InterruptedError:
                return None
        self._submit("hash", verify, lambda result: self.refresh() if result else None)

    @Slot()
    def openProjectFolder(self):
        folder = QFileDialog.getExistingDirectory(None, "Выберите папку проекта для OpenCode")
        if folder:
            def saved(value):
                self._update(selectedProject=value)
                self.refresh()
            self._submit("project", lambda: self.store.add_project(folder), saved)

    @Slot(str)
    def selectProject(self, project_id):
        self._update(selectedProject=next((p for p in self.projects if p["id"] == project_id), {}))

    def _set_open_code_preference(self, key, value):
        if "settings" in self._pending:
            return

        def persist():
            try:
                self.store.set_opencode_preference(key, value)
            except Exception:
                return False
            return True

        def done(saved):
            if saved:
                self._update(settings={**self.settings, key: value}, pendingOpenCodePreferences={})
            else:
                self._update(pendingOpenCodePreferences={}, error="Не удалось сохранить настройку запуска OpenCode.")

        if self._submit("settings", persist, done):
            self._update(pendingOpenCodePreferences={key: value})

    @Slot(str)
    def setOpenCodeMode(self, mode):
        if mode in ("web", "tui") and mode != self.openCodeMode:
            self._set_open_code_preference("opencode_mode", mode)

    @Slot(bool)
    def setOpenCodeAllowSubagents(self, enabled):
        if enabled != self.openCodeAllowSubagents:
            self._set_open_code_preference("opencode_allow_subagents", enabled)

    @Slot()
    def openOpenCode(self, mode=None, *, allow_subagents=None):
        mode = self.openCodeMode if mode is None else mode
        allow_subagents = self.openCodeAllowSubagents if allow_subagents is None else allow_subagents
        snapshot = dict(self.session)
        snapshot["model"] = snapshot.get("model_id") or snapshot.get("model")
        project = self.selectedProject.get("path", "")
        if not project:
            self._update(error="Выберите папку проекта для OpenCode."); return
        configured = self.settings.get("opencode_exe", "")
        def open_client():
            if self.core.snapshot.get("session_id") != snapshot.get("session_id") or self.core.snapshot.get("status") != "ready":
                raise RuntimeError("Сессия изменилась. Откройте OpenCode для текущей модели.")
            prepared = self.core.prepare_external_client()
            prepared["model_name"] = snapshot.get("model_name")
            return opencode.launch(project, prepared, configured, mode=mode, allow_subagents=allow_subagents)

        def opened(value):
            if mode == "tui":
                self._update(notice="OpenCode открыт в отдельном терминале.")
            else:
                self._update(openCode=value, notice="OpenCode открыт в браузере для выбранной папки.")

        self._submit("opencode", open_client, opened, session=True)

    @Slot()
    def stopOpenCode(self):
        self._submit("stop_opencode", opencode.stop_web,
            lambda _: self._update(openCode={}, notice="Веб-сервер OpenCode остановлен. Модель продолжает работать."), session=True)

    @Slot()
    def newChat(self):
        if self.busy:
            self._update(error="Сначала остановите текущий ответ."); return
        self._conversation_id = None
        self._conversation_revision += 1
        self._loading_conversation = False
        self._update(messages=[], pendingImages=[], page=1)

    @Slot(str)
    def selectConversation(self, conversation_id):
        if self.busy:
            self._update(error="Сначала остановите текущий ответ."); return
        self._conversation_id = conversation_id
        self._conversation_revision += 1
        revision = self._conversation_revision
        self._loading_conversation = True
        self._update(messages=[], pendingImages=[])
        def done(value):
            if revision == self._conversation_revision:
                self._loading_conversation = False
                self._update(messages=value)
        self._submit("messages:" + str(revision), lambda: self.store.messages(conversation_id), done)

    @Slot(str)
    def deleteConversation(self, conversation_id):
        if self.busy:
            return
        def done(_):
            if self._conversation_id == conversation_id:
                self.newChat()
            self.refresh()
        self._submit("delete_chat", lambda: self.store.delete_conversation(conversation_id), done)

    @Slot(str)
    def sendMessage(self, text):
        if "images" in self._pending:
            self._update(error="Дождитесь загрузки изображений."); return
        text = text.strip()
        images = [dict(item) for item in self.pendingImages]
        if not text and not images:
            return
        if self._loading_conversation:
            self._update(error="Дождитесь загрузки диалога."); return
        if self.session.get("status") != "ready":
            self._update(error="Сначала запустите модель на странице «Запуск»."); return
        conversation_id = self._conversation_id
        def done(value):
            self._conversation_id = value["conversation_id"]
            self._update(messages=value["messages"], pendingImages=[])
            self._reload_history()
        self._submit("chat", lambda: self.chat_service.send(conversation_id, text, attachments=images), done, session=True)

    @Slot()
    def addChatImages(self):
        if self.busy or "images" in self._pending:
            return
        if self.session.get("status") != "ready" or self.session.get("vision_available") is not True:
            self._update(error="Для изображений запустите модель с подтверждённой поддержкой зрения. Для GGUF выберите mmproj в ручных настройках запуска.")
            return
        files, _ = QFileDialog.getOpenFileNames(None, "Изображения для модели", "", "Изображения (*.png *.jpg *.jpeg)")
        if not files:
            return
        if len(files) + len(self.pendingImages) > 4:
            self._update(error="Можно прикрепить до четырёх изображений к сообщению.")
            return
        previous = list(self.pendingImages)
        def load():
            from model_studio.attachments import import_image
            return [import_image(path, self.store.path.parent) for path in files]
        revision = self._conversation_revision
        def done(items):
            if revision == self._conversation_revision:
                self._update(pendingImages=previous + [self._image_view(item) for item in items])
        self._submit("images", load, done)

    @Slot(str)
    def removeChatImage(self, image_id):
        if not self.busy:
            self._update(pendingImages=[item for item in self.pendingImages if item.get("id") != image_id])

    @Slot()
    def chooseProjector(self):
        model = dict(self.selectedModel)
        if model.get("backend") != "gguf" or not model.get("testable", True):
            return
        candidates = [m for m in self.models if m.get("backend") == "gguf"
                      and m.get("available") and m.get("testable") is False]
        initial = model.get("mmproj_path") or (candidates[0].get("path") if len(candidates) == 1 else "")
        path, _ = QFileDialog.getOpenFileName(None, "Модуль изображений mmproj для выбранной модели",
            initial or str(Path(model["path"]).parent), "Модули GGUF (*.gguf)")
        if path and self._launch_override:
            self._launch_override = replace(self._launch_override, mmproj=path)
            self._values["draft"]["vision"] = True
            self._environment = None
            self._select(model)
            self.changed.emit()
        elif path:
            associations = dict(self.settings.get("model_projectors", {}))
            associations[model["path"]] = path
            self._values["draft"]["vision"] = True
            self.saveSettings({"model_projectors": associations})

    def _result_view(self, result, models=None, include_report=True):
        from model_studio.benchmarks.moe_cache import expert_cache_mib
        models = self.models if models is None else models
        result = dict(result)
        summary = result.get("summary") or {}
        config = result.get("config") or {}
        hardware = (result.get("environment") or {}).get("hardware") or ""
        device = re.fullmatch(r"[^;]+:(\d+)MiB", str(hardware))
        args = config.get("extra_args")
        cache = (expert_cache_mib(args) if isinstance(args, (list, tuple))
                 and all(isinstance(arg, str) for arg in args) else None)
        model = next((m for m in models if m["id"] == result.get("model_id")), {})
        if not model and result.get("legacy_source"):
            # A locator is only a display hint, never proof for recommendations.
            from runtime_profiles import model_key
            locator = str(result.get("model") or "")
            model = next((m for m in models if locator and (
                (m.get("backend") == "gguf" and m.get("path") and model_key(m["path"]) == model_key(locator))
                or (m.get("backend") == "ollama" and result.get("backend") == "ollama"
                    and m.get("tag") == locator and m.get("host") == result.get("host")))), {})
        result.update(context=config.get("context", result.get("requested_context", result.get("context"))),
            display_model_id=model.get("id"),
            model_name=model.get("name", Path(str(result.get("model") or "Модель")).name),
            scenario_seconds=summary.get("median_scenario_seconds"),
            decode_tps=summary.get("median_tokens_per_second"),
            cold_ttft=summary.get("median_ttft_seconds"),
            prefill_seconds=summary.get("total_prefill_seconds"),
            decode_seconds=summary.get("total_decode_seconds"),
            device_total_gib=round(int(device[1]) / 1024, 1) if device else None,
            requested_expert_cache_mib=cache,
            tensor_vram_only="model tensor buffers" in ((result.get("memory") or {}).get("source") or ""),
            benchmark_label="Длинная сессия" if result.get("deep_session") else
                {"chat": "Чат", "opencode": "OpenCode", "documents": "Длинные документы"}.get(
                    result.get("adaptive_goal"), "Агентский сценарий" if (result.get("workload") or {}).get("method") == "studio-agent-v1" else "Архивный замер"),
            vram_gb=round(result["gpu_peak_bytes"] / 2**30, 1) if result.get("gpu_peak_bytes") is not None else None,
            model_vram_gb=round((result.get("memory") or {})["vram_bytes"] / 2**30, 1) if (result.get("memory") or {}).get("vram_bytes") is not None else None)
        if result.get("deep_session"):
            from model_studio.benchmarks.deep_session_run import deep_session_view
            result["deep_session_view"] = deep_session_view(result)
        try:
            from model_studio.benchmarks.reports import report_text
            if include_report:
                result["report"] = report_text(result)
        except ImportError:
            pass
        return result

    @Slot()
    def runBenchmark(self):
        try:
            config = self._config()
        except (ValueError, TypeError) as exc:
            self._update(error=str(exc)); return
        model_name = self.selectedModel.get("name", "Модель")
        def work():
            from model_studio.benchmarks.research import prepare_result, verify_benchmark_model
            verified = verify_benchmark_model(self.store, config, self._research_cancel)
            if self._research_cancel.is_set():
                return None
            self._session_event("progress", {"message": "Запускаем выбранную конфигурацию…"})
            self.core.start(verified)
            if self.core.snapshot["status"] != "ready":
                if self._research_cancel.is_set():
                    return None
                raise RuntimeError(self.core.snapshot.get("error") or "Модель не запустилась.")
            measured = self.core.benchmark()
            self._session_event("progress", {"message": "Сохраняем результат…"})
            result = prepare_result(self.store, verified, measured, client=self.core.client)
            return self.store.save_result(result)
        def done(result):
            if result is None or result["status"] == "cancelled":
                self._values["quickBenchmark"].update(status="cancelled", phase="Тест остановлен.")
            else:
                view = self._result_view(result)
                if result["status"] == "completed":
                    self._values["quickBenchmark"].update(status="completed", phase="Замер сохранён.", result=view)
                else:
                    self._values["quickBenchmark"].update(status="error",
                        phase=result.get("error") or "Тест завершился с ошибкой.", result=view)
                self._update(selectedResult=view)
            self._reload_history()
        def begin():
            self._research_cancel = threading.Event()
            self._values["quickBenchmark"] = dict(status="running", phase="Проверяем файл модели…",
                                                  model_name=model_name, config=config.to_dict())
            self._submit("benchmark", work, done, session=True)
        self._apply_or_confirm(config, begin)

    @Slot("QVariantMap")
    def runResearch(self, plan):
        if self.busy:
            return
        try:
            from model_studio.benchmarks.research import run_research
            config = self._config()
        except (ValueError, TypeError, ImportError) as exc:
            self._update(error=str(exc)); return
        from .experiments import research_input
        plan = dict(research_input(plan))
        maximum = int(plan.get("max_context", 131072))
        plan.setdefault("contexts", sorted({maximum, *(c for c in (32768, 65536, 98304, 102400, 131072) if c <= maximum)}))
        plan.setdefault("max_configs", 12 if plan.get("memory_economy") or plan.get("scope") == "mtp" else 8)
        plan.setdefault("max_draft", 4)
        plan.setdefault("skip_existing", True)
        plan.setdefault("acknowledged_external", plan.get("external_use_acknowledged", False))
        plan.update(identity_verified=self.selectedModel.get("identity_verified", False), artifact_digest=self.selectedModel.get("digest"))
        try:
            from model_studio.benchmarks.research import plan_candidates
            plan_candidates(config, plan)
        except (ValueError, TypeError) as exc:
            self._update(error=str(exc))
            return
        self._research_cancel = threading.Event()
        self._submit("research", lambda: run_research(self.core, self.store, config, plan, self._session_event, self._research_cancel),
            lambda r: (self._update(research=r), self._reload_history()), session=True)

    @Slot(str)
    def resumeResearch(self, job_id):
        from model_studio.benchmarks.research import resume_research
        if self.busy:
            return
        def resume():
            self._research_cancel = threading.Event()
            def done(result):
                model_id = (result.get("plan", {}).get("base_config") or {}).get("model_id", self.historyModelId)
                self.experiments.finish_job(result, model_id)
                self._reload_history()
                self.experiments.load_results()
                if self.researchDraft:
                    self.experiments.invalidate()
            self._submit("research", lambda: resume_research(self.core, self.store, job_id, self._session_event, self._research_cancel),
                done, session=True)
        self._confirmed_operation = resume
        self.confirmationRequested.emit("Завершите запросы OpenCode и других клиентов. Исследование будет переключать модель и настройки; затем восстановит исходную сессию. Продолжить?")

    @Slot(str)
    def selectResult(self, result_id):
        self._update(selectedResult=next((r for r in [*self.experimentResults, *self.researchResults, *self.results] if r["id"] == result_id), {}))

    @Slot(str)
    def showResearch(self, job_id):
        job = next((j for j in self.researchJobs if j["id"] == job_id), None)
        if job is None:
            self._update(error="Задание исследования не найдено."); return
        self._history_research_id = job_id
        self._update(researchResults=[])
        ids = {s.get("result_id") for s in job.get("completed_steps", [])}
        model_id = ((job.get("plan") or {}).get("base_config") or {}).get("model_id")
        def done(rows):
            if self._history_research_id != job_id:
                return
            model = next((m for m in self.models if m["id"] == model_id), None)
            if model:
                self._select(model)
            self._update(researchResults=[self._result_view(r) for r in rows])
        self._submit("research_results:" + job_id,
            lambda: [r for r in self.store.results() if r.get("research_id") == job_id or r["id"] in ids], done)

    @Slot()
    def clearResearchView(self):
        self._history_research_id = None
        self._update(researchResults=[])

    @Slot(str)
    def applyRecommendation(self, key):
        rec = next((r for r in [*self.goalProfiles, *self.recommendations]
                    if r.get("key") == key and r.get("available")), None)
        if not rec:
            return
        result = next((r for r in [*self._recommendation_results, *self.results]
                       if r["id"] == rec["result_id"]), {})
        self.experiments.apply_saved_result(result)

    @Slot(str)
    def copyText(self, text):
        QGuiApplication.clipboard().setText(text)
        self._update(notice="Скопировано в буфер обмена.")

    @Slot()
    def copyReport(self):
        if self.selectedResult:
            from model_studio.benchmarks.reports import report_text
            self.copyText(report_text(self.selectedResult))

    @Slot("QVariantMap")
    def copyReports(self, filters):
        """Copy all matching stored rows, independent of UI pagination."""
        from model_studio.benchmarks.reports import reports_text
        filters = dict(filters)
        model, models = dict(self.selectedModel), list(self.models)
        research_id = str(filters.get("research_id") or "")
        def work():
            rows = self.store.results()
            if filters.get("all_model"):
                from model_studio.benchmarks.reports import model_report_text
                if not model.get("id"):
                    raise ValueError("Выберите модель для сводного отчёта.")
                rows = [self._result_view(r, models, include_report=False) for r in rows]
                rows = [r for r in rows if (r.get("display_model_id") or r.get("model_id")) == model["id"]]
                if not rows:
                    raise ValueError("Для выбранной модели пока нет сохранённых замеров.")
                return {"text": model_report_text(rows, str(model.get("name") or "Модель")), "count": len(rows)}
            job = None
            if research_id:
                job = next((j for j in self.store.research_jobs() if j["id"] == research_id), None)
                if job is None:
                    raise ValueError("Задание исследования не найдено.")
                result_ids = {step.get("result_id") for step in job.get("completed_steps", [])}
                rows = [r for r in rows if r.get("research_id") == research_id or r.get("id") in result_ids]
                rows.sort(key=lambda r: (r.get("created_at", ""), r["id"]))
                title = "Исследование целиком · " + str(job.get("created_at", research_id))
            else:
                rows = [self._result_view(r, models, include_report=False) for r in rows]
                rows = [r for r in rows if
                    (not model.get("id") or (r.get("display_model_id") or r.get("model_id")) == model["id"])
                    and (not filters.get("context") or str(r.get("context")) == str(filters["context"]))
                    and (not filters.get("status") or r.get("status") == filters["status"])
                    and (not filters.get("backend") or (r.get("config") or {}).get("backend", r.get("backend")) == filters["backend"])]
                if not rows:
                    raise ValueError("Для выбранной модели и фильтров нет сохранённых замеров.")
                title = "Все отчёты · " + str(model.get("name") or "Все модели")
                title += " · " + ", ".join(f"{k}: {filters.get(k) or 'все'}" for k in ("context", "status", "backend"))
            return {"text": reports_text(rows, title, job), "count": len(rows)}
        def copied(result):
            QGuiApplication.clipboard().setText(result["text"])
            self._update(notice=f"Сводный отчёт скопирован. Замеров: {result['count']}.")
        self._submit("copy_reports", work, copied)

    @Slot()
    def copyModelReport(self):
        self.copyReports({"all_model": True})

    @Slot()
    def exportReport(self):
        if self.selectedResult:
            from model_studio.benchmarks.reports import export_result
            result = dict(self.selectedResult)
            self._submit("export", lambda: export_result(result, self.paths["reports"]), lambda p: self._update(notice="Отчёт сохранён: " + str(p)))

    @Slot()
    def openReports(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.paths["reports"])))

    @Slot()
    def ensureResearchDraft(self):
        self.experiments.ensure()

    @Slot(str)
    def selectResearchModel(self, model_id):
        self.experiments.select_model(model_id)

    @Slot(str, "QVariant")
    def setResearchOption(self, key, value):
        self.experiments.set_option(key, value)

    @Slot()
    def copyLaunchToResearch(self):
        self.experiments.copy_launch()

    @Slot()
    def refreshResearchPreview(self):
        self.experiments.invalidate()

    @Slot()
    def startExperiment(self):
        self.experiments.start()

    @Slot(str)
    @Slot(str, str)
    def selectHistoryModel(self, model_id, scope="model"):
        self.experiments.select_history_model(model_id, scope)

    @Slot(str)
    def setExperimentScope(self, scope):
        self.experiments.set_scope(scope)

    @Slot(str)
    def applyExperimentResult(self, result_id):
        self.experiments.apply_result(result_id)

    @Slot()
    def cloneExperiment(self):
        self.experiments.clone()

    @Slot()
    def cancelResearch(self):
        self.cancel()

    @Slot(str)
    def copyExperimentReport(self, scope):
        snapshot = self.experiments.report_snapshot()
        self._submit("experiment_report", lambda: self.experiments.report(scope, snapshot), self.copyText)

    @Slot(str)
    def exportExperimentReport(self, scope):
        path, _ = QFileDialog.getSaveFileName(None, "Сохранить отчёт",
            str(self.paths["reports"] / "исследование.md"), "Markdown (*.md);;Текст (*.txt)")
        if not path:
            return
        snapshot = self.experiments.report_snapshot()
        def write():
            text = self.experiments.report(scope, snapshot)
            Path(path).write_text(text, encoding="utf-8")
            return path
        self._submit("experiment_export", write, lambda p: self._update(notice="Отчёт сохранён: " + p))

    @Slot("QVariantMap")
    def saveSettings(self, values):
        values = dict(values)
        merged = {**self.settings, **values}
        hosts = dict(merged.get("backend_hosts", {}))
        if "ollama_host" in values:
            hosts["Ollama"] = values["ollama_host"]
        if "llama_host" in values:
            hosts["llama.cpp"] = values["llama_host"]
            merged["managed_host"] = values["llama_host"]
        if "opencode_path" in values:
            merged["opencode_exe"] = values["opencode_path"]
        merged["backend_hosts"] = hosts
        for alias in ("ollama_host", "llama_host", "opencode_path", "reports_dir", "ollama_available", "llama_available", "environment"):
            merged.pop(alias, None)
        self._submit("settings", lambda: self.store.save_settings(merged), lambda _: self.refresh())

    @Slot()
    def chooseRuntime(self):
        path, _ = QFileDialog.getOpenFileName(None, "Исполняемый файл llama-server", "", "Приложения (*.exe)")
        if path:
            self.saveSettings({"server_exe": path})

    @Slot(str)
    def assignRuntime(self, profile_id):
        model = self.selectedModel
        if model.get("backend") != "gguf":
            return
        if profile_id and profile_id not in self.settings.get("runtime_profiles", {}):
            self._update(error="Профиль runtime не найден.")
            return
        from runtime_profiles import model_key
        key = model_key(model["path"])
        associations = {p: v for p, v in self.settings.get("model_profiles", {}).items() if model_key(p) != key}
        if profile_id:
            associations[model["path"]] = profile_id
        self._clear_launch_override()
        self.saveSettings({"model_profiles": associations})

    @Slot()
    def chooseOpenCode(self):
        path, _ = QFileDialog.getOpenFileName(None, "Исполняемый файл OpenCode", "", "Приложения (*.exe)")
        if path:
            self.saveSettings({"opencode_exe": path})

    @Slot()
    def loadMoreResults(self):
        offset = len(self.results)
        def done(rows):
            self._update(results=[*self.results, *(self._result_view(r) for r in rows)], hasMoreResults=len(rows) == 200)
        self._submit("more_results", lambda: self.store.results(limit=200, offset=offset), done)

    @Slot()
    def loadMoreConversations(self):
        offset = len(self.conversations)
        self._submit("more_chats", lambda: self.store.conversations(limit=200, offset=offset),
            lambda rows: self._update(conversations=[*self.conversations, *rows], hasMoreConversations=len(rows) == 200))

    @Slot()
    def backup(self):
        path = self.paths["backups"] / ("studio-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S") + ".studio-backup")
        self._submit("backup", lambda: self.store.backup(path), lambda p: self._update(notice="Резервная копия: " + str(p)))

    @Slot()
    def restoreBackup(self):
        if self.session.get("status") == "ready":
            self._update(error="Перед восстановлением выгрузите модель."); return
        if self.busy or self._pending:
            self._update(error="Для восстановления дождитесь завершения фоновых операций."); return
        path, _ = QFileDialog.getOpenFileName(None, "Восстановить резервную копию", str(self.paths["backups"]), "Резервная копия (*.studio-backup *.db)")
        if path:
            self._submit("restore", lambda: self.store.restore_backup(path), lambda _: self.refresh(), session=True)

    @Slot()
    def clearError(self):
        self._update(error="")

    @Slot(bool, result=bool)
    def requestClose(self, confirmed=False):
        if self._closed:
            return True
        if self.needsCloseConfirmation and not confirmed:
            return False
        if self._closing:
            return False
        self.cancel()
        if "library_import" in self._pending:
            self.cancelLibraryTransfer()
        self._closing = True
        if not self.launchProfilesBusy:
            self._begin_shutdown()
        return False

    def _begin_shutdown(self):
        self._pending["shutdown"] = (None, True)
        self.workers.submit("shutdown", self._unload_session, session=True)
