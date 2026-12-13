from contextlib import contextmanager
from agent_fixtures import agent_measurement
from model_studio.benchmarks.agent import METHOD, OUTPUT_TOKENS
from copy import deepcopy
from pathlib import Path
import json
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from model_studio.benchmarks import (plan_candidates, prepare_result, resume_research,
                                     run_research, recommendations,
                                     report_text, export_result)
from model_studio.configuration import LaunchConfig
from model_studio.storage import Store


class FakeClient:
    backend = "ollama"
    host = "http://127.0.0.1:11434"
    model_info = {"context_source": "fake resident"}

    def __init__(self):
        self.context = 0

    def resident(self, model):
        return {"context_length": self.context,
                "memory": {"vram_bytes": 1000, "ram_estimate_bytes": 0}}


class FakeSession:
    def __init__(self, initial=None):
        self.client = FakeClient()
        self.model_id = "runtime-name"
        self._stop = threading.Event()
        self.started = []
        self.unloads = 0
        self.after_benchmark = None
        self.snapshot = initial or {"status": "stopped", "config": None}

    @property
    def cancel_event(self):
        return self._stop

    @contextmanager
    def research_operation(self):
        yield self

    def start(self, config):
        if self._stop.is_set():
            return {"status": "stopped"}
        self.started.append(config)
        self.client.context = config.context
        self.snapshot = {"status": "ready", "config": config.to_dict()}
        return self.snapshot

    def benchmark(self, runs, tokens=OUTPUT_TOKENS):
        result = {"status": "completed", "session_id": "session", "runtime_model_id": self.model_id,
                  "runs": [{"index": i, "tokens": tokens, "generation_seconds": 20.48,
                             "tokens_per_second": 25.0}
                           for i in range(1, runs + 1)],
                  "summary": {"median_tokens_per_second": 25.0}, "warnings": []}
        result.update(agent_measurement(runs))
        if self.after_benchmark:
            self.after_benchmark()
        return result

    def cancel(self):
        self._stop.set()

    def begin_restoration(self):
        self._stop = threading.Event()
        return self._stop

    def unload(self):
        self.unloads += 1
        self.snapshot = {"status": "stopped", "config": None}
        return self.snapshot


