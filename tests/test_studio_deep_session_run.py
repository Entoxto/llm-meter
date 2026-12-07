from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from model_studio.benchmarks import deep_session_run as runner
from model_studio.benchmarks.adaptive_workload import OPENCODE_METHOD
from model_studio.benchmarks.recommendations import recommendations
from model_studio.benchmarks.reports import report_text
from model_studio.configuration import LaunchConfig
from model_studio.platform.paths import ensure_data_dirs
from model_studio.storage import Store

try:
    from PySide6.QtWidgets import QApplication
    from model_studio.desktop.controllers import Studio
except ImportError:
    QApplication = None


class Session:
    def __init__(self, initial=None):
        self.snapshot = {"status": "ready", "config": initial.to_dict()} if initial else {"status": "stopped"}
        self.client = self
        self.model_id = "fixture"
        self.cancel_event = threading.Event()
        self.starts = []
        self.unloads = 0
        self.leases = 0
        self.restoring = False
        self.context = initial.context if initial else 0

    @contextmanager
    def research_operation(self):
        self.leases += 1
        yield self

    def start(self, config, **kwargs):
        self.starts.append(config)
        self.context = config.context
        self.snapshot = {"status": "ready", "config": config.to_dict()}
        return self.snapshot

    def resident(self, model):
        return {"context_length": self.context}

    def cancel(self):
        self.cancel_event.set()

    def begin_restoration(self):
        self.restoring = True
        self.cancel_event = threading.Event()

    def unload(self):
        self.unloads += 1
        self.snapshot = {"status": "stopped"}


def measurements(context=131072, *, legacy=False, found=2, visible=True):
    deep = runner.resolve_deep_depth(context)
    rows = []
    for depth in (4096, deep):
        rows.extend([
            {"tag": f"cold-{depth}", "input": depth, "processed": depth, "cached": 0, "generated": 12,
             "prompt_s": 1.5, "decode_tps": 50, "first_token_s": 1.6, "first_visible_s": 1.7, "wall_s": 2},
            {"tag": f"warm-{depth}", "input": depth + 50, "processed": 25, "cached": depth + 25,
             "generated": 192, "prompt_s": .3, "decode_tps": 65, "first_token_s": .35,
             "first_visible_s": .5, "wall_s": 3},
        ])
    result = {"method": runner.LEGACY_DEEP_SESSION_METHOD if legacy else runner.DEEP_SESSION_METHOD,
              "base_depth": 4096, "deep_depth": deep, "measurements": rows}
    if not legacy:
        result["fact_check"] = {"depth": deep, "required": 3, "found": found,
                                "positions": {name: index < found for index, name in enumerate(("start", "middle", "end"))},
                                "visible_answer": visible, "input": deep + 80, "processed": 50,
                                "cached": deep + 30, "wall_s": 1.25}
    return result


class RunnerFixture:
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.paths = ensure_data_dirs(self.root / "app")
        self.store = Store(self.paths["database"])
        model = self.store.upsert_model({"backend": "gguf", "locator": "fixture",
                                         "identity_verified": True, "digest": "fixture-digest"})
        self.config = LaunchConfig("fixture.gguf", model_id=model["id"], executable="fixture-server.exe",
                                   context=131072)
        self.environment = {"backend": self.config.backend, "host": self.config.host, "verified": True,
                            "runtime_build": "fixture", "hardware": "fixture", "driver": "fixture"}
        self.artifact = runner._artifact(self.store, self.config)
        self.winner = self.store.save_result({
            "model_id": model["id"], "status": "completed", "config": self.config.to_dict(),
            "effective_config": self.config.to_dict(), "effective_config_verified": True,
            "artifact": self.artifact, "environment": self.environment, "comparison_eligible": True,
            "workload": {"method": OPENCODE_METHOD, "signature": "fixture"},
            "summary": {"median_scenario_seconds": 9}, "goal_evidence": {"validated": True},
        })
        for attribute, value in (("verify_benchmark_model", self.config), ("environment_snapshot", self.environment)):
            mocked = patch.object(runner, attribute, return_value=value)
            mocked.start()
            self.addCleanup(mocked.stop)

