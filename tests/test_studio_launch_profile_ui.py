"""Exercise the actual launch page controls without a model server."""

from pathlib import Path
import unittest

import test_studio_desktop as support

if support.QApplication is not None:
    from PySide6.QtCore import QPointF, Qt, QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuick import QQuickWindow, QSGRendererInterface
    from PySide6.QtQuickControls2 import QQuickStyle
    from PySide6.QtTest import QTest


@unittest.skipIf(support.QApplication is None, "PySide6 is not installed")
class LaunchProfileUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        support.StudioDesktopTests.setUpClass()
        cls.app = support.StudioDesktopTests.app
        QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Software)
        QQuickStyle.setStyle("Fusion")

    def setUp(self):
        support.StudioDesktopTests.setUp(self)
        support.StudioDesktopTests._model(self)
        self.engine = QQmlApplicationEngine()
        self.engine.rootContext().setContextProperty("studio", self.studio)
        main = Path(__file__).resolve().parents[1] / "src/model_studio/desktop/qml/Main.qml"
        self.engine.load(QUrl.fromLocalFile(str(main)))
        self.assertTrue(self.engine.rootObjects())
        self.window = self.engine.rootObjects()[0]
        self.window.resize(1200, 900)
        self.window.requestActivate()
        self.addCleanup(self.close_window)
        QTest.qWait(70)

    def close_window(self):
        self.studio._closed = True
        self.window.close()
        self.engine.deleteLater()
        self.app.processEvents()

    def item(self, name, *, include_hidden=False):
        # Repeater delegates live in the scene graph, not in QObject's parent tree.
        def find(parent):
            if parent.objectName() == name:
                return parent
            for child in parent.childItems():
                if include_hidden or child.isVisible():
                    found = find(child)
                    if found:
                        return found
            return None

        from PySide6.QtCore import QObject
        item = find(self.window.contentItem()) or self.window.findChild(QObject, name)
        self.assertIsNotNone(item, name)
        return item

    def click(self, name):
        item = self.item(name)
        self.assertTrue(item.property("visible"), name)
        self.assertTrue(item.property("enabled"), name)
        where = item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint()
        self.assertTrue(self.window.contentItem().contains(QPointF(where)), (name, where))
        QTest.mouseClick(self.window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, where)
        QTest.qWait(70)

    def escape(self):
        QTest.keyClick(self.window, Qt.Key.Key_Escape)
        QTest.qWait(70)

    def test_why_profile_opens_the_deciding_job_without_applying_settings(self):
        studio = self.studio
        current = studio._config().to_dict()
        studio._update(goalProfiles=[dict(key="opencode", title="Для OpenCode", available=True,
                                          result_id="old", decision_job_id="new", context=131072,
                                          decode_tps=53.1, exact_current=True)])
        self.window.resize(1000, 680)
        QTest.qWait(60)
        self.click("explainLaunchProfileButton")
        self.assertEqual(self.window.property("currentPage"), 3)
        self.assertEqual(self.item("researchPage").property("view"), "results")
        self.assertEqual(studio.experimentScope, "new")
        self.assertEqual(studio.historyModelId, current["model_id"])
        self.assertEqual(studio._config().to_dict(), current)
        self.assertFalse(self.core.started)

    def test_stop_belongs_to_running_session_and_is_next_to_status(self):
        names = ("stopModelByStatus", "stopModelInStatusBar")
        for name in names:
            self.assertFalse(self.item(name, include_hidden=True).property("visible"))
        session = dict(status="ready", session_id="first", model_name="Работающая модель", vision_available=True)
        self.studio._update(session=session)
        self.window.resize(1000, 640)
        QTest.qWait(70)
        status = self.item("launchModelStatus")
        button = self.item(names[0])
        gap = button.mapToScene(QPointF()).x() - status.mapToScene(QPointF(status.width(), 0)).x()
        self.assertTrue(0 <= gap <= 12, gap)
        self.click(names[0])
        dialog = self.item("unloadModelDialog")
        self.assertEqual(dialog.property("model"), session["model_name"])
        self.escape()
        self.assertNotIn("unload", self.workers.jobs)
        self.click(names[1])
        self.studio._update(session={**session, "session_id": "replacement"})
        self.click("confirmStopModel")
        self.assertNotIn("unload", self.workers.jobs)
        self.studio._update(page=1)
        QTest.qWait(70)
        self.click("stopModelInChat")
        self.click("confirmStopModel")
        self.assertIn("unload", self.workers.jobs)

    def persist(self):
        pending = [name for name in self.workers.jobs if "launch_profile" in name]
        self.assertEqual(len(pending), 1)
        self.workers.complete(pending[0])
        self.studio._pump()
        QTest.qWait(70)

    def test_back_and_escape_keep_draft_and_escape_respects_save_dialog(self):
        self.click("openManualLaunchButton")
        self.studio.setDraft("context", 131072)
        self.click("openSaveLaunchProfileButton")
        dialog = self.item("saveLaunchProfileDialog")
        self.assertTrue(dialog.property("visible"))
        self.assertEqual(self.item("launchProfileNameField").property("text"), "128K")
        self.escape()
        self.assertFalse(dialog.property("visible"))
        self.assertTrue(self.item("launchPage").property("manual"))

        self.click("modelSelect")
        self.assertTrue(self.item("modelSelect").property("popupVisible"))
        self.escape()
        self.assertFalse(self.item("modelSelect").property("popupVisible"))
        self.assertTrue(self.item("launchPage").property("manual"))

        self.click("backFromManualLaunchButton")
        self.assertFalse(self.item("launchPage").property("manual"))
        self.assertEqual(self.studio.draft["context"], 131072)
        self.click("openManualLaunchButton")
        self.escape()
        self.assertFalse(self.item("launchPage").property("manual"))
        self.assertEqual(self.studio.draft["context"], 131072)
        self.assertEqual(self.core.started, [])

    def test_save_edit_duplicate_confirmation_apply_and_delete(self):
        self.click("openManualLaunchButton")
        self.studio.setDraft("context", 131072)
        self.click("openSaveLaunchProfileButton")
        self.item("launchProfileNameField").setProperty("text", "Проекты")
        self.click("confirmSaveLaunchProfileButton")
        self.persist()
        profile = self.studio.userLaunchProfiles[0]
        self.assertEqual(profile["name"], "Проекты")
        self.assertEqual(profile["config"]["context"], 131072)

        self.click("backFromManualLaunchButton")
        self.click("editSavedLaunchProfileButton")
        self.assertTrue(self.item("launchPage").property("manual"))
        self.studio.setDraft("context", 65536)
        self.click("openSaveLaunchProfileButton")
        field = self.item("launchProfileNameField")
        self.assertEqual(field.property("text"), "Проекты")
        field.setProperty("text", "  ПРОЕКТЫ  ")
        self.assertEqual(self.item("confirmSaveLaunchProfileButton").property("text"), "Заменить профиль")
        QTest.keyClick(self.window, Qt.Key.Key_Return)
        self.assertTrue(self.item("saveLaunchProfileDialog").property("visible"))
        self.assertEqual(self.studio.userLaunchProfiles[0]["config"]["context"], 131072)
        self.click("confirmSaveLaunchProfileButton")
        self.persist()
        self.assertEqual(len(self.studio.userLaunchProfiles), 1)
        self.assertEqual(self.studio.userLaunchProfiles[0]["config"]["context"], 65536)

        self.click("backFromManualLaunchButton")
        self.studio.setDraft("context", 32768)
        self.click("applySavedLaunchProfileButton")
        self.assertEqual(self.studio.draft["context"], 65536)
        self.assertEqual(self.core.started, [])
        self.click("deleteSavedLaunchProfileButton")
        self.escape()
        self.assertEqual(len(self.studio.userLaunchProfiles), 1)
        self.click("deleteSavedLaunchProfileButton")
        self.click("confirmDeleteLaunchProfileButton")
        self.persist()
        self.assertEqual(self.studio.userLaunchProfiles, [])


    def test_unavailable_profile_retains_reason_and_removal_without_apply_or_edit(self):
        config = {**self.studio._config().to_dict(), "kv_type": "q8_0"}
        self.studio._update(launchProfileRows=[{"id": "incompatible", "name": "Недоступный профиль",
            "model_id": self.studio.selectedModel["id"], "config": config}])
        QTest.qWait(70)
        self.assertFalse(self.studio.userLaunchProfiles[0]["available"])
        for name in ("applySavedLaunchProfileButton", "editSavedLaunchProfileButton"):
            self.assertFalse(self.item(name, include_hidden=True).property("visible"))
        self.assertTrue(self.item("deleteSavedLaunchProfileButton").property("visible"))
        reason = self.item("unavailableLaunchProfileReason")
        self.assertTrue(reason.property("visible"))
        self.assertRegex(reason.property("text"), "[А-Яа-я]")

    def test_codex_button_waits_for_matching_session_before_opening_picker(self):
        from unittest.mock import patch

        self.window.resize(752, 640)
        QTest.qWait(70)
        for name in ("codexButton", "tuneButton", "openManualLaunchButton"):
            button = self.item(name)
            right = button.mapToScene(QPointF(button.width(), 0)).x()
            self.assertLessEqual(right, self.window.width(), name)

        with patch("model_studio.integrations.codex.open_switcher") as open_switcher:
            self.click("codexButton")
            self.assertNotIn("codex", self.workers.jobs)
            self.workers.complete("start")
            self.core.snapshot["config"] = {"model_id": "unexpected"}
            self.studio._pump()
            self.assertNotIn("codex", self.workers.jobs)

            self.click("codexButton")
            self.workers.complete("start")
            self.studio._pump()
            open_switcher.assert_not_called()
            self.workers.complete("codex")
            self.studio._pump()
            open_switcher.assert_called_once_with(self.paths["logs"], self.core.snapshot["session_id"])
            self.assertIn("Подтвердите", self.studio.notice)

    def test_opencode_mode_applies_to_both_project_actions(self):
        from unittest.mock import patch

        self.window.resize(1280, 980)
        project = self.store.add_project(str(self.root))
        self.studio._update(selectedProject=project, projects=[project])
        self.assertTrue(self.item("openCodeBrowserModeButton").property("checked"))
        self.assertFalse(self.item("allowOpenCodeSubagentsCheckBox").property("checked"))
        self.click("openCodeTerminalModeButton")
        self.assertTrue(self.item("openCodeTerminalModeButton").property("checked"))
        self.assertTrue(self.studio.openCodePreferencesSaving)
        self.workers.complete("settings")
        self.studio._pump()
        self.assertEqual(self.store.settings()["opencode_mode"], "tui")
        self.click("allowOpenCodeSubagentsCheckBox")
        self.assertTrue(self.item("allowOpenCodeSubagentsCheckBox").property("checked"))
        self.assertNotIn("start", self.workers.jobs)
        self.workers.complete("settings")
        self.studio._pump()
        self.assertTrue(self.store.settings()["opencode_allow_subagents"])

        with patch.object(self.studio, "openOpenCode") as open_code:
            for name in ("openCodeButton", "openSelectedProjectButton"):
                self.assertEqual(self.item(name).property("text"), "OpenCode в терминале")
                self.click(name)
                self.workers.complete("start")
                self.studio._values["session"] = dict(self.core.snapshot)
                self.studio._pump()
            self.assertEqual([call.kwargs for call in open_code.call_args_list], [{"mode": "tui", "allow_subagents": True}] * 2)

            self.click("openCodeBrowserModeButton")
            self.workers.complete("settings")
            self.studio._pump()
            self.assertEqual(self.store.settings()["opencode_mode"], "web")
            self.assertEqual(self.item("openCodeButton").property("text"), "OpenCode в браузере")
            self.assertEqual(self.item("openSelectedProjectButton").property("text"), "OpenCode в браузере")
            for name in ("openCodeButton", "openSelectedProjectButton"):
                self.click(name)
                self.workers.complete("start")
                self.studio._values["session"] = dict(self.core.snapshot)
                self.studio._pump()
            self.assertEqual([call.kwargs for call in open_code.call_args_list],
                             [{"mode": "tui", "allow_subagents": True}] * 2
                             + [{"mode": "web", "allow_subagents": True}] * 2)
            self.click("allowOpenCodeSubagentsCheckBox")
            self.workers.complete("settings")
            self.studio._pump()
            self.assertFalse(self.store.settings()["opencode_allow_subagents"])
            self.click("openCodeButton")
            self.workers.complete("start")
            self.studio._values["session"] = dict(self.core.snapshot)
            self.studio._pump()
            self.assertEqual(open_code.call_args.kwargs, {"mode": "web", "allow_subagents": False})

    def test_startup_shows_catalog_check_instead_of_missing_model_and_enables_launch_afterwards(self):
        model = self.studio.selectedModel
        self.studio._update(models=[], selectedModel={}, catalogStatus="loading", catalogPreview=[{"id": model["id"],
            "name": model["name"], "backend": model["backend"]}])
        QTest.qWait(70)
        self.assertIn("Проверяем", self.item("launchCatalogStatus").property("text"))
        self.assertFalse(self.item("openCodeButton", include_hidden=True).property("visible"))
        self.studio.page = 2
        QTest.qWait(70)
        self.assertTrue(self.item("modelsPage").property("showingPreview"))
        self.assertEqual(self.item("modelsPage").property("listedModels").toVariant()[0]["id"], model["id"])
        self.studio._update(models=[{**model, "available": True}], selectedModel={**model, "available": True},
                            catalogStatus="ready", catalogPreview=[])
        self.studio.page = 0
        QTest.qWait(70)
        self.assertTrue(self.item("openCodeButton").property("enabled"))

    def test_compact_launch_status_keeps_words_and_stop_button_visible(self):
        self.window.resize(752, 640)
        for state, busy, research, expected in (
            ("ready", False, {}, "Работает"),
            ("ready", True, {"status": "running"}, "Занята исследованием"),
            ("disconnected", False, {}, "Нет соединения"),
            ("stopped", False, {}, "Сервер остановлен"),
        ):
            with self.subTest(state=state, busy=busy):
                self.studio._update(session={"status": state}, busy=busy, research=research)
                QTest.qWait(70)
                status = self.item("launchModelStatus")
                self.assertEqual(status.property("text"), expected)
                self.assertEqual(status.property("lineCount"), 1)
                self.assertGreaterEqual(status.width(), status.property("contentWidth"))
                right = status.mapToScene(QPointF(status.width(), 0)).x()
                self.assertLessEqual(right, self.window.width() - 12)
                stop = self.item("stopModelByStatus", include_hidden=True)
                self.assertEqual(stop.property("visible"), state == "ready")
                if state == "ready":
                    self.assertLessEqual(stop.mapToScene(QPointF(stop.width(), 0)).x(), self.window.width() - 12)
