from contextlib import contextmanager
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from model_studio.backends.llama_cpp import LlamaCppBackend
from model_studio.backends.ollama import OllamaBackend
from model_studio.benchmarks import adaptive
from model_studio.benchmarks.adaptive_workload import (
    CHAT_FACTS, DOCUMENT_METHOD, LEGACY_LONG_TOOL_METHOD, LONG_TOOL_METHOD, OPENCODE_METHOD,
    InteractiveTimeout, measure, measure_tool_context,
)
from model_studio.benchmarks.research import resume_research, run_research
from model_studio.configuration import LaunchConfig
from model_studio.storage.store import Store


class FixtureRuntime:
    backend = "llama.cpp"
    model_info = {}
    stream_timeout = 60

    def __init__(self):
        self.context = 16384
        self.requests = []
        self.correct = True
        self.short_input = False
        self.open_thinking = False
        self.emit_thinking_close = True

    def request(self, path, payload, timeout):
        if path == "/apply-template":
            messages = payload["messages"]
            assert messages[0]["role"] == "user"
            if payload.get("tools"):
                assert messages[-2]["role"] == "tool"
                assert messages[-2]["tool_call_id"] == messages[-3]["tool_calls"][0]["id"]
            return {"prompt": "<|user|>\n" + "\n".join(row["content"] for row in messages)
                    + "\n<|assistant|>\n" + ("<think>\n" if self.open_thinking else "")}
        assert path == "/tokenize"
        return {"tokens": list(payload["content"].encode())}

    def resident(self, model):
        return {"context_length": self.context}

    def loaded_models(self):
        return [{"name": "fixture"}]

    def stream(self, path, payload, stop, **kwargs):
        self.requests.append((path, payload))
        if path == "/completion":
            text = bytes(payload["prompt"]).decode()
            assert text.endswith("<|assistant|>\n" + ("<think>\n" if self.open_thinking else ""))
            codes = re.findall(r"Official audit record. \w+ code: (\w+)", text)
            assert len(codes) == 3
            answer = " ".join(codes if self.correct else codes[:2])
            for code, fraction in zip(codes, (0, .5, 1)):
                assert abs(text.index(code) / len(text) - fraction) < .06
            length = len(payload["prompt"]) - self.short_input
            if self.open_thinking:
                yield {"content": "Reasoning mentions " + " ".join(codes) + " and 1111111111."}, .02
                if self.emit_thinking_close:
                    yield {"content": "</thi"}, .03
                    yield {"content": "nk>" + answer}, .04
            else:
                yield {"content": answer}, .02
            yield {"stop": True, "truncated": False, "tokens_evaluated": length,
                   "timings": {"prompt_n": length, "predicted_n": 12,
                               "predicted_ms": 180, "prompt_ms": 25,
                               "draft_n": 6 if getattr(self, "active", None) and self.active.mtp else None}}, .20
            return
        assert path == "/v1/chat/completions"
        time.sleep(.005)
        messages = payload["messages"]
        if payload.get("tools") and len(messages) == 1:
            yield {"choices": [{"delta": {"reasoning_content": "Check the file.", "tool_calls": [{"index": 0, "id": "call_1", "function":
                          {"name": "read_", "arguments": '{"path":"src/'}}]}}]}, .02
            filename = 'settings.py"}' if self.correct else 'other.py"}'
            yield {"choices": [{"delta": {"tool_calls": [{"index": 0, "function":
                          {"name": "file", "arguments": filename}}]}, "finish_reason": "tool_calls"}]}, .03
        else:
            if payload.get("tools"):
                assert messages[-1]["tool_call_id"] == "call_1"
                assert messages[-2]["tool_calls"][0]["function"]["name"] == "read_file"
                assert messages[-2]["reasoning_content"] == "Check the file."
                answer = messages[-1]["content"].split('"')[1]
            else:
                answer = "\n".join(f"{key}: {value}" for key, value in CHAT_FACTS.items())
            yield {"choices": [{"delta": {"content": answer}, "finish_reason": "stop"}]}, .03
        yield {"usage": {"prompt_tokens": 72, "completion_tokens": 12},
               "timings": {"predicted_ms": 100, "prompt_ms": 10}}, .10
        yield {"_stream_done": True}, .10


class FakeSession:
    model_id = "fixture"
    snapshot = {"status": "stopped"}

    def __init__(self):
        self.client = FixtureRuntime()
        self.cancel_event = threading.Event()
        self.starts = []
        self.unloads = 0

    @contextmanager
    def research_operation(self):
        yield self

    def start(self, config, **kwargs):
        self.starts.append(config.context)
        self.client.context = config.context
        return {"status": "ready"}

    def cancel(self):
        self.cancel_event.set()

    def begin_restoration(self):
        self.cancel_event = threading.Event()

    def unload(self):
        self.unloads += 1