class RunnerTests(RunnerFixture, unittest.TestCase):
    def test_summary_uses_full_retrieval_on_matching_profile_only(self):
        complete = runner.build_deep_session_result(self.winner, measurements(found=3))
        partial = runner.build_deep_session_result(self.winner, measurements(found=2))
        legacy = runner.build_deep_session_result(self.winner, measurements(legacy=True))
        different = deepcopy(complete)
        different["config"]["mtp"] = not different["config"]["mtp"]
        rows = [partial, legacy, different]
        self.assertEqual(runner.deep_session_summary(self.winner, rows)["deep_verified_input"], 0)
        self.assertEqual(runner.deep_session_summary(self.winner, rows + [complete])["deep_verified_input"], 122880)

    def test_import_date_reuses_matching_winner_without_session_mutation(self):
        recorded = runner.build_deep_session_result(self.winner, measurements(), created_at="2026-12-07T08:03:00+00:00")
        archived = self.store.save_result(recorded)
        session = Session()
        with patch.object(runner, "measure_deep_session") as inference:
            answer = runner.run_deep_session(session, self.store, self.winner["id"])
        inference.assert_not_called()
        self.assertEqual(answer, {"result": archived, "restore_error": None, "reused": True})
        self.assertEqual(session.leases, 0)
        self.assertEqual(runner.deep_session_view(archived)["created_at"], "2026-12-07T08:03:00+00:00")
        self.assertFalse(any(card["available"] for card in recommendations(
            [archived], self.config.to_dict(), current_environment=self.environment)))
        self.assertNotIn("long_context", archived)
        self.assertIn("Замеры длинной сессии", report_text(archived))

    def test_v1_archive_is_viewable_but_is_not_reused_for_v2(self):
        session = Session()
        old = self.store.save_result(runner.build_deep_session_result(self.winner, measurements(legacy=True),
                                                                      created_at="2026-12-07T08:03:00+00:00"))
        old_view = runner.deep_session_view(old)
        self.assertTrue(old_view["needs_fact_check"])
        self.assertFalse(old_view["has_fact_check"])
        self.assertNotIn("fact_check", old_view)
        self.assertIn("без проверки фактов", report_text(old))
        self.assertEqual(runner.find_deep_session(self.winner, [old]), old)
        self.assertIsNone(runner.find_deep_session(self.winner, [old], current_only=True))
        with patch.object(runner, "measure_deep_session", return_value=measurements(found=0)) as invoke:
            outcome = runner.run_deep_session(session, self.store, self.winner["id"])
        invoke.assert_called_once()
        current = outcome["result"]
        self.assertNotEqual(current["id"], old["id"])
        self.assertEqual(self.store.result(old["id"]), old)
        self.assertEqual(runner.find_deep_session(self.winner, [old, current]), current)
        self.assertEqual(list(runner.compatible_deep_sessions(self.winner, [old, current])), [old, current])
        view = runner.deep_session_view(current)
        self.assertTrue(view["has_fact_check"])
        self.assertFalse(view["needs_fact_check"])
        self.assertEqual(view["fact_check"]["found"], 0)
        self.assertIn("Найдено 0 из 3 фактов.", report_text(current))

    def test_current_runner_does_not_save_legacy_measurements_as_a_new_check(self):
        session = Session()
        with patch.object(runner, "measure_deep_session", return_value=measurements(legacy=True)):
            with self.assertRaisesRegex(ValueError, "актуальной методики"):
                runner.run_deep_session(session, self.store, self.winner["id"])
        self.assertEqual(len(self.store.results()), 1)
        self.assertEqual(session.unloads, 1)

    def test_absence_of_visible_answer_is_valid_and_different_from_visible_zero(self):
        record = runner.build_deep_session_result(self.winner, measurements(found=0, visible=False))
        self.assertEqual(runner.find_deep_session(self.winner, [record], current_only=True), record)
        view = runner.deep_session_view(record)
        self.assertTrue(view["has_fact_check"])
        self.assertFalse(view["fact_check"]["visible_answer"])
        self.assertIn("Сервер не вернул видимый ответ", report_text(record))
        self.assertNotIn("Найдено 0", report_text(record))

    def test_v2_fact_check_validates_same_cache_and_position_consistency(self):
        for changed in (
            {"found": 3},
            {"visible_answer": False},
            {"positions": {"start": 1, "middle": True, "end": False}},
            {"input": 122961},
            {"cached": 122879, "processed": 81},
            {"depth": 4096},
        ):
            with self.subTest(changed=changed):
                invalid = measurements()
                invalid["fact_check"].update(changed)
                with self.assertRaises(ValueError):
                    runner.build_deep_session_result(self.winner, invalid)

    def test_live_check_saves_four_turns_and_restores_active_session(self):
        original = replace(self.config, context=32768)
        session = Session(original)
        calls = []

        def observe(client, model, context, stop, progress):
            self.assertIs(client, session.client)
            self.assertEqual(context, 131072)
            progress("Проверяем продолжение из кэша")
            return measurements(context)

        with patch.object(runner, "measure_deep_session", side_effect=observe):
            answer = runner.run_deep_session(session, self.store, self.winner["id"], progress=calls.append)
        self.assertEqual(session.starts, [self.config, original])
        self.assertTrue(session.restoring)
        self.assertEqual(answer["result"]["deep_session"]["winner_result_id"], self.winner["id"])
        self.assertEqual(len(answer["result"]["deep_session"]["measurements"]), 4)
        self.assertIn("Проверяем продолжение из кэша", calls)
        self.assertEqual(len(self.store.results(self.config.model_id)), 2)

    def test_cancel_during_measurement_does_not_save_or_leave_test_runtime(self):
        session, cancel = Session(), threading.Event()

        def stopped(*args):
            cancel.set()
            return measurements()

        with patch.object(runner, "measure_deep_session", side_effect=stopped):
            answer = runner.run_deep_session(session, self.store, self.winner["id"], cancel)
        self.assertIsNone(answer["result"])
        self.assertEqual(session.unloads, 1)
        self.assertEqual(len(self.store.results()), 1)

    def test_failed_probe_restores_active_session_without_saving_partial_evidence(self):
        original = replace(self.config, context=32768)
        session = Session(original)
        with patch.object(runner, "measure_deep_session", side_effect=RuntimeError("Недостаточно кэша")):
            with self.assertRaisesRegex(RuntimeError, "Недостаточно кэша"):
                runner.run_deep_session(session, self.store, self.winner["id"])
        self.assertEqual(session.starts, [self.config, original])
        self.assertEqual(len(self.store.results()), 1)

    def test_partial_or_mismatched_history_is_not_reused(self):
        staged = runner.build_deep_session_result(self.winner, measurements())
        different = {**self.winner, "id": "different"}
        self.assertEqual(runner.find_deep_session(different, [staged]), staged)
        view = runner.deep_session_view(staged, winner_id=different["id"])
        self.assertEqual(view["winner_result_id"], different["id"])
        self.assertEqual(view["source_winner_result_id"], self.winner["id"])
        for edited in ({"environment": {**self.environment, "runtime_build": "different"}},
                       {"artifact": {**self.artifact, "digest": "different"}},
                       {"effective_config": {**self.config.to_dict(), "context": 65536}}):
            self.assertIsNone(runner.find_deep_session(self.winner, [{**staged, **edited}]))
        for invalid in (
            {"cached": 0, "processed": 4146},
            {"decode_tps": None},
        ):
            damaged = deepcopy(staged)
            damaged["deep_session"]["measurements"][1].update(invalid)
            self.assertIsNone(runner.find_deep_session(self.winner, [damaged]))
        with patch.object(runner, "environment_snapshot", return_value={**self.environment, "driver": "new"}):
            with self.assertRaisesRegex(ValueError, "среда изменились"):
                runner.run_deep_session(Session(), self.store, self.winner["id"])


