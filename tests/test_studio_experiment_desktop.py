"""Research draft isolation and asynchronous presentation contracts."""
from unittest.mock import patch

import unittest
import test_studio_desktop as support


@unittest.skipIf(support.QApplication is None, "PySide6 is not installed")
class ExperimentDesktopTests(unittest.TestCase):
    setUp = support.StudioDesktopTests.setUp
    _model = support.StudioDesktopTests._model

    @classmethod
    def setUpClass(cls):
        support.StudioDesktopTests.setUpClass()

    def test_research_has_own_draft_and_explicit_copy(self):
        self._model()
        self.studio._values["draft"]["context"] = 98304
        self.studio.ensureResearchDraft()
        self.assertEqual(self.studio.researchDraft["contexts"], [32768])
        self.studio.copyLaunchToResearch()
        self.assertEqual(self.studio.researchDraft["contexts"], [98304])
        self.studio.setDraft("context", 65536)
        self.assertEqual(self.studio.researchDraft["contexts"], [98304])
        self.studio.setResearchOption("contexts", [32768, 131072])
        self.assertEqual(self.studio.draft["context"], 65536)

    def test_qml_custom_axes_preserve_integer_types_without_rounding(self):
        from PySide6.QtQml import QJSEngine
        from model_studio.benchmarks.experiment import experiment_candidates
        self._model()
        self.studio.ensureResearchDraft()
        self.studio.setResearchOption("mode", "manual")
        engine = QJSEngine()
        engine.setObjectOwnership(self.studio, QJSEngine.ObjectOwnership.CppOwnership)
        engine.globalObject().setProperty("studio", engine.newQObject(self.studio))
        result = engine.evaluate('studio.setResearchOption("contexts", [Number("98304")]); '
                                 'studio.setResearchOption("mtp_variants", [Number("3")]);')
        self.assertFalse(result.isError(), result.toString())
        draft = self.studio.researchDraft
        self.assertIs(type(draft["contexts"][0]), int)
        self.assertIs(type(draft["mtp_variants"][0]), int)
        self.assertEqual((draft["contexts"], draft["mtp_variants"]), ([98304], [3]))
        engine.evaluate('studio.setResearchOption("contexts", [32768.5]);')
        self.assertEqual(self.studio.researchDraft["contexts"], [32768.5])
        config, plan = self.studio.experiments.plan()
        with self.assertRaisesRegex(ValueError, "контекст"):
            experiment_candidates(config, plan)

    def test_adaptive_plan_uses_goal_budget_and_model_limit(self):
        self._model()
        self.studio._values["models"][0]["context_limit"] = 65536
        self.studio.ensureResearchDraft()
        self.assertEqual(self.studio.experiments.plan()[1]["goal"], "opencode")
        self.studio.setResearchOption("goal", "documents")
        self.assertNotIn("budget_seconds", self.studio.experiments.plan()[1])
        self.studio.setResearchOption("budget_seconds", 600.0)
        self.studio.setResearchOption("max_context", 32768.0)
        config, plan = self.studio.experiments.plan()
        self.assertEqual(config.model_id, self.studio.selectedModel["id"])
        self.assertEqual(plan, {"mode": "adaptive", "goal": "documents", "budget_seconds": 600,
                                "model_context_limit": 65536, "max_context": 32768,
                                "runs": 1, "skip_existing": True, "acknowledged_external": True})
        self.studio.setResearchOption("skip_existing", False)
        self.assertFalse(self.studio.experiments.plan()[1]["skip_existing"])

    def test_late_preview_cannot_replace_newer_draft(self):
        self._model()
        self.studio.ensureResearchDraft()
        self.studio.setResearchOption("mode", "manual")
        self.studio.experiments.timer.stop()
        with patch("model_studio.benchmarks.experiment.preview_experiment", return_value={"total": 1, "signature": "old"}):
            self.studio.experiments.preview()
            old = next(k for k in self.workers.jobs if k.startswith("experiment_preview:"))
            self.studio.setResearchOption("contexts", [65536, 98304])
            self.studio.experiments.timer.stop()
            self.workers.complete(old)
            self.studio._pump()
        self.assertEqual(self.studio.researchPreview["status"], "pending")
        self.assertNotIn("signature", self.studio.researchPreview)

    def test_model_change_preserves_axes_for_visible_validation(self):
        first = self._model()
        self.studio.ensureResearchDraft()
        self.studio.setResearchOption("mtp_variants", [0, 2])
        second = {**first, "id": "second", "name": "Другая модель"}
        self.studio._values["models"].append(second)
        self.studio.selectResearchModel("second")
        self.assertEqual(self.studio.researchDraft["mtp_variants"], [0, 2])
        self.assertEqual(self.studio.selectedModel["id"], first["id"])

    def test_archived_model_history_preserves_draft_and_ignores_stale_load(self):
        active = self._model()
        self.studio.ensureResearchDraft()
        previous_load = next(k for k in self.workers.jobs if k.startswith("experiment_history:"))
        archive = self.store.upsert_model({"backend": "gguf", "path": str(self.root / "old.gguf"),
                                          "name": "Архивная модель", "available": False})
        self.studio._values["models"].append(archive)
        row = self.store.save_result({"model_id": archive["id"], "status": "completed",
                                      "config": {"context": 32768}, "summary": {"median_scenario_seconds": 42}})
        self.studio.selectHistoryModel(archive["id"])
        latest_load = next(k for k in self.workers.jobs if k.startswith("experiment_history:") and k != previous_load)
        for key in (latest_load, previous_load):
            self.workers.complete(key)
            self.studio._pump()
        self.assertEqual([r["id"] for r in self.studio.experimentResults], [row["id"]])
        self.assertIn(row["id"], self.studio.experiments.report("history"))
        self.assertEqual(self.studio.researchDraft["model_id"], active["id"])
        self.assertEqual(self.studio.selectedModel["id"], active["id"])

    def test_report_snapshot_does_not_follow_later_selection(self):
        model = self._model()
        self.studio.ensureResearchDraft()
        row = self.store.save_result({"model_id": model["id"], "status": "completed",
            "config": {"context": 32768}, "summary": {"median_scenario_seconds": 42}})
        snapshot = self.studio.experiments.report_snapshot()
        self.studio._values["historyModelId"] = "different"
        text = self.studio.experiments.report("history", snapshot)
        self.assertIn(row["id"], text)

    def test_start_passes_research_snapshot_and_signature(self):
        self._model()
        self.studio.ensureResearchDraft()
        self.studio.setResearchOption("mode", "manual")
        self.studio.experiments.timer.stop()
        self.studio.setDraft("context", 98304)
        self.studio._values["researchPreview"] = {"status": "ready", "signature": "reviewed", "checks_total": 1}
        with patch("model_studio.benchmarks.research.run_research", return_value={"id": "job", "status": "completed"}) as run:
            self.studio.startExperiment()
            self.workers.complete("research")
        args = run.call_args.args
        self.assertEqual(args[2].context, 32768)
        self.assertEqual(args[3]["preview_signature"], "reviewed")
        self.assertEqual(args[3]["contexts"], [32768])

    def test_editing_after_start_confirmation_does_not_launch_stale_plan(self):
        self._model()
        self.studio.ensureResearchDraft()
        self.studio.setResearchOption("mode", "manual")
        self.studio.experiments.timer.stop()
        self.studio._values["session"] = {"status": "ready"}
        self.studio._values["researchPreview"] = {"status": "ready", "signature": "reviewed", "checks_total": 1}
        self.studio.startExperiment()
        self.assertIsNotNone(self.studio._confirmed_operation)
        self.studio.setResearchOption("contexts", [65536])
        self.studio.confirmOperation(True)
        self.assertNotIn("research", self.workers.jobs)
        self.assertIn("Параметры изменились", self.studio.error)

    def test_apply_result_changes_launch_draft_without_starting(self):
        model = self._model()
        config = self.studio._config().to_dict()
        config["context"] = 65536
        self.studio._values["experimentResults"] = [{"id": "row", "model_id": model["id"],
            "status": "completed", "config": config}]
        self.studio.applyExperimentResult("row")
        self.assertEqual(self.studio.draft["context"], 65536)
        self.assertEqual(self.core.started, [])
        self.assertEqual(self.studio.page, 0)

    def _saved_gguf_result(self):
        from agent_fixtures import agent_measurement
        model = self.store.upsert_model({"backend": "gguf", "path": str(self.root / "model.gguf"),
            "name": "model", "available": True, "identity_verified": True, "digest": "digest"})
        exe = str(self.root / "server.exe")
        self.studio._values.update(models=[model], selectedModel=model,
            settings={"server_exe": exe, "runtime_profiles": {
                "saved": {"executable": exe, "extra_args": ["--flash-attn", "off"]}}})
        config = self.studio._config().to_dict()
        config.update(extra_args=["--flash-attn", "off"], context=65536,
                      host="http://127.0.0.1:8123")
        env = {"backend": "llama.cpp", "verified": True, "runtime_build": "v1",
               "hardware": "GPU-A", "driver": "D1"}
        result = self.store.save_result({**agent_measurement(), "model_id": model["id"],
            "config": config, "effective_config": config, "effective_config_verified": True,
            "comparison_eligible": True, "artifact": {"identity_verified": True, "digest": "digest"},
            "environment": env})
        self.studio._environment = env
        return model, result

    def test_launch_winner_starts_saved_runtime_and_opens_chat(self):
        model, result = self._saved_gguf_result()
        self.studio._values.update(page=3, experimentResults=[result])
        self.studio.launchResult(result["id"], "chat")
        self.assertEqual(self.core.started, [])
        self.workers.complete("apply_saved_result")
        self.studio._pump()
        self.workers.complete("start")
        self.studio._pump()
        self.assertEqual(self.studio.page, 1)
        used = self.core.started[0]
        self.assertEqual((used.context, list(used.extra_args)), (65536, ["--flash-attn", "off"]))
        self.assertEqual(self.store.settings()["applied_launch_profiles"][model["id"]]["context"], 65536)

    def test_moe_cache_winner_is_applied_and_scoped_to_its_saved_model_profile(self):
        from copy import deepcopy

        model, result = self._saved_gguf_result()
        other = self.store.upsert_model({"backend": "gguf", "path": str(self.root / "other.gguf"),
            "available": True, "identity_verified": True, "digest": "another"})
        profile_args = ["--flash-attn", "off", "--moe-cache-mib", "4096", "--jinja"]
        winner_args = ["--flash-attn", "off", "--moe-cache-mib", "5120", "--jinja"]
        settings = self.studio.settings
        settings["runtime_profiles"]["saved"]["extra_args"] = profile_args
        settings["model_profiles"] = {other["path"]: "saved"}
        row = {**result, "config": {**result["config"], "extra_args": winner_args}}
        self.studio._values.update(settings=settings, models=[model, other], page=3, experimentResults=[row])
        self.studio.launchResult(row["id"], "chat")
        self.workers.complete("apply_saved_result")
        self.studio._pump()
        self.workers.complete("start")
        self.studio._pump()
        self.assertEqual(self.studio.page, 1)
        self.assertEqual(list(self.core.started[0].extra_args), winner_args)

        saved = self.store.settings()
        self.assertEqual(saved["runtime_profiles"]["saved"]["extra_args"], profile_args)
        self.studio._values["settings"] = deepcopy(saved)
        self.studio._select(other)
        self.assertEqual(list(self.studio._config().extra_args), profile_args)
        self.studio._select(model)
        self.studio.startModel()
        self.workers.complete("start")
        self.studio._pump()
        self.assertEqual(list(self.core.started[1].extra_args), winner_args)

        edited_args = ["--flash-attn", "on", "--moe-cache-mib", "6144", "--jinja"]
        self.studio._values["settings"]["runtime_profiles"]["saved"]["extra_args"] = edited_args
        self.assertEqual(list(self.studio._config().extra_args), edited_args)

    def test_recommendation_loads_full_model_history_and_applies_saved_runtime(self):
        model, result = self._saved_gguf_result()
        for index in range(200):
            self.store.save_result({"id": f"unrelated-{index}", "status": "error",
                                    "created_at": "2099-01-01"})
        self.studio._values["results"] = self.store.results(limit=200)
        self.assertNotIn(result["id"], [r["id"] for r in self.studio.results])
        self.studio._load_recommendation_results()
        self.workers.complete("recommendation_history:" + str(self.studio._recommendation_revision))
        self.studio._pump()
        self.assertEqual(self.studio.recommendations[0]["result_id"], result["id"])
        self.assertEqual(len(self.studio.results), 200)
        self.studio.applyRecommendation("speed")
        self.workers.complete("apply_saved_result")
        self.studio._pump()
        applied = self.studio._config().to_dict()
        for key in ("executable", "extra_args", "context", "host", "mmproj", "reasoning_budget"):
            self.assertEqual(applied[key], result["config"][key])
        self.assertEqual(self.store.settings()["model_profiles"][model["path"]], "saved")
        self.assertEqual(self.core.started, [])

    def test_research_and_recommendation_share_runtime_application(self):
        model, result = self._saved_gguf_result()
        self.studio._values["experimentResults"] = [result]
        self.studio.applyExperimentResult(result["id"])
        self.workers.complete("apply_saved_result")
        self.studio._pump()
        self.assertEqual(list(self.studio._config().extra_args), result["config"]["extra_args"])
        self.assertEqual(self.core.started, [])

    def test_unavailable_recommendation_profile_leaves_draft_and_settings_intact(self):
        model, result = self._saved_gguf_result()
        self.studio._values["settings"]["runtime_profiles"] = {}
        self.studio._values.update(results=[result], recommendations=[
            {"key": "speed", "available": True, "result_id": result["id"]}])
        before = self.studio._config().to_dict()
        self.studio.applyRecommendation("speed")
        self.assertNotIn("apply_saved_result", self.workers.jobs)
        self.assertEqual(self.studio._config().to_dict(), before)
        self.assertIn("больше не настроена", self.studio.error)

    def test_old_model_history_callback_cannot_replace_newer_selection(self):
        first = self._model()
        second = self.store.upsert_model({**first, "id": "second", "tag": "second"})
        self.studio._values["models"].append(second)
        self.studio._load_recommendation_results()
        old_job = "recommendation_history:" + str(self.studio._recommendation_revision)
        self.studio._values["selectedModel"] = second
        self.studio._load_recommendation_results()
        new_job = "recommendation_history:" + str(self.studio._recommendation_revision)
        self.workers.complete(new_job)
        self.workers.complete(old_job)
        self.studio._pump()
        self.assertEqual(self.studio._recommendation_model_id, second["id"])

    def test_study_projection_joins_proofs_and_keeps_partial_saved_work(self):
        model = self._model()
        self.studio.ensureResearchDraft()
        self.studio.experiments.timer.stop()
        config = self.studio._config().to_dict()
        job = self.store.create_research({"scope": "experiment", "base_config": config})
        speed = self.store.save_result({"model_id": model["id"], "config": config,
            "created_at": "2026-09-20", "status": "completed", "summary": {"median_scenario_seconds": 42}})
        long = self.store.save_result({"model_id": model["id"], "research_id": job["id"], "config": config,
            "created_at": "2026-09-26", "status": "completed", "long_context": {"validated": True}})
        partial = self.store.save_result({"model_id": model["id"], "research_id": job["id"],
            "config": {**config, "context": 65536}, "status": "completed", "long_context": {"validated": True}})
        self.store.update_research(job["id"], {"completed_steps": [
            {"key": "one", "status": "error", "config": config},
            {"key": "one", "status": "completed", "speed_result_id": speed["id"],
             "long_result_id": long["id"], "speed_status": "history", "long_status": "measure", "config": config}]})
        self.studio.setExperimentScope(job["id"])
        name = "experiment_history:" + str(self.studio.experiments.history_revision)
        self.workers.complete(name)
        self.studio._pump()
        rows = self.studio.experimentResults
        self.assertEqual(len(rows), 2)
        combined = next(r for r in rows if r["id"] == speed["id"])
        self.assertEqual(combined["scenario_seconds"], 42)
        self.assertEqual(combined["speed_created_at"], "2026-09-20")
        self.assertEqual(combined["long_created_at"], "2026-09-26")
        self.assertIn(partial["id"], [r["id"] for r in rows])

    def test_interactive_result_projection_keeps_slot_history_and_timings_separate(self):
        model = self._model()
        self.studio.ensureResearchDraft()
        self.studio.experiments.timer.stop()
        config = self.studio._config().to_dict()
        plan = {"mode": "adaptive", "goal": "opencode", "base_config": config}
        old_job = self.store.create_research(plan)
        job = self.store.create_research(plan)
        winner = self.store.save_result({"model_id": model["id"], "research_id": job["id"],
            "config": config, "status": "completed", "summary": {"median_ttft_seconds": 0.4,
            "median_scenario_seconds": 9.0, "median_tokens_per_second": 64.0}})
        metadata = {"selection_policy": "opencode_interactive_v2", "winner_result_id": winner["id"],
                    "largest_observed_context": 65536, "winner_history_target_tokens": 8192,
                    "winner_long_context_accepted_tokens": 8100, "winner_first_tool_seconds": 13.0,
                    "winner_followup_seconds": 4.0, "winner_followup_cached_tokens": 0,
                    "winner_first_tool_completed_seconds": 14.5}
        self.store.update_research(job["id"], metadata)
        self.studio.setExperimentScope(job["id"])
        self.workers.complete("experiment_history:" + str(self.studio.experiments.history_revision))
        self.studio._pump()
        jobs = {row["id"]: row for row in self.studio.experimentJobs}
        self.assertEqual({key: jobs[job["id"]][key] for key in metadata}, metadata)
        self.assertNotIn("selection_policy", jobs[old_job["id"]])
        row = next(r for r in self.studio.experimentResults if r["id"] == winner["id"])
        self.assertEqual((row["cold_ttft"], row["scenario_seconds"], row["decode_tps"]), (0.4, 9.0, 64.0))

    def test_mtp_control_pair_requires_unchanged_window_projector_environment_and_workload(self):
        from model_studio.benchmarks.decision import decision_view

        def control_pair(job, rows):
            return decision_view({**job, "selection_policy": "opencode_interactive_v2"}, rows)["mtp_control_pair"]

        config = {"context": 32768, "managed": True, "mtp": False, "draft": 2, "mmproj": "projector.gguf"}
        winner = {"id": "off", "config": config, "effective_config": config, "status": "completed",
                  "effective_config_verified": True, "comparison_eligible": True, "adaptive_goal": "opencode",
                  "environment": {"verified": True, "hardware": "GPU", "runtime_build": "runtime"},
                  "artifact": {"identity_verified": True, "digest": "model", "projector": {"digest": "projector"}},
                  "workload": {"signature": "same-workload", "runs_requested": 2},
                  "summary": {"median_scenario_seconds": 10.1}, "goal_evidence": {"validated": True},
                  "scenario_seconds": 10.1, "decode_tps": 50.0, "runs": [{}, {}]}
        enabled = {**winner, "id": "on", "config": {**config, "mtp": True}, "effective_config": {**config, "mtp": True},
                   "summary": {"median_scenario_seconds": 11.5}, "scenario_seconds": 11.5, "decode_tps": 65.0}
        job = {"winner_result_id": "off", "completed_steps": [{"result_id": "off"}, {"result_id": "on"}]}
        self.assertEqual(control_pair(job, [winner, enabled]), [
            {"mtp": False, "draft": 2, "seconds": 10.1, "decode_tps": 50.0, "runs": 2},
            {"mtp": True, "draft": 2, "seconds": 11.5, "decode_tps": 65.0, "runs": 2}])
        repeat = {**winner, "id": "off-repeat"}
        job["completed_steps"].append({"result_id": repeat["id"], "stage": "confirmation"})
        compared = control_pair(job, [winner, enabled, repeat])
        self.assertEqual(compared[0]["confirmation"], {"seconds": 10.1, "decode_tps": 50.0, "runs": 2})
        self.assertNotIn("confirmation", compared[1])
        job["completed_steps"][-1]["reused"] = True
        self.assertNotIn("confirmation", control_pair(job, [winner, enabled, repeat])[0])
        for field, difference in (
            ("config", {"context": 65536}), ("effective_config", {"context": 65536}),
            ("artifact", {"projector": {"digest": "different"}}), ("environment", {"runtime_build": "different"}),
            ("workload", {"signature": "different"}),
        ):
            with self.subTest(field=field):
                self.assertEqual(control_pair(job, [winner, {**enabled, field: {**enabled[field], **difference}}]), [])

    def test_window_candidate_projection_preserves_saved_winner_and_keeps_launchable_row(self):
        model = self._model()
        self.studio.ensureResearchDraft()
        self.studio.experiments.timer.stop()
        config = self.studio._config().to_dict()
        job = self.store.create_research({"mode": "adaptive", "goal": "opencode", "base_config": config})
        rows = [self.store.save_result({"model_id": model["id"], "research_id": job["id"],
            "config": {**config, "context": context}, "effective_config": {**config, "context": context},
            "status": "completed", "summary": {"median_scenario_seconds": seconds}})
            for context, seconds in ((32768, 11.0), (131072, 11.1))]
        self.store.update_research(job["id"], {"selection_policy": "opencode_interactive_v2",
                                               "winner_result_id": rows[0]["id"], "partial": True})
        with patch("model_studio.benchmarks.recommendations.current_window_candidate",
                   side_effect=lambda job, candidates: next(row for row in candidates if row["id"] == rows[1]["id"])):
            self.studio.setExperimentScope(job["id"])
            self.workers.complete("experiment_history:" + str(self.studio.experiments.history_revision))
            self.studio._pump()
        projected = next(row for row in self.studio.experimentJobs if row["id"] == job["id"])
        self.assertEqual(projected["winner_result_id"], rows[0]["id"])
        self.assertEqual(projected["current_window_candidate"]["id"], rows[1]["id"])
        self.assertIn(rows[1]["id"], [row["id"] for row in self.studio.experimentResults])
        saved = next(row for row in self.store.research_jobs() if row["id"] == job["id"])
        self.assertEqual(saved["winner_result_id"], rows[0]["id"])
        self.assertNotIn("current_window_candidate", saved)

    def test_mtp_time_assessment_uses_practical_margin_and_requires_paired_confirmation(self):
        from model_studio.benchmarks.decision import _mtp_time_assessment

        for off, on in ((6.61, 6.78), (6.0, 8.0), (40.0, 43.0)):
            with self.subTest(off=off, on=on):
                self.assertEqual(_mtp_time_assessment([{"seconds": off}, {"seconds": on}]), "tied")
        self.assertEqual(_mtp_time_assessment([{"seconds": 6}, {"seconds": 9}]), "unconfirmed")
        self.assertEqual(_mtp_time_assessment([
            {"seconds": 6, "confirmation": {"seconds": 6.1}},
            {"seconds": 9, "confirmation": {"seconds": 9.0}},
        ]), "off_faster")
        self.assertEqual(_mtp_time_assessment([
            {"seconds": 6, "confirmation": {"seconds": 6.1}},
            {"seconds": 9, "confirmation": {"seconds": 8.0}},
        ]), "unconfirmed")
        self.assertEqual(_mtp_time_assessment([
            {"seconds": 6, "confirmation": {"seconds": 9}},
            {"seconds": 9, "confirmation": {"seconds": 6}},
        ]), "unconfirmed")

    def test_long_session_link_prefers_current_and_keeps_v1_in_scoped_history(self):
        from model_studio.benchmarks import deep_session_run
        from model_studio.benchmarks.adaptive_workload import OPENCODE_METHOD
        from model_studio.configuration import LaunchConfig
        from test_studio_deep_session_run import measurements

        model = self._model()
        self.studio.ensureResearchDraft()
        self.studio.experiments.timer.stop()
        config = LaunchConfig("model.gguf", executable="server", model_id=model["id"], context=131072).to_dict()
        environment = {"verified": True, "backend": "llama.cpp", "host": config["host"],
                       "runtime_build": "fixture", "hardware": "fixture", "driver": "fixture"}
        job = self.store.create_research({"mode": "adaptive", "goal": "opencode", "base_config": config})
        winner = self.store.save_result({
            "model_id": model["id"], "research_id": job["id"], "config": config, "effective_config": config,
            "effective_config_verified": True, "status": "completed", "summary": {"median_scenario_seconds": 9.0},
            "artifact": {"identity_verified": True, "digest": "fixture"}, "environment": environment,
            "comparison_eligible": True, "workload": {"method": OPENCODE_METHOD, "signature": "fixture"},
        })
        archived = self.store.save_result(deep_session_run.build_deep_session_result(winner, measurements(legacy=True)))
        current = self.store.save_result(deep_session_run.build_deep_session_result(winner, measurements(found=0)))
        self.store.update_research(job["id"], {"winner_result_id": winner["id"]})

        self.studio.setExperimentScope(job["id"])
        self.workers.complete("experiment_history:" + str(self.studio.experiments.history_revision))
        self.studio._pump()
        selected = next(row for row in self.studio.experimentJobs if row["id"] == job["id"])
        self.assertTrue(selected["deep_session_supported"])
        self.assertEqual(selected["deep_session"]["result_id"], current["id"])
        self.assertEqual(selected["deep_session"]["fact_check"]["found"], 0)
        by_id = {row["id"]: row["deep_session_view"] for row in self.studio.experimentResults if row.get("deep_session_view")}
        self.assertEqual(set(by_id), {archived["id"], current["id"]})
        self.assertTrue(by_id[archived["id"]]["needs_fact_check"])
        self.assertFalse(by_id[current["id"]]["needs_fact_check"])