class AdaptiveTests(unittest.TestCase):
    def _archived_window(self, config, duration, *, run_id="window-fixture", elapsed=None):
        runtime = FixtureRuntime()
        runtime.context = config.context
        result = measure(runtime, "fixture", "opencode", config.context, 1, threading.Event())
        result["summary"]["median_scenario_seconds"] = duration
        if config.mtp:
            for run in result["runs"]:
                run["draft_n"] = 6
        cache = adaptive.expert_cache_mib(config.extra_args)
        if cache is not None:
            result["model_info"] = {"moe_cache": [{"device": "CUDA0", "capacity_mib": cache,
                                                   "host_experts_mib": 16384}]}
        result["placement_after_warmup"] = {"context_length": config.context}
        saved = adaptive.prepare_result(self.store, config, result, client=runtime)
        if cache is not None:
            saved["model_info"]["moe_cache"] = result["model_info"]["moe_cache"]
        saved.update(adaptive_goal="opencode", research_id=run_id, goal_evidence=result["goal_evidence"])
        if elapsed is not None:
            saved["adaptive_elapsed_seconds"] = elapsed
        return self.store.save_result(saved)

    def test_device_memory_is_sampled_separately_from_model_buffers(self):
        runtime = FixtureRuntime()
        runtime.local = True
        captured = threading.Event()
        def gpu_sample(sample):
            sample["gpus"].append({"index": "0", "name": "Fixture GPU", "used_bytes": 12500,
                                   "total_bytes": 16000, "utilization_percent": 50})
            captured.set()
        with patch("model_studio.benchmarks.adaptive_workload.Telemetry") as sampler:
            sampler.return_value.sample_devices.side_effect = gpu_sample
            result = measure(runtime, "fixture", "opencode", 32768, 1, threading.Event())
        self.assertTrue(captured.is_set())
        self.assertEqual(result["measured_gpu_summary"][0]["peak_vram_bytes"], 12500)
        self.assertNotIn("vram_bytes", result)

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = Store(Path(self.directory.name) / "store.db")
        row = self.store.upsert_model({"backend": "gguf", "locator": "fixture",
                                       "identity_verified": True, "digest": "fixture-sha",
                                       "context_limit": 262144})
        self.config = LaunchConfig("fixture", executable="fake-server", model_id=row["id"])
        self.env = {"backend": "llama.cpp", "verified": True, "runtime_build": "fixture",
                    "hardware": "fixture", "driver": "fixture"}
        for module in (adaptive, "model_studio.benchmarks.research"):
            mocked = patch(f"{module}.environment_snapshot" if isinstance(module, str)
                           else f"{module.__name__}.environment_snapshot", return_value=self.env)
            mocked.start()
            self.addCleanup(mocked.stop)
        mocked = patch.object(adaptive, "verify_benchmark_model", return_value=self.config)
        mocked.start()
        self.addCleanup(mocked.stop)
        self.plan = {"mode": "adaptive", "goal": "documents", "acknowledged_external": True}

    def test_expands_to_256k_and_reuses_evidence_without_restarting(self):
        runtime = FakeSession()
        result = run_research(runtime, self.store, self.config, self.plan)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(runtime.starts, [16384, 32768, 65536, 131072, 262144])
        self.assertEqual(runtime.unloads, 1)
        winner = next(row for row in self.store.results() if row["id"] == result["winner_result_id"])
        self.assertTrue(winner["long_context"]["usefulness_verified"])
        self.assertEqual(winner["long_context"]["accepted_tokens"], 262144 - 512 - 32)
        self.assertEqual(winner["workload"]["method"], DOCUMENT_METHOD)
        runtime = FakeSession()
        result = run_research(runtime, self.store, self.config, self.plan)
        self.assertEqual(result["winner_result_id"], winner["id"])
        self.assertFalse(runtime.starts)
        self.assertEqual(runtime.unloads, 0)
        self.assertTrue(all(step["reused"] for step in result["completed_steps"]))

    def test_cancel_keeps_first_saved_winner_and_releases_runtime(self):
        runtime, cancel = FakeSession(), threading.Event()

        def event(name, payload):
            if name == "research_result":
                cancel.set()

        result = run_research(runtime, self.store, self.config, self.plan, event, cancel)
        self.assertEqual(result["stop_reason"], "cancelled")
        self.assertTrue(result["partial"])
        self.assertEqual(runtime.starts, [16384])
        self.assertEqual(runtime.unloads, 1)
        self.assertEqual(result["winner_result_id"], self.store.results()[0]["id"])

    def test_budget_interrupts_a_running_step(self):
        runtime = FakeSession()

        def stall(client, model, goal, context, runs, stop):
            if context > 16384:
                self.assertTrue(stop.wait(2))
                raise InterruptedError()
            return measure(client, model, goal, context, runs, stop)

        with patch.object(adaptive, "measure", side_effect=stall):
            result = run_research(runtime, self.store, self.config, {**self.plan, "budget_seconds": 1})
        self.assertEqual(result["stop_reason"], "budget")
        self.assertTrue(result["partial"])
        self.assertIsNotNone(result["winner_result_id"])
        self.assertEqual(runtime.unloads, 1)

    def test_opencode_uses_and_reuses_one_independent_long_result(self):
        plan = {**self.plan, "goal": "opencode", "max_context": 65536}
        runtime = FakeSession()
        result = run_research(runtime, self.store, self.config, plan)
        self.assertTrue(result["winner_long_context_verified"], result)
        self.assertEqual(result["winner_tested_input_tokens"], 72)
        self.assertEqual(result["winner_long_context_accepted_tokens"], 16384)
        evidence = next(row for row in self.store.results() if row["id"] == result["winner_long_context_result_id"])
        self.assertEqual(evidence["workload"]["method"], LONG_TOOL_METHOD)
        self.assertEqual(evidence["adaptive_evidence_for"], result["winner_result_id"])
        view = adaptive.describe_adaptive_result(result, self.store.results())
        self.assertEqual([r["context"] for r in view["context_comparison"]], [32768, 65536])
        self.assertEqual(view["long_input_attempt"]["accepted_tokens"], result["winner_long_context_accepted_tokens"])
        self.assertEqual(sum(path == "/completion" for path, _ in runtime.client.requests), 3)
        second_runtime = FakeSession()
        second = run_research(second_runtime, self.store, self.config, plan)
        self.assertEqual(second["winner_long_context_result_id"], evidence["id"])
        self.assertFalse(second_runtime.starts)

    def test_resume_after_first_history_probe_measures_only_missing_sizes(self):
        plan = {**self.plan, "goal": "opencode", "max_context": 32768, "skip_existing": False}
        cancel = threading.Event()

        def stop_after_probe(event, payload):
            if event == "research_result" and payload["result"].get("adaptive_stage") == "long_input":
                cancel.set()

        first = run_research(FakeSession(), self.store, self.config, plan, stop_after_probe, cancel)
        self.assertEqual(first["status"], "cancelled")
        runtime = FakeSession()
        with patch.object(adaptive, "measure_tool_context", wraps=measure_tool_context) as probe:
            resumed = resume_research(runtime, self.store, first["id"])
        self.assertEqual([call.kwargs["input_tokens"] for call in probe.call_args_list], [8192, 16384])
        self.assertTrue(resumed["completed_steps"][-1]["reused"])
        self.assertFalse(any(path == "/v1/chat/completions" for path, _ in runtime.client.requests))
        self.assertEqual(resumed["winner_long_context_accepted_tokens"], 16384)

    def test_resume_with_reuse_observes_latency_of_saved_probe(self):
        plan = {**self.plan, "goal": "opencode", "max_context": 32768}
        cancel = threading.Event()

        def slow_probe(*args, **kwargs):
            result = measure_tool_context(*args, **kwargs)
            result["long_context"]["first_useful_seconds"] = 20
            cancel.set()
            return result

        with patch.object(adaptive, "measure_tool_context", side_effect=slow_probe):
            first = run_research(FakeSession(), self.store, self.config, plan, cancel=cancel)
        self.assertEqual(first["status"], "cancelled")
        runtime = FakeSession()
        resumed = resume_research(runtime, self.store, first["id"])
        self.assertEqual(runtime.starts, [])
        self.assertEqual(resumed["winner_long_context_accepted_tokens"], 4096)

    def test_preview_reads_history_once_and_excludes_reusable_document_windows(self):
        run_research(FakeSession(), self.store, self.config, self.plan)
        with patch.object(self.store, "results", wraps=self.store.results) as read:
            preview = adaptive.preview_adaptive(self.store, self.config, self.plan)
        self.assertEqual(read.call_count, 1)
        self.assertEqual(preview["reusable_contexts"], [16384, 32768, 65536, 131072, 262144])
        self.assertEqual(preview["estimate_max_seconds"], 0)
        fresh = adaptive.preview_adaptive(self.store, self.config, {**self.plan, "skip_existing": False})
        self.assertEqual(fresh["reusable_contexts"], [])

    def test_fresh_opencode_search_starts_from_baseline_and_reads_history_once(self):
        self._archived_window(replace(self.config, context=131072), 10)
        plan = {**self.plan, "goal": "opencode", "skip_existing": False, "max_configs": 1}
        with patch.object(self.store, "results", wraps=self.store.results) as read:
            preview = adaptive.preview_adaptive(self.store, self.config, plan)
        self.assertEqual(read.call_count, 1)
        self.assertEqual(preview["window_source"], "default")
        runtime = FakeSession()
        result = run_research(runtime, self.store, self.config, plan)
        self.assertEqual(result["completed_steps"][0]["context"], 32768)
        self.assertFalse(any(step["reused"] for step in result["completed_steps"]))

    def test_larger_unverified_opencode_window_does_not_replace_verified_window(self):
        plan = {**self.plan, "goal": "opencode", "max_context": 32768}
        first = run_research(FakeSession(), self.store, self.config, plan)
        self.assertTrue(first["winner_long_context_verified"], first)
        runtime = FakeSession()
        runtime.client.short_input = True
        with patch.object(adaptive, "scenario_seconds", return_value=.1):
            second = run_research(runtime, self.store, self.config, {**plan, "max_context": 65536})
        self.assertIsNotNone(second["capacity_long_context_attempt_id"])
        self.assertEqual(second["largest_observed_context"], 65536)
        self.assertEqual(second["capacity_context"], 32768)
        self.assertEqual(second["winner_long_context_result_id"], first["winner_long_context_result_id"])

    def test_opencode_budget_forecast_explicitly_leaves_long_input_unverified(self):
        plan = {**self.plan, "goal": "opencode", "max_context": 65536, "budget_seconds": 1}
        runtime = FakeSession()
        result = run_research(runtime, self.store, self.config, plan)
        self.assertIsNotNone(result["winner_result_id"])
        self.assertFalse(result["winner_long_context_verified"])
        self.assertIsNone(result["winner_long_context_attempt_id"])
        self.assertIn("бюджет", result["winner_long_context_reason"])
        self.assertNotEqual(result["winner_reason"], result["reason"])
        self.assertEqual(runtime.starts[:2], [32768, 65536])
        self.assertEqual(result["largest_observed_context"], 65536)

    def test_no_explicit_limit_uses_native_context_from_catalog(self):
        row = dict(self.store.models()[0], context_limit=1048576)
        self.store.upsert_model(row)
        preview = adaptive.preview_adaptive(self.store, self.config, self.plan)
        self.assertEqual(preview["max_context"], 1048576)

    def test_default_estimates_plan_then_current_runs_and_reused_steps(self):
        plan = {**self.plan, "max_context": 32768}
        initial = adaptive.preview_adaptive(self.store, self.config, plan)
        self.assertIsNone(initial["budget_seconds"])
        self.assertIsNone(initial["max_configs"])
        self.assertGreater(initial["estimate_max_seconds"], initial["estimate_min_seconds"])
        events = []
        result = run_research(FakeSession(), self.store, self.config, plan,
                              lambda name, event: events.append(event) if name == "research_progress" else None)
        self.assertEqual(result["status"], "completed")
        self.assertIsNone(result["plan"]["budget_seconds"])
        self.assertEqual(len(events), 2)
        self.assertIn("текущего", events[-1]["estimate_source"])
        self.assertLess(events[-1]["estimate_max_seconds"], initial["estimate_max_seconds"])
        next_preview = adaptive.preview_adaptive(self.store, self.config, plan)
        self.assertIn("сохранённым", next_preview["estimate_source"])
        events.clear()
        run_research(FakeSession(), self.store, self.config, plan,
                     lambda name, event: events.append(event) if name == "research_progress" else None)
        self.assertTrue(all(event["reused"] for event in events))
        self.assertEqual(events[0]["estimate_max_seconds"], 0)

    def test_documents_stop_expanding_after_measured_latency_increases_fourfold(self):
        runtime = FakeSession()

        def observed_duration(row):
            return 65 if (row.get("config") or {}).get("context", 0) > 16384 else 10

        with patch.object(adaptive, "scenario_seconds", side_effect=observed_duration):
            result = run_research(runtime, self.store, self.config, self.plan)
        self.assertEqual(runtime.starts, [16384, 32768])
        self.assertEqual(result["status"], "completed")
        self.assertIn("увеличения времени ответа", result["reason"])
        self.assertEqual(result["alternative_context"], 16384)

    def test_default_opencode_targets_native_ceiling(self):
        row = dict(self.store.models()[0], context_limit=1048576)
        self.store.upsert_model(row)
        plan = {**self.plan, "goal": "opencode"}
        preview = adaptive.preview_adaptive(self.store, self.config, plan)
        self.assertEqual(preview["max_context"], 1048576)
        self.assertEqual(preview["model_context_limit"], 1048576)
        self.assertGreater(preview["estimate_min_seconds"], 0)
        self.assertGreater(preview["estimate_max_seconds"], 600)
        self.assertEqual(adaptive.preview_adaptive(self.store, self.config,
                         {**plan, "max_context": 131072})["max_context"], 131072)

    def test_resume_legacy_job_preserves_saved_target_and_explicit_budget(self):
        plan = {**self.plan, "goal": "opencode", "budget_seconds": 1,
                "resolved_max_context": 131072, "adaptive_method": adaptive.METHOD,
                "base_config": self.config.to_dict()}
        saved = self.store.create_research(plan)
        self.store.update_research(saved["id"], {"status": "stopped"})
        finished = resume_research(FakeSession(), self.store, saved["id"])
        self.assertEqual(finished["id"], saved["id"])
        self.assertEqual(finished["plan"]["resolved_max_context"], 131072)
        self.assertEqual(finished["plan"]["budget_seconds"], 1)

    def test_opencode_opens_256k_but_selects_responsive_profile(self):
        self.store.upsert_model(dict(self.store.models()[0], context_limit=1048576))
        plan = {**self.plan, "goal": "opencode", "max_context": 1048576}
        runtime = FakeSession()

        def elapsed(row):
            return 10 if row["config"]["context"] <= 131072 else 25

        with patch.object(adaptive, "scenario_seconds", side_effect=elapsed):
            result = run_research(runtime, self.store, self.config, plan)
        self.assertEqual(runtime.starts[:4], [32768, 65536, 131072, 262144])
        self.assertEqual(result["selection_policy"], "opencode_interactive_v2")
        self.assertEqual(result["largest_observed_context"], 262144)
        self.assertEqual(result["capacity_context"], 131072)
        self.assertIn(196608, runtime.starts)
        self.assertNotIn(524288, runtime.starts)
        self.assertEqual(result["winner_result_id"], result["capacity_result_id"])
        self.assertEqual(result["winner_long_context_accepted_tokens"], 16384)

    def test_opencode_bisects_failed_allocation_through_96k(self):
        class LimitedSession(FakeSession):
            def start(self, config, **kwargs):
                if config.context > 98304:
                    self.starts.append(config.context)
                    return {"status": "error", "error": "out of memory"}
                return super().start(config)

        runtime = LimitedSession()
        result = run_research(runtime, self.store, self.config, {**self.plan, "goal": "opencode"})
        self.assertIn(98304, runtime.starts)
        self.assertEqual(result["largest_observed_context"], 98304)
        self.assertEqual(result["capacity_context"], 98304)
        failed_or_expanded = [step for step in result["completed_steps"] if step["stage"] == "context"]
        self.assertLessEqual(len(failed_or_expanded), 5)

    def test_context_mismatch_skips_placement_retry(self):
        runtime = FakeSession()
        stages = []

        def emit(event, payload):
            if event == "research_progress":
                stages.append(payload.get("stage"))

        def clamped_resident(model):
            return {"context_length": min(runtime.client.context, 8192)}

        with patch.object(runtime.client, "resident", clamped_resident), \
             patch.object(runtime, "start", wraps=runtime.start) as start:
            result = run_research(runtime, self.store, self.config,
                                  {**self.plan, "max_context": 16384}, emit=emit)
        self.assertNotIn("placement", stages)
        self.assertEqual({call.args[0].gpu_layers for call in start.call_args_list}, {99})
        self.assertEqual(result["status"], "completed")
        winner = next(row for row in self.store.results() if row["id"] == result["winner_result_id"])
        self.assertEqual(winner["config"]["context"], 8192)
        self.assertEqual(winner["config"]["gpu_layers"], 99)

    def test_startup_error_with_memory_statistics_skips_placement_retry(self):
        runtime = FakeSession()
        error = ("Server context 8192 differs from requested 16384 beyond the allowed "
                 "managed-server upward adjustment.\nCUDA0 memory breakdown: 5200 MiB")
        with patch.object(runtime, "start", return_value={"status": "error", "error": error}) as start:
            result = run_research(runtime, self.store, self.config, {**self.plan, "max_configs": 2})
        self.assertEqual([(call.args[0].context, call.args[0].gpu_layers) for call in start.call_args_list],
                         [(16384, 99), (8192, 99)])
        self.assertEqual(result["completed_steps"][0]["reason"], error)

    def test_memory_error_still_reaches_placement_retry(self):
        runtime = FakeSession()
        start_session = runtime.start

        def limited_start(config, **kwargs):
            if config.gpu_layers == 99 and config.context == 16384:
                return {"status": "error", "error": "out of memory"}
            return start_session(config, **kwargs)

        with patch.object(runtime, "start", side_effect=limited_start) as start:
            result = run_research(runtime, self.store, self.config, {**self.plan, "max_context": 16384})
        launches = [(call.args[0].context, call.args[0].gpu_layers) for call in start.call_args_list]
        self.assertIn((16384, 24), launches)
        self.assertIn("placement", [step["stage"] for step in result["completed_steps"]])
        self.assertEqual(result["status"], "completed")
        winner = next(row for row in self.store.results() if row["id"] == result["winner_result_id"])
        self.assertEqual(winner["config"]["gpu_layers"], 24)

    def test_preview_uses_long_timing_even_when_extraction_failed(self):
        plan = {**self.plan, "goal": "opencode"}
        runtime = FakeSession()
        def failed_extraction(client, model, context, stop, **kwargs):
            result = measure_tool_context(client, model, context, stop, **kwargs)
            result["summary"]["median_scenario_seconds"] = 87
            result["long_context"].update(input_verified=True, accepted_tokens=32000,
                                          validated=False, reason="extraction failed")
            return result

        with patch.object(adaptive, "measure_tool_context", side_effect=failed_extraction):
            run_research(runtime, self.store, self.config, {**plan, "max_context": 32768})
        preview = adaptive.preview_adaptive(self.store, self.config, plan)
        self.assertIn("сохранённым замерам длинного ввода", preview["estimate_source"])
        self.assertLess(preview["estimate_max_seconds"], 600)

    def test_history_can_suggest_96k_without_authorizing_reuse(self):
        plan = {**self.plan, "goal": "opencode", "max_context": 131072}
        old = self.store.save_result({"model_id": self.config.model_id, "status": "completed",
                                      "effective_config_verified": True,
                                      "effective_config": {"context": 98304},
                                      "artifact": {"digest": "old-single-shard"}})
        runtime = FakeSession()
        result = run_research(runtime, self.store, self.config, plan)
        self.assertEqual(runtime.starts[:4], [32768, 65536, 98304, 131072])
        current = next(step for step in result["completed_steps"] if step["context"] == 98304)
        self.assertFalse(current["reused"])
        self.assertNotEqual(current["result_id"], old["id"])

    def test_million_token_slot_never_becomes_a_million_token_request(self):
        self.store.upsert_model(dict(self.store.models()[0], context_limit=1048576))
        self.store.save_result({"model_id": self.config.model_id, "status": "completed",
                                "config": self.config.to_dict(), "workload": {"method": LEGACY_LONG_TOOL_METHOD},
                                "long_context": {"input_verified": True, "accepted_tokens": 32000},
                                "summary": {"median_scenario_seconds": 1100}})
        runtime = FakeSession()
        plan = {**self.plan, "goal": "opencode"}
        preview = adaptive.preview_adaptive(self.store, self.config, plan)
        self.assertEqual(preview["history_probe_targets"], [4096, 8192, 16384])
        self.assertLess(preview["estimate_max_seconds"], 1800)
        result = run_research(runtime, self.store, self.config, plan)
        self.assertEqual(result["largest_observed_context"], 1048576)
        requests = [len(payload["prompt"]) for path, payload in runtime.client.requests if path == "/completion"]
        self.assertEqual(requests, [4096, 8192, 16384])
        self.assertEqual(result["winner_history_target_tokens"], 16384)

    def test_long_probe_stops_growing_at_interactive_latency_bound(self):
        tested = []

        def observe(client, model, context, stop, *, input_tokens):
            tested.append(input_tokens)
            result = measure_tool_context(client, model, context, stop, input_tokens=input_tokens)
            result["long_context"]["first_useful_seconds"] = 20
            return result

        with patch.object(adaptive, "measure_tool_context", side_effect=observe):
            result = run_research(FakeSession(), self.store, self.config,
                                  {**self.plan, "goal": "opencode", "max_context": 65536})
        self.assertEqual(tested, [4096])
        self.assertEqual(result["winner_long_context_accepted_tokens"], 4096)
        self.assertIn("не уложится", result["reason"])

    def test_long_probe_timeout_moves_to_next_responsive_profile_without_cancelling_job(self):
        tested = []
        runtime = FakeSession()

        def observe(client, model, context, stop, *, input_tokens):
            tested.append((context, input_tokens))
            if context == 65536:
                raise InteractiveTimeout("Первый полезный ответ не появился за 30 с")
            return measure_tool_context(client, model, context, stop, input_tokens=input_tokens)

        with (patch.object(adaptive, "measure_tool_context", side_effect=observe),
              patch.object(adaptive, "scenario_seconds", return_value=.1)):
            result = run_research(runtime, self.store, self.config,
                                  {**self.plan, "goal": "opencode", "max_context": 65536})
        self.assertEqual(tested, [(65536, 4096), (32768, 4096), (32768, 8192)])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["capacity_context"], 32768)
        self.assertFalse(result["partial"])
        self.assertEqual(runtime.unloads, 1)

    def test_expert_cache_uses_runtime_logs_and_continues_with_better_variant(self):
        class CacheSession(FakeSession):
            def __init__(self):
                super().__init__()
                self.placements = []

            def start(self, config, **kwargs):
                amount = adaptive.expert_cache_mib(config.extra_args)
                self.placements.append((config.context, amount))
                if config.context >= 65536 and amount > 4096:
                    return {"status": "error", "error": "out of memory"}
                result = super().start(config)
                self.snapshot = {"status": "ready", "config": config.to_dict()}
                self.client.local = True
                self.client.model_info = {"moe_cache": [{"device": "CUDA0", "capacity_mib": amount,
                                                         "host_experts_mib": 16384}]}
                return result

        configuration = replace(self.config, extra_args=("--moe-cache-mib", "4096"))
        plan = {**self.plan, "goal": "opencode", "max_context": 65536}
        runtime = CacheSession()
        counters = {"gpus": [{"name": "Fixture GPU", "used_bytes": 10 << 30, "total_bytes": 16 << 30}]}

        def measured_time(row):
            amount = adaptive.expert_cache_mib(row["config"]["extra_args"])
            return 4 if amount == 2560 else 5 if amount == 5120 else 10

        with (patch.object(adaptive, "verify_benchmark_model", return_value=configuration),
              patch.object(adaptive.Telemetry, "snapshot", return_value=counters),
              patch.object(adaptive, "scenario_seconds", side_effect=measured_time)):
            result = run_research(runtime, self.store, configuration, plan)
        self.assertEqual(runtime.placements[:4],
                         [(32768, 4096), (32768, 5120), (65536, 5120), (65536, 2560)])
        self.assertEqual(result["capacity_context"], 65536)
        winner = next(row for row in self.store.results() if row["id"] == result["winner_result_id"])
        self.assertTrue(winner["adaptive_moe_cache_verified"])
        self.assertEqual(adaptive.expert_cache_mib(winner["config"]["extra_args"]), 2560)

    def test_reused_expert_cache_baseline_loads_without_repeating_the_scenario(self):
        class CacheSession(FakeSession):
            def start(self, config, **kwargs):
                result = super().start(config)
                self.snapshot = {"status": "ready", "config": config.to_dict()}
                self.client.local = True
                self.client.model_info = {"moe_cache": [{"device": "CUDA0",
                    "capacity_mib": adaptive.expert_cache_mib(config.extra_args), "host_experts_mib": 16384}]}
                return result

        configuration = replace(self.config, extra_args=("--moe-cache-mib", "4096"))
        plan = {**self.plan, "goal": "opencode", "max_context": 32768}
        counters = {"gpus": [{"name": "Fixture GPU", "used_bytes": 10 << 30, "total_bytes": 16 << 30}]}
        with patch.object(adaptive, "verify_benchmark_model", return_value=configuration):
            run_research(CacheSession(), self.store, configuration, {**plan, "max_configs": 1})
            runtime = CacheSession()
            calls = []

            def observed(client, model, goal, context, runs, stop):
                calls.append(client.model_info["moe_cache"][0]["capacity_mib"])
                return measure(client, model, goal, context, runs, stop)

            with (patch.object(adaptive.Telemetry, "snapshot", return_value=counters),
                  patch.object(adaptive, "measure", side_effect=observed)):
                result = run_research(runtime, self.store, configuration, {**plan, "max_configs": 2})
        self.assertTrue(result["completed_steps"][0]["reused"])
        self.assertEqual(calls, [5120])
        self.assertEqual(runtime.starts[:2], [32768, 32768])
        self.assertEqual(runtime.unloads, 1)

    def test_two_slow_windows_trigger_allocation_only_diagnosis_at_ceiling(self):
        requests = []
        runtime = FakeSession()

        def run(client, model, goal, context, runs, stop):
            requests.append(context)
            if context in (65536, 131072):
                raise InteractiveTimeout("Первый полезный ответ не появился за 30 с")
            return measure(client, model, goal, context, runs, stop)

        with patch.object(adaptive, "measure", side_effect=run):
            result = run_research(runtime, self.store, self.config, {**self.plan, "goal": "opencode"})
        self.assertEqual(requests, [32768, 65536, 131072])
        self.assertEqual(result["largest_observed_context"], 262144)
        allocation = next(row for row in self.store.results() if row["id"] == result["largest_observed_result_id"])
        self.assertEqual(allocation["status"], "observed_context")
        self.assertTrue(allocation["adaptive_allocation_only"])
        self.assertEqual(allocation["runs"], [])
        self.assertEqual(result["capacity_context"], 32768)

    def test_opencode_tries_mtp_draft_four_even_when_two_is_slower(self):
        class DraftSession(FakeSession):
            def __init__(self):
                super().__init__()
                self.variants = []

            def start(self, config, **kwargs):
                self.variants.append(config.draft if config.mtp else 0)
                return super().start(config, **kwargs)

        config = replace(self.config, capabilities=("mtp",))
        runtime = DraftSession()

        def measured_time(row):
            return 25 if row["config"]["mtp"] and row["config"]["draft"] == 2 else 10

        with (patch.object(adaptive, "verify_benchmark_model", return_value=config),
              patch.object(adaptive, "scenario_seconds", side_effect=measured_time)):
            run_research(runtime, self.store, config, {**self.plan, "goal": "opencode", "max_context": 32768})
        self.assertEqual(runtime.variants[:4], [0, 1, 2, 4])

    def test_mtp_hint_is_checked_at_the_actual_final_window_and_uses_verified_decode(self):
        class DraftSession(FakeSession):
            def start(self, config, **kwargs):
                self.client.active = config
                return super().start(config, **kwargs)

        config = replace(self.config, capabilities=("mtp",))
        runtime = DraftSession()

        def run(client, model, goal, context, runs, stop):
            result = measure(client, model, goal, context, runs, stop)
            active = client.active
            for row in result["runs"]:
                row["draft_n"] = 6 if active.mtp else None
                for turn in row["turns"]:
                    turn["tokens"] = 32
            result["summary"]["median_tokens_per_second"] = 75 if active.mtp else 59
            return result

        def elapsed(row):
            candidate = row["config"]
            if candidate["context"] == 32768:
                return 22 if candidate["mtp"] else 20
            return 10.2 if candidate["mtp"] else 10

        with (patch.object(adaptive, "verify_benchmark_model", return_value=config),
              patch.object(adaptive, "measure", side_effect=run),
              patch.object(adaptive, "scenario_seconds", side_effect=elapsed),
              patch("model_studio.benchmarks.recommendations.historical_mtp_draft", return_value=2) as hint):
            result = run_research(runtime, self.store, config, {**self.plan, "goal": "opencode", "max_context": 65536})
        self.assertEqual(hint.call_args.args[0]["config"]["context"], 65536)
        challenger = next(step for step in result["completed_steps"] if step["stage"] == "acceleration"
                          and step["context"] == 65536)
        self.assertEqual(challenger["config"]["draft"], 2)
        repeats = [step for step in result["completed_steps"] if step["stage"] == "confirmation"]
        self.assertEqual([(step["context"], step["config"]["mtp"]) for step in repeats],
                         [(65536, False), (65536, True)])
        self.assertEqual(result["winner_result_id"], challenger["result_id"])
        self.assertTrue(result["winner_long_context_verified"])

    def test_timeout_without_history_proof_is_explicitly_partial(self):
        with patch.object(adaptive, "measure_tool_context", side_effect=InteractiveTimeout("30 с")):
            result = run_research(FakeSession(), self.store, self.config,
                                  {**self.plan, "goal": "opencode", "max_context": 32768})
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["partial"])
        self.assertTrue(result["winner_result_id"])
        self.assertFalse(result["winner_long_context_verified"])

    def test_history_starts_at_256k_then_refines_128k_boundary_using_verified_cache_group(self):
        self.store.upsert_model(dict(self.store.models()[0], context_limit=1048576))
        requested = replace(self.config, extra_args=("--moe-cache-mib", "4096"))
        measured = replace(requested, extra_args=("--moe-cache-mib", "5120"))
        self._archived_window(requested, 6.61)
        for size, seconds in ((65536, 6.6), (98304, 6.4), (131072, 6.52), (262144, 23.51), (524288, 68)):
            self._archived_window(replace(measured, context=size), seconds)

        class CachedSession(FakeSession):
            def start(self, config, **kwargs):
                amount = adaptive.expert_cache_mib(config.extra_args)
                self.client.model_info = {"moe_cache": [{"device": "CUDA0", "capacity_mib": amount,
                                                         "host_experts_mib": 16384}]}
                return super().start(config, **kwargs)

        plan = {**self.plan, "goal": "opencode"}
        runtime = CachedSession()
        preview = adaptive.preview_adaptive(self.store, requested, plan)
        self.assertEqual(preview["window_anchor_context"], 131072)
        self.assertEqual(preview["window_first_context"], 262144)
        self.assertEqual(preview["window_slow_bound_context"], 262144)
        self.assertEqual(preview["max_context"], 1048576)

        def fresh(client, model, goal, context, runs, stop):
            snapshot = measure(client, model, goal, context, runs, stop)
            snapshot["summary"]["median_scenario_seconds"] = 18
            return snapshot

        with (patch.object(adaptive, "verify_benchmark_model", return_value=requested),
              patch.object(adaptive, "measure", side_effect=fresh) as live):
            result = run_research(runtime, self.store, requested, plan)
        measurements = [step for step in result["completed_steps"] if step["stage"] == "context"]
        self.assertEqual([(step["context"], step["reused"]) for step in measurements],
                         [(262144, True), (131072, True), (196608, False)])
        self.assertEqual([call.args[3] for call in live.call_args_list], [196608])
        self.assertEqual(result["plan"]["window_policy"], "opencode_history_boundary_v1")
        self.assertEqual(result["capacity_context"], 131072)
        self.assertEqual(result["largest_observed_context"], 262144)
        self.assertNotIn(524288, runtime.starts)

    def test_window_anchor_uses_all_matching_trials_from_the_latest_series(self):
        baseline = self._archived_window(replace(self.config, context=32768), 8)
        wide = replace(self.config, context=131072)
        recent = [self._archived_window(wide, seconds) for seconds in (24, 8, 8)]
        older = [self._archived_window(wide, 24, run_id="older") for _ in range(3)]
        def plan(rows):
            return adaptive._history_window_plan(self.config, 32768, 262144, rows, 1,
                                                 baseline["artifact"], baseline["environment"])[0]
        self.assertEqual(plan([*recent, *older, baseline])["window_anchor_context"], 131072)
        ungrouped = [{**row, "research_id": None} for row in recent]
        self.assertEqual(plan([*ungrouped, baseline])["window_slow_bound_context"], 131072)

    def test_confirmation_budget_includes_startup_of_the_missing_finalist(self):
        config = replace(self.config, context=131072, capabilities=("mtp",))
        self._archived_window(config, 10.1)
        self._archived_window(config, 10.0)
        self._archived_window(replace(config, mtp=True, draft=2), 10.1, elapsed=50)
        plan = {**self.plan, "goal": "opencode", "max_context": 131072, "budget_seconds": 30}
        with (patch.object(adaptive, "verify_benchmark_model", return_value=config),
              patch.object(adaptive, "measure", wraps=measure) as live,
              patch("model_studio.benchmarks.recommendations.historical_mtp_draft", return_value=2)):
            result = run_research(FakeSession(), self.store, config, plan)
        self.assertIsNotNone(result["winner_result_id"])
        live.assert_not_called()

    def test_decision_view_separates_timeout_from_measured_cost_and_rejects_other_jobs(self):
        from model_studio.benchmarks.reports import experiment_report_text
        base = replace(self.config, context=131072, extra_args=("--moe-cache-mib", "5120"))
        winner = self._archived_window(base, 6.52)
        larger = self._archived_window(replace(base, context=262144), 23.51)
        timeout = self._archived_window(replace(base, context=196608), 9)
        timeout.update(status="error", adaptive_interactive_timeout=True, summary=None,
                       adaptive_observed_context=196608, error="Первый полезный ответ не появился за 30 с")
        unrelated = self._archived_window(replace(base, context=163840), 1)
        rows = [winner, larger, timeout, unrelated]
        job = {"id": "test", "selection_policy": "opencode_interactive_v2", "goal": "opencode",
               "plan": {"mode": "adaptive", "goal": "opencode"}, "winner_result_id": winner["id"],
               "completed_steps": [{"stage": "context", "result_id": r["id"]} for r in rows[:3]]}
        view = adaptive.describe_adaptive_result(job, rows)
        items = {item["key"]: item for item in view["decision_items"]}
        self.assertIn("16,99 с", items["window"]["headline"])
        self.assertIn("192K", items["window"]["detail"])
        self.assertNotIn("160K", items["window"]["detail"])
        self.assertIn("5 ГиБ", items["experts"]["headline"])
        self.assertIn("нет пары", items["mtp"]["headline"])
        self.assertIn("16,99 с", experiment_report_text(rows, "fixture", {**job, **view}))
        self.assertNotIn("decision_items", job)
        for field, difference in (("environment", {"driver": "other"}), ("artifact", {"digest": "other"}),
                                  ("workload", {"signature": "different"}), ("config", {"gpu_layers": 23}),
                                  ("effective_config", {"kv_type": "q8_0"})):
            with self.subTest(field=field):
                changed = {**larger, field: {**larger[field], **difference}}
                item = adaptive.describe_adaptive_result(job, [winner, changed])["decision_items"][0]
                self.assertIn("Нет замера", item["headline"])
        self.assertNotIn("decision_items", adaptive.describe_adaptive_result({**job, "selection_policy": None}, rows))

    def test_decision_mtp_speed_requires_two_linked_repeats_with_matching_lengths(self):
        config = replace(self.config, capabilities=("mtp",))
        off = self._archived_window(config, 6.5)
        on = self._archived_window(replace(config, mtp=True, draft=2), 6.6)
        for row, rate in ((off, 40), (on, 55)):
            row["summary"]["median_tokens_per_second"] = rate
            row["runs"] = [{"turns": [{"tokens": 65}]}]
        job = {"winner_result_id": on["id"], "selection_policy": "opencode_interactive_v2",
               "completed_steps": [{"result_id": r["id"]} for r in (off, on)],
               "confirmation_result_ids": {off["id"]: "repeat-off", on["id"]: "repeat-on"}}
        repeats = [{**off, "id": "repeat-off"}, {**on, "id": "repeat-on"}]
        def explain():
            return adaptive.describe_adaptive_result(job, [off, on, *repeats])["decision_items"][1]
        self.assertIn("55", explain()["detail"])
        repeats[1]["runs"] = [{"turns": [{"tokens": 48}]}]
        self.assertNotIn("ток/с", explain()["detail"])
        repeats[1]["runs"] = on["runs"]
        job["confirmation_result_ids"] = {}
        self.assertNotIn("ток/с", explain()["detail"])

    def test_archived_confirmation_only_measures_missing_side_of_mtp_pair(self):
        config = replace(self.config, context=131072, capabilities=("mtp",))
        self._archived_window(config, 10.1)
        self._archived_window(config, 10.0)
        self._archived_window(replace(config, mtp=True, draft=2), 10.1)

        class DraftSession(FakeSession):
            def start(self, config, **kwargs):
                self.client.active = config
                return super().start(config, **kwargs)

        def only_missing(client, model, goal, context, runs, stop):
            result = measure(client, model, goal, context, runs, stop)
            for run in result["runs"]:
                run["draft_n"] = 6
            return result

        plan = {**self.plan, "goal": "opencode", "max_context": 131072}
        with (patch.object(adaptive, "verify_benchmark_model", return_value=config),
              patch.object(adaptive, "measure", side_effect=only_missing) as live,
              patch("model_studio.benchmarks.recommendations.historical_mtp_draft", return_value=2)):
            result = run_research(DraftSession(), self.store, config, plan)
        self.assertEqual(live.call_count, 1)
        repeats = [step for step in result["completed_steps"] if step["stage"] == "confirmation"]
        self.assertEqual([(step["context"], step["config"]["mtp"]) for step in repeats], [(131072, True)])
        self.assertEqual(len(result["confirmation_result_ids"]), 2)
        view = adaptive.describe_adaptive_result(result, self.store.results())
        self.assertEqual(len(view["mtp_control_pair"]), 2)
        self.assertTrue(all("confirmation" in sample for sample in view["mtp_control_pair"]))

    def test_only_conclusive_negative_history_with_fixed_parser_is_reused(self):
        plan = {**self.plan, "goal": "opencode", "max_context": 32768}

        def failed(client, model, context, stop, *, input_tokens):
            value = measure_tool_context(client, model, context, stop, input_tokens=input_tokens)
            value["long_context"].update(validated=False, extraction_verified=False, final_answer_seen=True,
                                         reason="Ответ не содержит контрольные факты")
            return value

        def old_parser(*args, **kwargs):
            value = failed(*args, **kwargs)
            value["long_context"].pop("answer_parser_version", None)
            return value

        with patch.object(adaptive, "measure_tool_context", side_effect=old_parser):
            run_research(FakeSession(), self.store, self.config, plan)
        with patch.object(adaptive, "measure_tool_context", side_effect=failed) as corrected:
            run_research(FakeSession(), self.store, self.config, plan)
        self.assertEqual(corrected.call_count, 1)
        runtime = FakeSession()
        with patch.object(adaptive, "measure_tool_context", side_effect=failed) as no_repeat:
            result = run_research(runtime, self.store, self.config, plan)
        self.assertEqual(no_repeat.call_count, 0)
        self.assertEqual(runtime.starts, [])
        self.assertTrue(result["partial"])
        self.assertIn("Повторно использована", result["capacity_long_context_reason"])

    def test_close_kv_pair_prefers_precision_unless_speed_or_memory_justify_compression(self):
        config = replace(self.config, capabilities=("kv-cache",))
        f16 = self._archived_window(config, 6.78)
        q8 = self._archived_window(replace(config, kv_type="q8_0"), 6.61)
        q4 = self._archived_window(replace(config, kv_type="q4_0"), 6.58)
        self.assertEqual(adaptive._choose([q4, q8, f16], "opencode")["id"], f16["id"])
        self.assertEqual(adaptive._choose([q4, q8], "opencode")["id"], q8["id"])
        quicker = self._archived_window(replace(config, kv_type="q8_0"), 3.1)
        self.assertEqual(adaptive._choose([f16, quicker], "opencode")["id"], quicker["id"])
        f16["adaptive_residency"] = {"gpu_percent": 85, "ram_estimate_bytes": 4 << 30}
        q8["adaptive_residency"] = {"gpu_percent": 96, "ram_estimate_bytes": 2 << 30}
        self.assertEqual(adaptive._choose([f16, q8], "opencode")["id"], q8["id"])
        changed = self._archived_window(replace(config, gpu_layers=24), 6.78)
        self.assertEqual(adaptive._choose([changed, q8], "opencode")["id"], q8["id"])

    def test_practical_two_seconds_are_a_tie_but_twenty_three_seconds_set_an_upper_bound(self):
        base = self._archived_window(self.config, 6)
        bigger = self._archived_window(replace(self.config, context=131072), 8)
        slow = self._archived_window(replace(self.config, context=262144), 23)
        self.assertTrue(adaptive._opencode_time_tied(6, 8))
        self.assertTrue(adaptive._opencode_time_tied(8, 6))
        self.assertFalse(adaptive._materially_faster(6, 8, "opencode"))
        self.assertFalse(adaptive._opencode_time_tied(6, 23, adaptive.OPENCODE_MARGIN))
        self.assertEqual(adaptive._choose([base, bigger, slow], "opencode")["id"], bigger["id"])
        preview = adaptive.preview_adaptive(self.store, self.config, {**self.plan, "goal": "opencode"})
        self.assertEqual(preview["window_anchor_context"], 131072)
        self.assertEqual(preview["window_slow_bound_context"], 262144)

    def test_kv_downgrade_needs_confirmation_for_moderate_whole_task_gain(self):
        config = replace(self.config, capabilities=("kv-cache",))
        f16 = self._archived_window(config, 20)
        faster_by_two = self._archived_window(replace(config, kv_type="q8_0"), 18)
        at_threshold = self._archived_window(replace(config, kv_type="q8_0"), 17)
        faster = self._archived_window(replace(config, kv_type="q8_0"), 12)
        f16_repeat = self._archived_window(config, 21)
        q8_repeat = self._archived_window(replace(config, kv_type="q8_0"), 13)
        self.assertEqual(adaptive._choose([f16, faster_by_two], "opencode")["id"], f16["id"])
        self.assertEqual(adaptive._choose([f16, at_threshold], "opencode")["id"], f16["id"])
        self.assertEqual(adaptive._choose([f16, faster], "opencode")["id"], f16["id"])
        self.assertEqual(adaptive._choose([f16, faster], "documents")["id"], faster["id"])
        self.assertEqual(adaptive._choose([f16, faster], "chat")["id"], faster["id"])
        confirmed = {f16["id"]: f16_repeat, faster["id"]: q8_repeat}
        self.assertEqual(adaptive._choose([f16, faster], "opencode", confirmed)["id"], faster["id"])
        self.assertEqual(adaptive._kv_downgrade_reason(faster, f16, confirmed), "confirmed_speed")
        quick_f16 = self._archived_window(config, 1)
        quick_q8 = self._archived_window(replace(config, kv_type="q8_0"), .5)
        self.assertEqual(adaptive._choose([quick_f16, quick_q8], "opencode")["id"], quick_f16["id"])
        # A working larger Q8 window is neither penalized nor reported as an exact speed win.
        larger = self._archived_window(replace(config, context=65536, kv_type="q8_0"), 20)
        self.assertEqual(adaptive._choose([f16, larger], "opencode")["id"], larger["id"])
        self.assertIsNone(adaptive._kv_downgrade_reason(larger, f16, confirmed))

    def test_kv_tuner_confirms_only_moderate_gain_and_does_not_claim_blocked_repeat(self):
        config = replace(self.config, capabilities=("kv-cache",))
        plan = {**self.plan, "goal": "opencode", "max_context": 32768}

        class KVSession(FakeSession):
            def start(self, config, **kwargs):
                self.client.kv_type = config.kv_type
                return super().start(config, **kwargs)

        def observed(client, model, goal, context, runs, stop):
            result = measure(client, model, goal, context, runs, stop)
            result["summary"]["median_scenario_seconds"] = 20 if client.kv_type == "f16" else 12
            return result

        with (patch.object(adaptive, "verify_benchmark_model", return_value=config),
              patch.object(adaptive, "measure", side_effect=observed)):
            blocked = run_research(KVSession(), self.store, config, {**plan, "max_configs": 2})
            accepted = run_research(KVSession(), self.store, config, plan)
        self.assertIsNone(blocked["winner_kv_reason"])
        self.assertEqual(accepted["winner_kv_reason"], "confirmed_speed")
        items = adaptive.describe_adaptive_result(accepted, self.store.results())["decision_items"]
        self.assertIn("обоих замерах", next(item["headline"] for item in items if item["key"] == "kv"))
        self.assertEqual([step["config"]["kv_type"] for step in accepted["completed_steps"]
                          if step["stage"] == "confirmation"], ["f16", "q8_0"])
        self.assertEqual([step["config"]["kv_type"] for step in accepted["completed_steps"]
                          if step["stage"] == "kv"], ["q8_0"])

    def test_tuner_does_not_repeat_near_equal_kv_times(self):
        config = replace(self.config, capabilities=("kv-cache",))

        class KVSession(FakeSession):
            def start(self, config, **kwargs):
                self.client.kv_type = config.kv_type
                return super().start(config, **kwargs)

        def observed(client, model, goal, context, runs, stop):
            result = measure(client, model, goal, context, runs, stop)
            result["summary"]["median_scenario_seconds"] = 6.78 if client.kv_type == "f16" else 6.61
            return result

        with (patch.object(adaptive, "verify_benchmark_model", return_value=config),
              patch.object(adaptive, "measure", side_effect=observed)):
            result = run_research(KVSession(), self.store, config,
                                  {**self.plan, "goal": "opencode", "max_context": 32768})
        self.assertEqual([step["stage"] for step in result["completed_steps"]], ["baseline", "kv"])
        winner = next(row for row in self.store.results() if row["id"] == result["winner_result_id"])
        self.assertEqual(winner["config"]["kv_type"], "f16")

    def test_kv_oom_recovery_remains_eligible_without_a_precise_timing_pair(self):
        config = replace(self.config, capabilities=("kv-cache",))

        class KVSession(FakeSession):
            def start(self, config, **kwargs):
                if config.kv_type == "f16":
                    return {"status": "error", "error": "out of memory"}
                return super().start(config, **kwargs)

        with patch.object(adaptive, "verify_benchmark_model", return_value=config):
            result = run_research(KVSession(), self.store, config,
                                  {**self.plan, "goal": "opencode", "max_context": 32768})
        winner = next(row for row in self.store.results() if row["id"] == result["winner_result_id"])
        self.assertEqual(winner["config"]["kv_type"], "q8_0")
        self.assertIsNone(result["winner_kv_reason"])
        self.assertNotIn("ускорение полной задачи", result["winner_reason"])
        items = adaptive.describe_adaptive_result(result, self.store.results())["decision_items"]
        self.assertIn("не хватило памяти", next(item["headline"] for item in items if item["key"] == "kv"))

    def test_native_tool_call_required_and_checked(self):
        runtime = FixtureRuntime()
        result = measure(runtime, "fixture", "opencode", 32768, 1, threading.Event())
        self.assertTrue(result["goal_evidence"]["tool_call_verified"])
        self.assertTrue(result["goal_evidence"]["answer_verified"])
        self.assertEqual(result["method"], OPENCODE_METHOD)
        self.assertFalse(runtime.requests[0][1]["cache_prompt"])
        self.assertTrue(runtime.requests[1][1]["cache_prompt"])
        first, second = result["runs"][0]["turns"]
        self.assertEqual(first["prompt_tokens"] + second["prompt_tokens"], result["runs"][0]["prompt_tokens"])
        self.assertAlmostEqual(result["runs"][0]["generation_seconds"], .2)
        runtime.correct = False
        result = measure(runtime, "fixture", "opencode", 32768, 1, threading.Event())
        self.assertFalse(result["goal_evidence"]["validated"])
        self.assertEqual(len(result["runs"][0]["turns"]), 1)

    def test_llama_tool_deadline_interrupts_a_silent_http_stream(self):
        phases = {"headers": None, "reasoning": {"reasoning_content": "reasoning"},
                  "tool": {"tool_calls": [{"index": 0, "function": {"name": "read_file"}}]}}
        for phase, delta in phases.items():
            with self.subTest(phase=phase):
                waiting, release = threading.Event(), threading.Event()

                class RuntimeHandler(BaseHTTPRequestHandler):
                    protocol_version = "HTTP/1.1"

                    def log_message(self, *_):
                        pass

                    def do_POST(self):
                        self.rfile.read(int(self.headers["Content-Length"]))
                        if delta is not None:
                            self.send_response(200)
                            self.send_header("Content-Type", "text/event-stream")
                            self.send_header("Transfer-Encoding", "chunked")
                            self.end_headers()
                            event = f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\n".encode()
                            self.wfile.write(f"{len(event):x}\r\n".encode() + event + b"\r\n")
                            self.wfile.flush()
                        waiting.set()
                        release.wait(5)
                        self.close_connection = True

                with ThreadingHTTPServer(("127.0.0.1", 0), RuntimeHandler) as server:
                    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
                    thread.start()
                    try:
                        runtime = LlamaCppBackend(f"http://127.0.0.1:{server.server_port}", 32768)
                        stop = threading.Event()
                        started = time.perf_counter()
                        timeout_message = "Ответ не завершился" if phase == "tool" else "Первый полезный ответ"
                        with patch("model_studio.benchmarks.adaptive_workload.FIRST_USEFUL_SECONDS", .2), \
                             patch("model_studio.benchmarks.adaptive_workload.TURN_SECONDS", .5), \
                             patch("model_studio.benchmarks.adaptive_workload.Telemetry.sample_devices"), \
                             self.assertRaisesRegex(InteractiveTimeout, timeout_message):
                            measure(runtime, "fixture", "opencode", 32768, 1, stop)
                        self.assertTrue(waiting.is_set())
                        self.assertFalse(stop.is_set())
                        self.assertLess(time.perf_counter() - started, 2)
                    finally:
                        release.set()
                        server.shutdown()
                        thread.join(timeout=2)

    def test_ollama_tool_wire_protocol(self):
        requests = []

        class RuntimeHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, payload))
                messages = payload["messages"]
                if len(messages) == 1:
                    message = {"role": "assistant", "tool_calls": [
                        {"function": {"name": "read_file", "arguments": {"path": "src/settings.py"}}}]}
                else:
                    value = messages[-1]["content"].split('"')[1]
                    message = {"role": "assistant", "content": value}
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.end_headers()
                for part in ({"message": message}, {"done": True, "eval_count": 8, "prompt_eval_count": 30,
                              "eval_duration": 200000000, "prompt_eval_duration": 50000000}):
                    self.wfile.write((json.dumps(part) + "\n").encode())

        with ThreadingHTTPServer(("127.0.0.1", 0), RuntimeHandler) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
            thread.start()
            try:
                runtime = OllamaBackend(f"http://127.0.0.1:{server.server_port}", 32768)
                measured = measure(runtime, "fixture", "opencode", 32768, 1, threading.Event())
            finally:
                server.shutdown()
                thread.join(timeout=2)
        self.assertTrue(measured["goal_evidence"]["validated"])
        self.assertEqual(measured["summary"]["median_tokens_per_second"], 40)
        self.assertEqual(measured["summary"]["total_prefill_seconds"], .1)
        self.assertEqual([path for path, _ in requests], ["/api/chat", "/api/chat"])
        request = requests[-1][1]
        self.assertEqual(request["options"]["num_ctx"], 32768)
        self.assertEqual(request["messages"][-1]["tool_name"], "read_file")
        self.assertEqual(request["messages"][-2]["tool_calls"][0]["function"]["arguments"],
                         {"path": "src/settings.py"})

    def test_document_uses_visible_answer_after_template_opened_thinking(self):
        runtime = FixtureRuntime()
        runtime.open_thinking = True
        result = measure(runtime, "fixture", "documents", 16384, 1, threading.Event())
        self.assertTrue(result["goal_evidence"]["usefulness_verified"])
        self.assertEqual(result["runs"][0]["ttft_seconds"], .04)
        runtime.emit_thinking_close = False
        result = measure(runtime, "fixture", "documents", 16384, 1, threading.Event())
        self.assertFalse(result["goal_evidence"]["usefulness_verified"])
        self.assertIsNone(result["runs"][0]["ttft_seconds"])

    def test_chat_and_long_context_distinguish_acceptance_from_usefulness(self):
        runtime = FixtureRuntime()
        result = measure(runtime, "fixture", "chat", 8192, 1, threading.Event())
        self.assertTrue(result["goal_evidence"]["validated"])
        runtime.correct = False
        result = measure(runtime, "fixture", "documents", 16384, 1, threading.Event())
        self.assertTrue(result["goal_evidence"]["input_verified"])
        self.assertFalse(result["goal_evidence"]["usefulness_verified"])
        runtime.correct = True
        runtime.short_input = True
        result = measure(runtime, "fixture", "documents", 16384, 1, threading.Event())
        self.assertTrue(result["goal_evidence"]["extraction_verified"])
        self.assertFalse(result["goal_evidence"]["usefulness_verified"])