@unittest.skipIf(QApplication is None, "PySide6 is not installed")
class StudioEntryTests(RunnerFixture, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        super().setUp()
        self.studio = Studio(self.store, self.paths, self.root, initialize=False)
        self.studio._timer.stop()
        self.studio._reload_history = lambda: None
        self.addCleanup(self.studio.deleteLater)
        self.addCleanup(self.studio.workers.shutdown)

    def wait(self, predicate):
        expires = time.monotonic() + 5
        while not predicate() and time.monotonic() < expires:
            self.studio._last_telemetry = time.monotonic()
            self.studio._pump()
            time.sleep(.005)
        self.assertTrue(predicate())

    def test_entry_upgrades_legacy_even_when_winner_is_not_in_loaded_page(self):
        legacy = self.store.save_result(runner.build_deep_session_result(self.winner, measurements(legacy=True)))
        session = self.studio.core = Session()
        with patch.object(runner, "measure_deep_session", return_value=measurements()) as measured:
            self.assertTrue(self.studio.checkDeepSession(self.winner["id"]))
            self.wait(lambda: self.studio.deepSession.get("status") == "completed")
            measured.assert_called_once()
            newer = self.store.save_result({**self.winner, "id": "new-reference"})
            self.assertTrue(self.studio.checkDeepSession(newer["id"]))
            self.wait(lambda: self.studio.deepSession.get("status") == "completed")
            measured.assert_called_once()
        self.assertTrue(self.studio.deepSession["reused"])
        self.assertEqual(self.studio.deepSession["winner_result_id"], newer["id"])
        self.assertEqual(self.studio.deepSession["source_winner_result_id"], self.winner["id"])
        history = self.store.result(self.studio.deepSession["result_id"])
        self.assertEqual(self.studio._result_view(history)["benchmark_label"], "Длинная сессия")
        self.assertEqual(self.studio.deepSession["fact_check"]["found"], 2)
        self.assertEqual(self.store.result(legacy["id"]), legacy)
        self.assertEqual(session.starts, [self.config])

    def test_rejecting_session_replacement_never_starts_the_probe(self):
        original = replace(self.config, context=32768)
        session = self.studio.core = Session(original)
        self.studio._values["session"] = session.snapshot
        with patch.object(runner, "measure_deep_session") as measured:
            self.assertTrue(self.studio.checkDeepSession(self.winner["id"]))
            self.wait(lambda: self.studio.deepSession.get("status") == "awaiting_confirmation")
            self.studio.confirmOperation(False)
            measured.assert_not_called()
        self.assertEqual(self.studio.deepSession["status"], "cancelled")
        self.assertEqual(session.starts, [])