class ResearchTests(unittest.TestCase):
    def _mtp_setup(self):
        model = self.store.upsert_model({"backend": "gguf", "locator": "mtp.gguf",
                                         "name": "mtp", "digest": "mtp-digest",
                                         "identity_verified": True})
        config = LaunchConfig(model="mtp.gguf", model_id=model["id"], backend="llama.cpp",
                              managed=True, executable="llama-server.exe",
                              capabilities=("mtp",), context=2048, kv_type="f16",
                              reasoning="auto")
        plan = {"scope": "mtp", "contexts": [2048], "target_context": 2048,
                "max_configs": 12, "runs": 2, "acknowledged_external": True}
        environment = {"backend": "llama.cpp", "runtime_build": "build-1",
                       "hardware": "GPU-A", "driver": "D1", "verified": True}
        class MtpSession(FakeSession):
            def __init__(self):
                super().__init__()
                self.client.backend = "llama.cpp"
            def benchmark(self, runs, tokens=OUTPUT_TOKENS):
                result = super().benchmark(runs, tokens)
                result.update(requested_runs=runs, requested_tokens_per_run=tokens)
                if self.snapshot["config"]["mtp"]:
                    for run in result["runs"]:
                        run["draft_n"] = self.snapshot["config"]["draft"]
                return result
        return config, plan, environment, MtpSession

    def test_mtp_scope_candidates_and_capability(self):
        config, plan, _, _ = self._mtp_setup()
        candidates = plan_candidates(config, {**plan, "contexts": [2048, 4096],
                                              "target_context": 4096})
        self.assertEqual(len(candidates), 8)
        self.assertEqual([(c["config"].context, c["config"].mtp,
                           c["config"].draft if c["config"].mtp else None) for c in candidates],
                         [(context, on, draft) for context in (2048, 4096)
                          for on, draft in ((False, None), (True, 1), (True, 2), (True, 4))])
        self.assertTrue(all(c["config"].kv_type == config.kv_type and
                            c["config"].reasoning == config.reasoning for c in candidates))
        with self.assertRaisesRegex(ValueError, "four configurations"):
            plan_candidates(config, {**plan, "max_configs": 3})
        with self.assertRaisesRegex(ValueError, "managed llama.cpp"):
            plan_candidates(self.config, plan)

    def test_mtp_reuses_only_matching_results_and_preserves_ownership(self):
        config, plan, environment, Session = self._mtp_setup()
        with patch("model_studio.benchmarks.research.environment_snapshot", return_value=environment), \
             patch("model_studio.benchmarks.research._long_context_probe") as probe:
            first_session = Session()
            first = run_research(first_session, self.store, config, plan)
            first_ids = [step["result_id"] for step in first["completed_steps"]]
            self.assertEqual(len(first_ids), 4)
            self.assertEqual(len(first_session.started), 4)
            self.assertFalse(probe.called)
            second_session = Session()
            second = run_research(second_session, self.store, config, plan)
            self.assertEqual(second_session.started, [])
            self.assertEqual([step["result_id"] for step in second["completed_steps"]], first_ids)
            self.assertTrue(all(step["reused"] for step in second["completed_steps"]))
            self.assertEqual(len(self.store.results(config.model_id)), 4)
            self.assertTrue(all(row["research_id"] == first["id"]
                                for row in self.store.results(config.model_id)))
            changed_env = {**environment, "driver": "D2"}
            with patch("model_studio.benchmarks.research.environment_snapshot", return_value=changed_env):
                third_session = Session()
                third = run_research(third_session, self.store, config, plan)
            self.assertEqual(len(third_session.started), 4)
            self.assertTrue(all(not step.get("reused") for step in third["completed_steps"]))

    def test_skip_existing_false_repeats_full_and_mtp(self):
        config, mtp_plan, environment, Session = self._mtp_setup()
        with patch("model_studio.benchmarks.research.environment_snapshot", return_value=environment):
            first = run_research(Session(), self.store, config, mtp_plan)
            repeated_session = Session()
            repeated = run_research(repeated_session, self.store, config,
                                    {**mtp_plan, "skip_existing": False})
        self.assertEqual(len(repeated_session.started), 4)
        self.assertTrue(set(s["result_id"] for s in first["completed_steps"]).isdisjoint(
                        s["result_id"] for s in repeated["completed_steps"]))
        with patch("model_studio.benchmarks.research.environment_snapshot", return_value={
                "backend": "ollama", "runtime_build": "v1", "hardware": "GPU-A",
                "driver": "D1", "verified": True}), \
             patch("model_studio.benchmarks.research._long_context_probe",
                   return_value={"validated": True, "accepted_tokens": 3900}):
            old = run_research(FakeSession(), self.store, self.config, self.plan)
            fresh_session = FakeSession()
            fresh = run_research(fresh_session, self.store, self.config,
                                 {**self.plan, "skip_existing": False})
        self.assertEqual(len(fresh_session.started), 2)
        self.assertTrue(set(s["result_id"] for s in old["completed_steps"]).isdisjoint(
                        s["result_id"] for s in fresh["completed_steps"]))

    def test_full_reuse_requires_prior_long_proof_when_stage_needs_it(self):
        environment = {"backend": "ollama", "runtime_build": "v1", "hardware": "GPU-A",
                       "driver": "D1", "verified": True}
        with patch("model_studio.benchmarks.research.environment_snapshot", return_value=environment), \
             patch("model_studio.benchmarks.research._long_context_probe",
                   return_value={"validated": False, "reason": "probe unavailable"}):
            old = run_research(FakeSession(), self.store, self.config, self.plan)
        with patch("model_studio.benchmarks.research.environment_snapshot", return_value=environment), \
             patch("model_studio.benchmarks.research._long_context_probe",
                   return_value={"validated": True, "accepted_tokens": 3900}) as probe:
            session = FakeSession()
            new = run_research(session, self.store, self.config, self.plan)
        self.assertEqual([c.context for c in session.started], [4096])
        self.assertEqual(probe.call_count, 1)
        self.assertEqual(old["completed_steps"][0]["result_id"], new["completed_steps"][0]["result_id"])
        self.assertNotEqual(old["completed_steps"][1]["result_id"], new["completed_steps"][1]["result_id"])

    def test_ollama_full_reuses_unavailable_long_proof_without_validating_it(self):
        environment = {"backend": "ollama", "runtime_build": "v1", "hardware": "GPU-A",
                       "driver": "D1", "verified": True}
        unavailable = {"validated": False, "reason": "Runtime tokenization proof unavailable"}
        with patch("model_studio.benchmarks.research.environment_snapshot", return_value=environment), \
             patch("model_studio.benchmarks.research._long_context_probe",
                   return_value=unavailable) as probe:
            old = run_research(FakeSession(), self.store, self.config, self.plan)
            session = FakeSession()
            new = run_research(session, self.store, self.config, self.plan)
        self.assertEqual(probe.call_count, 1)
        self.assertEqual(session.started, [])
        self.assertEqual([s["result_id"] for s in old["completed_steps"]],
                         [s["result_id"] for s in new["completed_steps"]])
        self.assertFalse(new["completed_steps"][1]["long_context"]["validated"])
        self.assertTrue(new["plan"]["skip_existing"])

    def test_full_reuse_resolves_context_after_winning_acceleration(self):
        config, _, environment, Session = self._mtp_setup()
        from dataclasses import replace
        config = replace(config, capabilities=("mtp", "kv-cache"))
        plan = {"contexts": [2048, 4096], "target_context": 4096,
                "max_configs": 12, "max_draft": 2, "runs": 2,
                "memory_economy": True, "acknowledged_external": True}
        class SpeedSession(Session):
            def benchmark(self, runs, tokens=OUTPUT_TOKENS):
                result = super().benchmark(runs, tokens)
                current = self.snapshot["config"]
                speed = 20 + (current["draft"] * 5 if current["mtp"] else 0)
                result["summary"]["median_scenario_seconds"] = 1000 / speed
                return result
        proof = {"validated": True, "accepted_tokens": 3900}
        with patch("model_studio.benchmarks.research.environment_snapshot", return_value=environment), \
             patch("model_studio.benchmarks.research._long_context_probe", return_value=proof) as probe:
            old = run_research(SpeedSession(), self.store, config, plan)
            session = SpeedSession()
            new = run_research(session, self.store, config, plan)
        self.assertEqual(old["completed_steps"][-1]["config"]["draft"], 2)
        self.assertTrue(all(step["config"]["draft"] == 2 for step in old["completed_steps"]
                            if step["stage"] in ("context", "kv")))
        self.assertEqual(session.started, [])
        self.assertGreater(probe.call_count, 0)
        self.assertTrue(all(s.get("reused") for s in new["completed_steps"]))
        self.assertTrue({s["result_id"] for s in new["completed_steps"]}.issubset(
                        s["result_id"] for s in old["completed_steps"]))

    def test_mtp_cancel_resume_skips_completed_and_reuses_remaining(self):
        config, plan, environment, Session = self._mtp_setup()
        session = Session()
        session.after_benchmark = session.cancel
        with patch("model_studio.benchmarks.research.environment_snapshot", return_value=environment):
            first = run_research(session, self.store, config, plan)
            self.assertEqual(first["status"], "cancelled")
            self.assertEqual(len(first["completed_steps"]), 1)
            first_id = first["completed_steps"][0]["result_id"]
            session.after_benchmark = None
            resumed = resume_research(session, self.store, first["id"])
        self.assertEqual(resumed["status"], "completed")
        self.assertEqual(len(resumed["completed_steps"]), 4)
        self.assertEqual(resumed["completed_steps"][0]["result_id"], first_id)
        self.assertEqual(len(self.store.results(config.model_id)), 4)

    def test_mtp_failed_draft_does_not_hide_other_variants(self):
        config, plan, environment, Session = self._mtp_setup()
        class FailedDraftSession(Session):
            def start(self, candidate):
                if candidate.mtp and candidate.draft == 1:
                    raise RuntimeError("Draft 1 unsupported")
                return super().start(candidate)
        with patch("model_studio.benchmarks.research.environment_snapshot", return_value=environment):
            job = run_research(FailedDraftSession(), self.store, config, plan)
        self.assertEqual(job["status"], "completed")
        self.assertEqual([step["status"] for step in job["completed_steps"]],
                         ["completed", "error", "completed", "completed"])
        failed = next(row for row in self.store.results(config.model_id)
                      if row["id"] == job["completed_steps"][1]["result_id"])
        self.assertEqual(failed["error"], "Draft 1 unsupported")
        self.assertFalse(failed["comparison_eligible"])

    def test_mtp_reuse_rejects_changed_settings_workload_and_actual_config(self):
        from model_studio.benchmarks.research import _reusable_results, _artifact
        config, plan, environment, Session = self._mtp_setup()
        with patch("model_studio.benchmarks.research.environment_snapshot", return_value=environment):
            first = run_research(Session(), self.store, config, plan)
        candidate = plan_candidates(config, plan)[0]
        source = next(row for row in self.store.results(config.model_id)
                      if row["id"] == first["completed_steps"][0]["result_id"])
        class OneResult:
            def __init__(self, row):
                self.row = row
            def results(self, model_id):
                return [self.row]
        artifact = _artifact(self.store, config)
        def reusable(row):
            return _reusable_results(OneResult(row), config, [candidate],
                                         artifact, environment, plan["runs"])
        self.assertEqual(list(reusable(source)), [candidate["key"]])
        legacy = deepcopy(source)
        for part in ("config", "effective_config"):
            legacy[part]["capabilities"] = ["reasoning", "reasoning-budget", "kv-cache"]
            legacy[part]["runtime_name"] = "old-runtime-name"
            legacy[part]["draft"] = 7  # Off does not apply the draft setting.
        self.assertEqual(list(reusable(legacy)), [candidate["key"]])
        for path, value in (("environment.driver", "D2"), ("config.kv_type", "q8_0"),
                            ("config.reasoning", "on"), ("workload.method", "other"),
                            ("workload.prompt_digest", "other"),
                            ("workload.runs_requested", 1),
                            ("workload.tokens_per_run", 256),
                            ("workload.options", {"temperature": 1}),
                            ("effective_config.kv_type", "q8_0"),
                            ("effective_config.context", 8192),
                            ("artifact.digest", "different")):
            with self.subTest(path=path):
                changed = deepcopy(source)
                section, field = path.split(".")
                changed[section][field] = value
                self.assertEqual(reusable(changed), {})
        for field, value in (("comparison_eligible", False),
                             ("effective_config_verified", False), ("status", "error")):
            with self.subTest(field=field):
                changed = deepcopy(source)
                changed[field] = value
                self.assertEqual(reusable(changed), {})
        on_candidate = plan_candidates(config, plan)[1]
        on_source = next(row for row in self.store.results(config.model_id)
                         if row["config"]["mtp"] and row["config"]["draft"] == 1)
        changed = deepcopy(on_source)
        changed["config"]["draft"] = 4
        self.assertEqual(_reusable_results(OneResult(changed), config, [on_candidate],
                                               artifact, environment, plan["runs"]), {})
        llama_unavailable = deepcopy(source)
        llama_unavailable["long_context"] = {"validated": False,
            "reason": "Runtime tokenization proof unavailable"}
        self.assertEqual(_reusable_results(OneResult(llama_unavailable), config, [candidate],
                                            artifact, environment, plan["runs"], needs_long=True), {})

    def test_unverified_file_is_hashed_before_research_and_old_reports_stay_unverified(self):
        from inventory import fingerprint
        from dataclasses import replace
        path = self.root / "model.gguf"
        path.write_bytes(b"test model content")
        row = self.store.upsert_model({"backend": "gguf", "locator": str(path), "path": str(path),
                                       "name": path.name, "fingerprint": list(fingerprint(path)),
                                       "identity_verified": False})
        config = replace(self.config, model=str(path), model_id=row["id"])
        old = self.store.save_result({"model_id": row["id"], "status": "completed",
                                      "artifact": {"identity_verified": False, "digest": None}})
        session = FakeSession()
        original = session.start
        def checked_start(candidate):
            stored = next(m for m in self.store.models() if m["id"] == candidate.model_id)
            self.assertTrue(stored["identity_verified"])
            self.assertTrue(stored["digest"])
            return original(candidate)
        session.start = checked_start
        job = run_research(session, self.store, config, self.plan)
        self.assertEqual(job["status"], "completed")
        self.assertTrue(job["plan"]["artifact_digest"])
        self.assertTrue(job["plan"]["identity_verified"])
        retained = next(r for r in self.store.results() if r["id"] == old["id"])
        self.assertFalse(retained["artifact"]["identity_verified"])
        self.assertIn("до проверки файла", recommendations([retained])[0]["reason"])

    def test_hash_cancellation_and_changed_file_do_not_start_research(self):
        from inventory import fingerprint
        from dataclasses import replace
        path = self.root / "model.gguf"
        path.write_bytes(b"content")
        row = self.store.upsert_model({"backend": "gguf", "locator": str(path), "path": str(path),
                                       "name": path.name, "fingerprint": list(fingerprint(path)),
                                       "identity_verified": False})
        config = replace(self.config, model=str(path), model_id=row["id"])
        session = FakeSession()
        cancel = threading.Event(); cancel.set()
        with self.assertRaises(InterruptedError):
            run_research(session, self.store, config, self.plan, cancel=cancel)
        path.write_bytes(b"different content")
        with self.assertRaisesRegex(ValueError, "Файл модели изменился"):
            run_research(session, self.store, config, self.plan)
        self.assertEqual(session.started, [])
        self.assertEqual(self.store.research_jobs(), [])

    def test_long_probe_has_no_deadline_and_restores_timeout_on_error(self):
        from model_studio.benchmarks.research import _long_context_probe
        from types import SimpleNamespace
        transport = SimpleNamespace(stream_timeout=300)
        class Probe:
            backend = "llama.cpp"
            client = transport
            def request(self, *args, **kwargs):
                return {"n_tokens": 60000}
            def generate(self, *args):
                self.observed_timeout = self.client.stream_timeout
                raise RuntimeError("probe failed")
        probe = Probe()
        with patch("model_studio.benchmarks.research._token_count", return_value=64000):
            result = _long_context_probe(probe, "model", 65536, threading.Event())
        self.assertFalse(result["validated"])
        self.assertIsNone(probe.observed_timeout)
        self.assertEqual(transport.stream_timeout, 300)

    def test_long_probe_accepts_managed_roundup_and_rejects_external_mismatch(self):
        from dataclasses import replace
        from model_studio.benchmarks.research import _long_context_probe
        class Probe:
            backend = "llama.cpp"
            stream_timeout = 300
            actual = 33024
            def request(self, *args, **kwargs):
                return {"n_tokens": 32500}
            def generate(self, *args):
                return {"prompt_tokens": 32500, "prompt_processed_tokens": 32500,
                        "prompt_cached_tokens": 0, "output_tokens": 16}
            def resident(self, *args):
                return {"context_length": self.actual}
        config = LaunchConfig(model="model.gguf", executable="server.exe", context=33000)
        probe = Probe()
        for managed, actual, expected in ((True, 33024, True), (True, 33255, True),
                                          (True, 33256, False), (True, 32999, False),
                                          (False, 33024, False), (False, 33000, True)):
            with self.subTest(managed=managed, actual=actual):
                candidate = replace(config, managed=managed, executable="server.exe" if managed else "")
                probe.actual = actual
                proof = _long_context_probe(probe, "runtime", candidate.context,
                                            threading.Event(), config=candidate)
                self.assertEqual(proof["validated"], expected)
                self.assertEqual(proof["observed_context"], actual)
                self.assertEqual(probe.stream_timeout, 300)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = Store(self.root / "studio.db")
        model = self.store.upsert_model({"backend": "ollama", "locator": "host/tag", "name": "tag",
                                         "digest": "sha256:abc", "identity_verified": True})
        self.config = LaunchConfig(model="tag", backend="ollama", managed=False,
                                   host="http://127.0.0.1:11434", model_id=model["id"])
        self.plan = {"contexts": [2048, 4096], "max_configs": 2,
                     "runs": 2, "target_context": 4096, "acknowledged_external": True,
                     "environment": {"verified": True, "runtime_build": "v1",
                                     "hardware": "GPU-A", "driver": "D1"}}

    def test_completed_research_persists_each_result_and_unloads(self):
        session = FakeSession()
        job = run_research(session, self.store, self.config, self.plan)
        self.assertEqual(job["status"], "completed")
        self.assertEqual(len(job["completed_steps"]), 2)
        self.assertEqual(session.unloads, 1)
        self.assertEqual(len(self.store.results(self.config.model_id)), 2)
        row = self.store.results()[0]
        self.assertTrue(row["artifact"]["identity_verified"])
        self.assertFalse(row["long_context"]["validated"])
        self.assertEqual(len(row["runs"]), 2)
        self.assertNotIn("prompt", row)

    def test_unselected_context_is_never_started_including_baseline_and_kv(self):
        from dataclasses import replace
        model = self.store.upsert_model({"backend": "gguf", "locator": "test.gguf", "name": "test",
                                         "digest": "abc", "identity_verified": True})
        config = LaunchConfig(model="test.gguf", model_id=model["id"], backend="llama.cpp", managed=True,
                              executable="server.exe", capabilities=("mtp", "kv-cache"), context=131072)
        plan = {**self.plan, "contexts": [32768, 65536], "target_context": 65536,
                "max_configs": 12, "memory_economy": True}
        session = FakeSession()
        with patch("model_studio.benchmarks.research._long_context_probe", return_value={"validated": False}):
            job = run_research(session, self.store, config, plan)
        self.assertEqual(job["status"], "completed")
        self.assertEqual({c.context for c in session.started}, {32768, 65536})
        self.assertEqual(job["plan"]["base_config"]["context"], 32768)
        only = plan_candidates(replace(config, context=32768), {**plan, "contexts": [65536]})
        self.assertEqual({c["config"].context for c in only}, {65536})
        with self.assertRaises(ValueError):
            plan_candidates(config, {**plan, "contexts": []})
        with self.assertRaises(ValueError):
            plan_candidates(config, {**plan, "target_context": 131072})

    def test_legacy_time_budget_does_not_stop_new_or_resumed_research(self):
        # Zero is deliberately already expired under the old contract.
        legacy_plan = {**self.plan, "budget_minutes": 0}
        session = FakeSession()
        session.after_benchmark = session.cancel
        env = {"backend": "ollama", **self.plan["environment"]}
        with patch("model_studio.benchmarks.research.environment_snapshot", return_value=env):
            job = run_research(session, self.store, self.config, legacy_plan)
            self.assertEqual(len(job["completed_steps"]), 1)
            self.assertNotIn("budget_minutes", job["plan"])
            self.store.update_research(job["id"], {"status": "stopped", "stop_reason": "budget_exhausted",
                                      "plan": {**job["plan"], "budget_minutes": 1}})
            session.after_benchmark = None
            resumed = resume_research(session, self.store, job["id"])
        self.assertEqual(resumed["status"], "completed")
        self.assertEqual(len(resumed["completed_steps"]), 2)
        self.assertNotIn("budget_minutes", resumed["plan"])

    def test_cancel_after_first_result_keeps_result_and_restores_initial(self):
        original = self.config.to_dict()
        initial = {"status": "ready", "config": original}
        session = FakeSession(initial)
        session.after_benchmark = session.cancel
        job = run_research(session, self.store, self.config, self.plan)
        self.assertEqual(job["status"], "cancelled")
        self.assertEqual(len(job["completed_steps"]), 1)
        self.assertEqual(len(self.store.results()), 1)
        self.assertEqual(session.started[-1].context, self.config.context)
        self.assertEqual(session.unloads, 0)

    def test_plan_limit_and_external_acknowledgment(self):
        with self.assertRaises(ValueError):
            run_research(FakeSession(), self.store, self.config,
                         {**self.plan, "max_configs": 13})
        with self.assertRaises(ValueError):
            run_research(FakeSession(), self.store, self.config,
                         {**self.plan, "acknowledged_external": False})
        self.assertEqual(self.store.research_jobs(), [])

    def test_pre_cancel_and_restoration_failure_are_recorded(self):
        cancelled = threading.Event(); cancelled.set()
        first = FakeSession()
        job = run_research(first, self.store, self.config, self.plan, cancel=cancelled)
        self.assertEqual(job["status"], "cancelled")
        self.assertEqual(job["completed_steps"], [])
        self.assertEqual(first.unloads, 1)

        class RestoreFailure(FakeSession):
            def start(self, config):
                if getattr(self, "restoring", False):
                    raise RuntimeError("restore failed")
                return super().start(config)

            def begin_restoration(self):
                self.restoring = True
                return super().begin_restoration()

        initial = {"status": "ready", "config": self.config.to_dict()}
        session = RestoreFailure(initial)
        job = run_research(session, self.store, self.config, self.plan)
        self.assertEqual(job["status"], "completed")
        self.assertEqual(job["restore_error"], "restore failed")
        self.assertEqual(len(job["completed_steps"]), 2)

    def test_planner_stages_are_bounded_by_capabilities_and_config_limit(self):
        config = LaunchConfig(model="test.gguf", backend="llama.cpp", managed=True,
                              executable="llama-server.exe", model_id="catalog-id",
                              capabilities=("mtp", "kv-cache"), context=32768)
        plan = {"contexts": [32768, 65536, 131072], "max_configs": 8,
                "budget_minutes": 1, "runs": 2, "target_context": 131072,
                "acknowledged_external": True, "max_draft": 4,
                "memory_economy": True}
        planned = plan_candidates(config, plan)
        self.assertEqual(planned[0]["stage"], "baseline")
        self.assertLessEqual(len(planned), 8)
        self.assertTrue(any(c["stage"] == "acceleration" and c["config"].mtp for c in planned))
        self.assertTrue(any(c["stage"] == "context" and c["config"].context == 131072 for c in planned))
        self.assertTrue(any(c["stage"] == "kv" for c in planned))
        self.assertFalse(any(c["stage"] == "kv" for c in plan_candidates(
            config, {**plan, "memory_economy": False})))
        unsupported = LaunchConfig(model="test.gguf", backend="llama.cpp", managed=True,
                                   executable="llama-server.exe", context=32768)
        self.assertFalse(any(c["stage"] in ("acceleration", "kv") for c in plan_candidates(unsupported, plan)))

    def test_explicit_resume_skips_complete_step_and_retries_remaining(self):
        verified_env = {"backend": "ollama", "runtime_build": "v1", "hardware": "GPU-A",
                        "driver": "D1", "verified": True}
        session = FakeSession()
        session.after_benchmark = session.cancel
        with patch("model_studio.benchmarks.research.environment_snapshot", return_value=verified_env):
            first = run_research(session, self.store, self.config, self.plan)
            self.assertEqual(first["status"], "cancelled")
            first_id = first["completed_steps"][0]["result_id"]
            session.after_benchmark = None
            resumed = resume_research(session, self.store, first["id"])
        self.assertEqual(resumed["status"], "completed")
        self.assertEqual(resumed["id"], first["id"])
        self.assertEqual(len(resumed["completed_steps"]), 2)
        self.assertEqual(resumed["completed_steps"][0]["result_id"], first_id)
        self.assertEqual(len(self.store.results(self.config.model_id)), 2)

    def test_memory_comparison_covers_baseline_and_target_including_f16(self):
        config = LaunchConfig(model="test.gguf", backend="llama.cpp", managed=True,
                              executable="llama-server.exe", capabilities=("mtp", "kv-cache"),
                              context=32768, kv_type="q8_0")
        plan = {**self.plan, "contexts": [32768, 65536, 98304, 131072],
                "target_context": 131072, "max_configs": 12, "memory_economy": True}
        planned = plan_candidates(config, plan)
        self.assertLessEqual(len(planned), 12)
        self.assertEqual(len({c["key"] for c in planned}), len(planned))
        for context in (32768, 131072):
            self.assertEqual({c["config"].kv_type for c in planned if c["config"].context == context},
                             {"f16", "q8_0", "q4_0"})
        first_context = next(i for i, c in enumerate(planned) if c["stage"] == "context")
        self.assertTrue(all(i < first_context for i, c in enumerate(planned)
                            if c["stage"] == "kv" and c["config"].context == 32768))
        no_memory = plan_candidates(config, {**plan, "memory_economy": False})
        self.assertFalse(any(c["stage"] == "kv" for c in no_memory))
        small = plan_candidates(config, {**plan, "max_configs": 2})
        self.assertEqual(len(small), 2)
        self.assertNotEqual(small[0]["config"], small[1]["config"])

    def test_memory_variants_share_acceleration_and_unsupported_one_is_saved(self):
        class MemorySession(FakeSession):
            def start(self, config):
                if config.kv_type == "q8_0":
                    raise RuntimeError("KV type unsupported by this runtime")
                return super().start(config)

            def benchmark(self, runs, tokens=OUTPUT_TOKENS):
                measured = super().benchmark(runs, tokens)
                on = self.snapshot["config"]["mtp"]
                measured["summary"]["median_scenario_seconds"] = 20 if on else 35
                for run in measured["runs"]:
                    run["draft_n"] = 10 if on else 0
                return measured
        model = self.store.upsert_model({"backend": "gguf", "locator": "test.gguf", "name": "test",
                                         "digest": "abc", "identity_verified": True})
        config = LaunchConfig(model="test.gguf", model_id=model["id"], backend="llama.cpp", managed=True,
                              executable="llama-server.exe", capabilities=("mtp", "kv-cache"), context=32768)
        plan = {**self.plan, "contexts": [32768, 65536], "target_context": 65536,
                "max_configs": 12, "memory_economy": True}
        session = MemorySession()
        session.client.backend = "llama.cpp"
        with patch("model_studio.benchmarks.research._long_context_probe",
                   return_value={"validated": True, "accepted_tokens": 32000}):
            job = run_research(session, self.store, config, plan)
        self.assertEqual(job["status"], "completed")
        variants = [s for s in job["completed_steps"] if s["stage"] == "kv"]
        self.assertTrue(all(s["config"]["mtp"] for s in variants))
        self.assertTrue(any(s["config"]["kv_type"] == "q4_0" and s["status"] == "completed" for s in variants))
        failed = [r for r in self.store.results() if r["config"]["kv_type"] == "q8_0"]
        self.assertEqual(len(failed), 2)
        self.assertTrue(all(r["status"] == "error" and not r["comparison_eligible"] for r in failed))
        self.assertEqual(session.unloads, 1)

    def test_research_uses_best_verified_acceleration_for_context(self):
        class SpeedSession(FakeSession):
            def benchmark(self, runs, tokens=OUTPUT_TOKENS):
                on = self.snapshot["config"]["mtp"]
                speed = 35.0 if on else 20.0
                return agent_measurement(runs, duration=1000/speed, speed=speed, draft=10 if on else None)

        model = self.store.upsert_model({"backend": "gguf", "locator": "test.gguf",
                                         "name": "test", "digest": "abc",
                                         "identity_verified": True})
        config = LaunchConfig(model="test.gguf", backend="llama.cpp", managed=True,
                              executable="llama-server.exe", model_id=model["id"],
                              capabilities=("mtp",), context=32768)
        plan = {"contexts": [32768, 65536], "max_configs": 4, "max_draft": 2,
                "budget_minutes": 1, "runs": 2, "target_context": 65536,
                "acknowledged_external": True,
                "environment": {"verified": True, "runtime_build": "v1",
                                "hardware": "GPU-A", "driver": "D1"}}
        session = SpeedSession()
        session.client.backend = "llama.cpp"
        with patch("model_studio.benchmarks.research._long_context_probe",
                   return_value={"validated": False, "reason": "unsupported"}) as probe:
            job = run_research(session, self.store, config, plan)
        self.assertEqual(job["status"], "completed")
        context_step = next(s for s in job["completed_steps"] if s["stage"] == "context")
        self.assertTrue(context_step["config"]["mtp"])
        self.assertEqual(context_step["config"]["context"], 65536)
        self.assertEqual(probe.call_count, 1)  # no huge prompt for each MTP toggle

    def test_mtp_hint_compares_drafts_against_their_own_control(self):
        from model_studio.benchmarks.recommendations import historical_mtp_draft
        cfg = {"context": 131072, "backend": "llama.cpp", "managed": True}
        def result(draft, speed, signature="agent"):
            applied = {**cfg, "mtp": bool(draft), "draft": draft or 2}
            return {"model_id": "m", "config": applied, "effective_config": applied,
                    "effective_config_verified": True, "comparison_eligible": True, "status": "completed",
                    "artifact": {"identity_verified": True, "digest": "abc"},
                    "environment": {"verified": True, "runtime_build": "llama", "hardware": "gpu", "driver": "d"},
                    "workload": {"method": METHOD, "signature": signature},
                    "summary": {"median_tokens_per_second": speed, "median_scenario_seconds": 50}}
        off = result(0, 59.2)
        history = [off, result(1, 70), result(2, 74.8), result(4, 59.9), result(4, 144, "unpaired")]
        self.assertEqual(historical_mtp_draft(off, history), 2)
        self.assertIsNone(historical_mtp_draft(off, history[1:]))
        changed = {**off, "config": {**off["config"], "mmproj": "projector.gguf"}}
        self.assertIsNone(historical_mtp_draft(changed, history))

    def test_previous_partial_job_offers_larger_measured_window_without_changing_saved_winner(self):
        from model_studio.benchmarks.adaptive_workload import OPENCODE_METHOD
        from model_studio.benchmarks.recommendations import current_window_candidate, saved_goal_profiles
        cfg = self.config.to_dict()
        env = {"verified": True, "runtime_build": "llama", "hardware": "gpu", "driver": "d"}
        def result(k, seconds):
            profile = {**cfg, "context": k * 1024}
            return {"id": str(k), "model_id": cfg["model_id"], "config": profile, "effective_config": profile,
                    "effective_config_verified": True, "comparison_eligible": True, "status": "completed",
                    "environment": env, "artifact": {"identity_verified": True, "digest": "abc"},
                    "summary": {"median_scenario_seconds": seconds}, "goal_evidence": {"validated": True},
                    "adaptive_goal": "opencode", "workload": {"method": OPENCODE_METHOD, "signature": "same"}}
        rows = [result(32, 6.61), result(96, 6.40), result(128, 6.52), result(256, 23.51), result(512, 6.50)]
        rows[-1]["workload"] = {**rows[-1]["workload"], "signature": "incomparable"}
        job = {"goal": "opencode", "selection_policy": "opencode_interactive_v2", "status": "completed",
               "partial": True, "winner_result_id": "32", "completed_steps": [{"result_id": r["id"]} for r in rows]}
        self.assertEqual(current_window_candidate(job, rows)["id"], "128")
        card, = saved_goal_profiles(rows, [job], cfg, env)
        self.assertEqual((card["result_id"], card["context"], card["partial"]), ("128", 131072, True))
        self.assertIsNone(card["tested_input"])
        self.assertEqual(job["winner_result_id"], "32")
        self.assertIsNone(current_window_candidate({**job, "winner_long_context_verified": True}, rows))

    def test_opencode_launch_profile_uses_the_method_of_its_saved_job(self):
        from model_studio.benchmarks.adaptive_workload import METHOD as legacy, OPENCODE_METHOD
        from model_studio.benchmarks.recommendations import saved_goal_profiles
        env = {"verified": True, "runtime_build": "llama", "hardware": "gpu", "driver": "d"}
        cfg = self.config.to_dict()
        row = {"id": "w", "model_id": cfg["model_id"], "config": cfg, "effective_config": cfg,
               "effective_config_verified": True, "comparison_eligible": True, "status": "completed",
               "environment": env, "artifact": {"identity_verified": True, "digest": "abc"},
               "summary": {"median_scenario_seconds": 9}, "goal_evidence": {"validated": True}}
        for policy, method in (("opencode_long_first_v1", f"{legacy}:opencode"),
                               ("opencode_interactive_v2", OPENCODE_METHOD)):
            job = {"id": "decision", "goal": "opencode", "selection_policy": policy, "winner_result_id": "w",
                   "plan": {"mode": "adaptive", "goal": "opencode"}}
            measured = {**row, "research_id": "original", "workload": {"method": method, "signature": "sig"}}
            cards = saved_goal_profiles([measured], [job], cfg, env)
            self.assertEqual([card["result_id"] for card in cards], ["w"])
            self.assertEqual(cards[0].get("decision_job_id"), "decision" if method == OPENCODE_METHOD else None)
            self.assertIsNone(cards[0]["tested_input"])

    def test_quick_result_evidence_can_yield_speed_recommendation(self):
        measured = {"status": "completed", "model_id": self.config.model_id,
                    "runtime_model_id": "tag", "server_version": "ollama-1",
                    "placement_after_warmup": {"context_length": 32768,
                                               "memory": {"vram_bytes": 1000}},
                    "gpu_summary": [{"name": "GPU-A"}],
                    "requested_runs": 3, "requested_tokens_per_run": 512,
                    "options": {"temperature": 0, "seed": 42},
                    "runs": [{"index": i, "tokens": 512, "generation_seconds": 20.48,
                              "tokens_per_second": 25.0}
                             for i in range(1, 4)],
                    "summary": {"median_tokens_per_second": 25.0}}
        measured.update(agent_measurement(3))
        with patch("model_studio.benchmarks.research._gpu_signature", return_value=("GPU-A:1000MiB", "D1")):
            snapshot = prepare_result(self.store, self.config, measured)
        self.assertTrue(snapshot["environment"]["verified"])
        self.assertTrue(snapshot["effective_config_verified"])
        self.assertTrue(snapshot["comparison_eligible"])
        cards = recommendations([snapshot], self.config.to_dict(),
                                current_environment=snapshot["environment"])
        self.assertTrue(cards[0]["available"])
        self.assertTrue(cards[0]["exact_current"])
        self.assertFalse(cards[1]["available"])
        self.assertFalse(recommendations([snapshot], self.config.to_dict())[0]["available"])
        stale = {**snapshot["environment"], "runtime_build": "new build"}
        self.assertFalse(recommendations([snapshot], self.config.to_dict(),
                                         current_environment=stale)[0]["available"])
        short = {**measured, "runs": [{"index": 1, "tokens": 30,
                                        "generation_seconds": 1.2,
                                        "tokens_per_second": 25.0}], "requested_runs": 1,
                 "warnings": ["short output"]}
        with patch("model_studio.benchmarks.research._gpu_signature", return_value=("GPU-A:1000MiB", "D1")):
            self.assertFalse(prepare_result(self.store, self.config, short)["comparison_eligible"])

    def test_mtp_verification_accepts_observed_turn_when_aggregate_is_missing(self):
        from dataclasses import replace

        config, _, environment, _ = self._mtp_setup()
        config = replace(config, mtp=True)
        measured = {"status": "completed", "requested_runs": 1, "requested_tokens_per_run": 1,
                    "placement_after_warmup": {"context_length": config.context}}
        values = {"tokens": 64, "generation_seconds": 2.0, "tokens_per_second": 32.0,
                  "draft_n": None}
        with patch("model_studio.benchmarks.research.environment_snapshot", return_value=environment):
            for count, verified in ((8, True), (0, False), (None, False)):
                with self.subTest(draft_n=count):
                    turns = [{"draft_n": count}, {}]
                    row = prepare_result(self.store, config, {**measured, "runs": [{**values, "turns": turns}]})
                    self.assertIs(row["effective_config_verified"], verified)
                    self.assertIs(row["comparison_eligible"], verified)
                    self.assertIsNone(row["runs"][0]["draft_n"])
                    self.assertEqual(row["runs"][0]["turns"], turns)

    def test_informational_memory_warning_keeps_comparability_and_gpu_sources(self):
        measured = {"status": "completed", "server_version": "llama-build-1",
                    "model": "tag", "models_before": [{"name": "tag"}],
                    "placement_after_warmup": {"context_length": 32768,
                                               "memory": {"vram_bytes": 1200}},
                    "model_info": {"offload": "100%", "memory_source": "startup log",
                                   "context_limit": 32768},
                    "gpu_summary": [{"name": "GPU-A", "peak_vram_bytes": 1700}],
                    "measured_gpu_summary": [{"name": "GPU-A", "peak_vram_bytes": 1600}],
                    "gpu_summary_scope": "warmup + measured requests",
                    "requested_runs": 1, "requested_tokens_per_run": 512,
                    "runs": [{"index": 1, "tokens": 512, "generation_seconds": 8,
                              "tokens_per_second": 64.0}],
                    "summary": {"median_tokens_per_second": 64.0},
                    "warnings": ["Память/offload из лога: проверьте, что он относится к текущему запуску сервера."]}
        with patch("model_studio.benchmarks.research.environment_snapshot", return_value={
                "backend": "ollama", "runtime_build": "build", "hardware": "GPU-A",
                "driver": "D1", "verified": True}):
            good = prepare_result(self.store, self.config, measured)
            contaminated = prepare_result(self.store, self.config, {
                **measured, "models_before": [{"name": "tag"}, {"name": "other"}]})
            short = prepare_result(self.store, self.config, {
                **measured, "runs": [{"index": 1, "tokens": 100,
                                      "generation_seconds": 8, "tokens_per_second": 12.5}]})
        self.assertTrue(good["comparison_eligible"])
        self.assertEqual(good["warnings"], measured["warnings"])
        self.assertEqual(good["gpu_peak_bytes"], 1600)
        self.assertEqual(good["memory"]["vram_bytes"], 1200)
        self.assertEqual(good["model_info"]["offload"], "100%")
        self.assertEqual(good["model_info"]["memory_source"], "startup log")
        self.assertFalse(contaminated["comparison_eligible"])
        self.assertIn("Перед замером в памяти были другие модели", contaminated["blocking_reasons"])
        self.assertFalse(short["comparison_eligible"])
        self.assertIn("Один из прогонов завершился до запрошенной длины ответа", short["blocking_reasons"])

    def test_managed_rounded_context_preserves_measured_evidence(self):
        model = self.store.upsert_model({"backend": "gguf", "locator": "selected.gguf",
                                         "digest": "verified-model", "identity_verified": True})
        config = LaunchConfig(model="selected.gguf", executable="llama-server.exe",
                              context=100000, model_id=model["id"])
        measured = {"status": "completed", "requested_runs": 1,
                    "requested_tokens_per_run": 512,
                    "placement_after_warmup": {"context_length": 100096},
                    "model_info": {"context_limit": 100096,
                                   "context_source": "/props.default_generation_settings.n_ctx"},
                    "runs": [{"index": 1, "tokens": 512, "generation_seconds": 10,
                              "tokens_per_second": 51.2}],
                    "summary": {"median_tokens_per_second": 51.2}}
        environment = {"backend": "llama.cpp", "runtime_build": "v1", "hardware": "GPU-A",
                       "driver": "D1", "verified": True}
        measured.update(agent_measurement())
        with patch("model_studio.benchmarks.research.environment_snapshot", return_value=environment):
            result = prepare_result(self.store, config, measured)
        self.assertTrue(result["comparison_eligible"])
        self.assertTrue(result["effective_config_verified"])
        self.assertEqual(result["effective_config"]["context"], 100096)
        self.assertEqual(result["context_evidence"]["requested"], 100000)
        cards = recommendations([result], config.to_dict(), current_environment=environment)
        self.assertTrue(cards[0]["available"])
        self.assertTrue(cards[0]["exact_current"])
        self.assertEqual(cards[0]["context"], 100096)

    def test_recommendations_require_comparable_proof_and_long_input(self):
        base = {"id": "one", "status": "completed", "model_id": self.config.model_id,
                "artifact": {"identity_verified": True, "digest": "abc"},
                "environment": {"verified": True, "runtime_build": "v1",
                                "hardware": "GPU-A", "driver": "D1"},
                "effective_config_verified": True,
                "comparison_eligible": True,
                "effective_config": {**self.config.to_dict(), "context": 4096},
                "workload": {"method": METHOD, "signature": "same"},
                "summary": {"median_tokens_per_second": 25.0, "median_scenario_seconds": 30},
                "memory": {"vram_bytes": 1000},
                "long_context": {"validated": True, "accepted_tokens": 3900}}
        incomparable = {**base, "id": "other", "summary": {"median_tokens_per_second": 999},
                        "workload": {"method": "other", "signature": "other"}}
        cards = recommendations([base, incomparable], self.config.to_dict(), target_context=4096,
                                current_environment=base["environment"])
        self.assertEqual(cards[0]["result_id"], "one")
        self.assertTrue(cards[1]["available"])
        self.assertTrue(cards[2]["available"])
        self.assertFalse(cards[0]["exact_current"])
        self.assertIsNone(cards[0]["kv_type"])  # Ollama's placeholder is not an observed KV type.
        configured = {**base, "effective_config": {**base["effective_config"], "backend": "llama.cpp", "managed": True,
                                                   "mtp": True, "draft": 4, "kv_type": "q8_0"}}
        card = recommendations([configured])[0]
        self.assertEqual((card["mtp"], card["draft"], card["kv_type"]), (True, 4, "q8_0"))
        self.assertIsNone(recommendations([])[0]["mtp"])
        self.assertIsNone(recommendations([])[0]["kv_type"])
        unproved = {**base, "artifact": {"identity_verified": False, "digest": None}}
        self.assertFalse(recommendations([unproved])[0]["available"])
        no_long = {**base, "long_context": {"validated": False}}
        self.assertFalse(recommendations([no_long])[1]["available"])
        ollama = {**no_long, "environment": {**base["environment"], "backend": "ollama"},
                  "long_context": {"validated": False, "reason": "Runtime tokenization proof unavailable"}}
        cards = recommendations([ollama])
        self.assertTrue(cards[0]["available"])
        for card in cards[1:]:
            self.assertFalse(card["available"])
            self.assertIn("Ollama", card["reason"])
            self.assertIn("пока не реализована", card["reason"])

    def test_report_and_exports_omit_full_paths(self):
        result = {"id": "r1", "status": "completed",
                  "config": {"model": r"C:\private\weights\model.gguf",
                             "executable": r"C:\tools\llama-server.exe"},
                  "workload": {"method": "test"}, "runs": [{"tokens_per_second": 10}],
                  "summary": {"median_tokens_per_second": 10},
                  "warnings": [r"File C:\private\weights\model.gguf changed"]}
        text = report_text(result)
        self.assertIn("Конфигурация", text)
        self.assertNotIn("C:\\private", text)
        output = export_result(result, self.root / "reports", "json")
        self.assertEqual(json.loads(output.read_text(encoding="utf-8"))["schema_version"], 1)
        self.assertNotIn("C:\\private", output.read_text(encoding="utf-8"))
