"""Bounded research over one exclusive session lease and saved measurements."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import csv
import hashlib
import json
from pathlib import Path
import platform
import shutil
import subprocess
import threading
from urllib.parse import urlsplit
from math import isfinite

from engine import PROMPT, without_generation_timeout
from model_studio.configuration import LaunchConfig, effective_context_matches, projector_identity
from .agent import METHOD, OUTPUT_TOKENS, TURNS, TARGET_TOKENS, workload, scenario_seconds


_RUN_KEYS = ("index", "tokens", "output_tokens", "generation_seconds",
             "tokens_per_second", "prompt_tokens", "prompt_processed_tokens",
             "prompt_cached_tokens", "prompt_seconds", "ttft_seconds",
             "wall_seconds", "draft_n", "draft_n_accepted", "scenario_seconds", "turns")


def _emit(emit, event: str, payload: dict) -> None:
    if emit:
        emit(event, payload)


def _validate_plan(config: LaunchConfig, plan: dict) -> tuple[list[int], int, int]:
    contexts = plan.get("contexts")
    if not isinstance(contexts, list) or not contexts:
        raise ValueError("Выберите хотя бы один контекст для исследования.")
    if any(type(c) is not int or c < 256 for c in contexts):
        raise ValueError("Размер контекста должен быть целым числом не меньше 256 токенов.")
    contexts = list(dict.fromkeys(contexts))
    max_configs = plan.get("max_configs", 12)
    runs = plan.get("runs", 1)
    target = plan.get("target_context", max(contexts))
    if type(max_configs) is not int or not 1 <= max_configs <= 12:
        raise ValueError("max_configs must be between 1 and 12")
    if type(runs) is not int or not 1 <= runs <= 10:
        raise ValueError("runs must be between 1 and 10")
    if type(target) is not int or target < 256:
        raise ValueError("target_context must be >=256")
    if target not in contexts:
        raise ValueError("Целевой контекст должен быть выбран для исследования")
    if not plan.get("acknowledged_external", False):
        raise ValueError("External clients can compete with research; acknowledge them before starting")
    if config.mtp and "mtp" not in config.capabilities:
        raise ValueError("MTP is not a verified runtime capability")
    if plan.get("scope", "full") not in ("full", "mtp"):
        raise ValueError("Unknown research scope")
    if type(plan.get("skip_existing", True)) is not bool:
        raise ValueError("skip_existing must be boolean")
    if plan.get("scope") == "mtp":
        if config.backend != "llama.cpp" or not config.managed or "mtp" not in config.capabilities:
            raise ValueError("MTP research requires a managed llama.cpp runtime with verified MTP capability")
        if max_configs < 4 * len(contexts):
            raise ValueError("MTP research needs four configurations per selected context")
    return contexts, runs, target


def plan_candidates(config, plan: dict) -> list[dict]:
    """Plan a small ordered sequence, never a context × feature product."""
    config = config if isinstance(config, LaunchConfig) else LaunchConfig.from_dict(config)
    if plan.get("scope") == "experiment":
        from .experiment import experiment_candidates
        return experiment_candidates(config, plan)
    contexts, _, target = _validate_plan(config, plan)
    if plan.get("scope") == "mtp":
        return [{"key": f"mtp:{context}:{draft}", "stage": "acceleration",
                 "config": replace(config, context=context, mtp=draft is not None,
                                   draft=draft if draft is not None else config.draft)}
                for context in contexts for draft in (None, 1, 2, 4)]
    if config.context not in contexts:
        config = replace(config, context=min(contexts))
    cap = plan.get("max_configs", 12)
    candidates = [{"key": "baseline", "stage": "baseline", "config": config}]
    managed_llama = config.backend == "llama.cpp" and config.managed
    if managed_llama and "mtp" in config.capabilities:
        max_draft = plan.get("max_draft", config.draft)
        if type(max_draft) is not int or not 1 <= max_draft <= 32:
            raise ValueError("max_draft must be between 1 and 32")
        variants = [replace(config, mtp=False)] if config.mtp else []
        variants += [replace(config, mtp=True, draft=d) for d in (1, 2, 4) if d <= max_draft]
        for variant in variants:
            if variant == config:
                continue
            candidates.append({"key": f"accel:{int(variant.mtp)}:{variant.draft}",
                               "stage": "acceleration", "config": variant})
    context_candidates = [c for c in contexts if c != config.context]
    # Test the requested maximum even when the configuration budget is small.
    if target in context_candidates:
        context_candidates.remove(target)
        context_candidates.insert(0, target)
    kv_allowed = managed_llama and "kv-cache" in config.capabilities and (
        plan.get("memory_economy") is True or plan.get("fit_failure") is True)
    kv_types = ("f16", "q8_0", "q4_0") if kv_allowed else ()
    def memory_candidates(context, include_current=False):
        return [{"key": f"kv:{context}:{kind}", "stage": "kv",
                 "config": replace(config, context=context, kv_type=kind)}
                for kind in kv_types if include_current or kind != config.kv_type]
    # Compare memory before expensive maximum-context probes. If acceleration
    # can change, repeat the original cache with the same winning acceleration.
    baseline_memory = memory_candidates(config.context, len(candidates) > 1) if plan.get("memory_economy") else []
    target_memory = memory_candidates(target) if target != config.context or not baseline_memory else []
    reserve = len(baseline_memory) + len(target_memory) + bool(context_candidates)
    candidates = candidates[:max(1, cap - reserve)]
    if len(candidates) == 1:
        baseline_memory = [c for c in baseline_memory if c["config"].kv_type != config.kv_type]
    candidates.extend(baseline_memory)
    for index, context in enumerate(context_candidates):
        candidates.append({"key": f"context:{context}", "stage": "context",
                           "config": replace(config, context=context)})
        if index == 0:
            candidates.extend(target_memory)
    if not context_candidates:
        candidates.extend(target_memory)
    return candidates[:cap]


def _artifact(store, config: LaunchConfig) -> dict:
    row = next((r for r in store.models() if r["id"] == config.model_id), None)
    projector = None
    if config.mmproj:
        try:
            projector = projector_identity(config.mmproj)
        except (OSError, RuntimeError, ValueError) as exc:
            projector = {"path": config.mmproj, "identity_verified": False, "error": str(exc)}
    return {"id": config.model_id or None, "digest": row.get("digest") if row else None,
            "identity_verified": bool(row and row.get("identity_verified")),
            "backend": row.get("backend") if row else config.backend,
            "projector": projector}


def verify_benchmark_model(store, config: LaunchConfig, cancel=None) -> LaunchConfig:
    """Finish identity verification before spending time on measurements."""
    from model_studio.catalog import Catalog
    row = next((r for r in store.models() if r["id"] == config.model_id), None)
    if row is None:
        raise ValueError("Модель отсутствует в каталоге. Обновите список моделей.")
    if row.get("backend") == "gguf":
        if row.get("fingerprint"):
            try:
                if Path(config.model).resolve() != Path(row["path"]).resolve():
                    raise ValueError("Путь к файлу модели изменился.")
                Catalog.check_weights(row)
            except (OSError, RuntimeError, ValueError) as exc:
                raise ValueError("Файл модели изменился. Обновите каталог перед тестом.") from exc
        if not row.get("identity_verified") or not row.get("digest"):
            row = Catalog(store).hash_model(row["id"], cancel)
    if not row.get("identity_verified") or not row.get("digest"):
        raise ValueError("Не удалось подтвердить файл модели. Тест не начат.")
    return replace(config, model_id=row["id"])


def _gpu_signature() -> tuple[str | None, str | None]:
    executable = shutil.which("nvidia-smi")
    if not executable:
        return None, None
    try:
        found = subprocess.run([executable, "--query-gpu=name,memory.total,driver_version",
                                "--format=csv,noheader,nounits"], capture_output=True,
                               text=True, timeout=3, check=True,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        devices, versions = [], set()
        for row in csv.reader(found.stdout.splitlines()):
            if len(row) != 3:
                continue
            devices.append(f"{row[0].strip()}:{row[1].strip()}MiB")
            versions.add(row[2].strip())
        return (";".join(devices) or None, ",".join(sorted(versions)) or None)
    except (OSError, subprocess.SubprocessError):
        return None, None


def environment_snapshot(config, client=None, measured: dict | None = None) -> dict:
    """Bounded current runtime and hardware identity, safe for a background worker."""
    config = config if isinstance(config, LaunchConfig) else LaunchConfig.from_dict(config)
    measured = measured or {}
    host = config.host
    local = urlsplit(host).hostname in ("localhost", "127.0.0.1", "::1")
    hardware = driver = None
    if local:
        hardware, driver = _gpu_signature()
        if not hardware:
            processor = platform.processor() or platform.machine()
            hardware = f"CPU:{processor}:{platform.machine()}" if processor else None
            driver = "CPU" if hardware else None
    runtime_build = None
    version = measured.get("server_version") or measured.get("ollama_version")
    if config.managed and config.executable:
        try:
            stat = Path(config.executable).stat()
            runtime_build = f"exe:{stat.st_size}:{stat.st_mtime_ns}"
        except OSError:
            pass
    elif client is not None or local:
        try:
            runtime_client = client if (client is not None and
                getattr(client, "backend", None) == config.backend and
                getattr(client, "host", "").rstrip("/") == host.rstrip("/")) else None
            if runtime_client is None:
                if config.backend == "ollama":
                    from engine import Client
                    runtime_client = Client(host, config.context)
                else:
                    from llama_cpp import LlamaCppClient
                    runtime_client = LlamaCppClient(host, context=config.context)
            if config.backend == "ollama":
                version = runtime_client.request("/api/version", timeout=2).get("version") or version
            else:
                response = runtime_client.request("/version", timeout=2)
                version = response.get("version") or response.get("build_info") or version
        except Exception:
            pass
        runtime_build = version
    supplied = measured.get("environment") if isinstance(measured.get("environment"), dict) else {}
    runtime_build = supplied.get("runtime_build") or runtime_build
    hardware = supplied.get("hardware") or hardware
    driver = supplied.get("driver") or driver
    if runtime_build is not None and not isinstance(runtime_build, str):
        runtime_build = json.dumps(runtime_build, sort_keys=True, default=str)
    projector_digest = None
    projector_verified = not bool(config.mmproj)
    projector_size_bytes = None
    projector_mtime_ns = None
    if config.mmproj:
        try:
            selected = projector_identity(config.mmproj)
            projector_digest = selected["digest"]
            projector_size_bytes = selected["size_bytes"]
            projector_mtime_ns = str(selected["mtime_ns"])
            projector_verified = True
        except (OSError, RuntimeError, ValueError):
            pass
    return {"backend": config.backend, "host": host, "runtime_name": config.runtime_name,
            "runtime_build": runtime_build, "runtime_version": version,
            "hardware": hardware, "driver": driver,
            "projector_digest": projector_digest,
            "projector_size_bytes": projector_size_bytes,
            "projector_mtime_ns": projector_mtime_ns,
            "projector_verified": projector_verified,
            "verified": bool(local and runtime_build and hardware and driver and projector_verified),
            "sources": {"runtime_build": "executable stat" if config.managed else "runtime API",
                        "hardware": "nvidia-smi" if driver != "CPU" else "platform",
                        "driver": "nvidia-smi" if driver != "CPU" else "CPU"}}


def prepare_result(store, config, measured: dict, plan: dict | None = None, client=None) -> dict:
    """Convert a completed core benchmark into a compact, comparable snapshot.

    Used by both quick test and research. Missing provenance remains missing;
    this function never fills a numeric measurement from a guess.
    """
    config = config if isinstance(config, LaunchConfig) else LaunchConfig.from_dict(config)
    plan = plan or {}
    placement = measured.get("placement_after_warmup") or {}
    info = measured.get("model_info") or {}
    actual = placement.get("context_length") or info.get("context_limit")
    if actual is None and client is not None:
        try:
            placement = client.resident(measured.get("runtime_model_id") or config.model)
            actual = placement.get("context_length")
        except Exception:
            pass
    effective = config.to_dict()
    if actual is not None:
        effective["context"] = actual
    runs = [{k: run.get(k) for k in _RUN_KEYS if k in run} for run in measured.get("runs", [])]
    # A runtime can omit counters on one turn even when it reports drafts on another.
    draft_counts = (item.get("draft_n") for run in runs for item in (run, *(run.get("turns") or [])))
    mtp_verified = not config.mtp or any(type(count) is int and count > 0 for count in draft_counts)
    memory = dict(placement.get("memory") or {k: info.get(k) for k in
                                              ("vram_bytes", "ram_estimate_bytes", "gpu_percent")})
    memory["source"] = info.get("memory_source") or placement.get("memory_source") or "runtime placement"
    memory["offload"] = info.get("offload")
    gpu_summary = list(measured.get("gpu_summary") or [])
    measured_gpu_summary = list(measured.get("measured_gpu_summary") or [])
    peaks = [item.get("peak_vram_bytes") for item in measured_gpu_summary
             if isinstance(item.get("peak_vram_bytes"), (int, float))]
    gpu_peak_bytes = max(peaks) if peaks else None
    environment = environment_snapshot(config, client, measured)
    artifact = _artifact(store, config)
    selected_projector = artifact.get("projector")
    loaded_projector = getattr(client, "projector_identity", None) if client is not None else None
    supplied = plan.get("environment") if isinstance(plan.get("environment"), dict) else {}
    if supplied:
        for key in ("runtime_build", "hardware", "driver"):
            environment[key] = supplied.get(key) or environment[key]
        environment["verified"] = bool(supplied.get("verified") is True and all(
            environment.get(key) for key in ("runtime_build", "hardware", "driver"))
            and (not config.mmproj or environment.get("projector_verified")))
    prompt = measured.get("prompt") or PROMPT
    method = measured.get("method") or "legacy-short-v2"
    requested_runs = measured.get("requested_runs") or len(runs)
    requested_tokens = measured.get("requested_tokens_per_run") or 512
    options = measured.get("options") or {"temperature": 0, "seed": 42}
    warnings = list(measured.get("warnings") or [])
    blocking_reasons = []
    if not artifact.get("identity_verified") or not artifact.get("digest"):
        blocking_reasons.append("Файл модели не был проверен до замера")
    if config.mmproj and (not selected_projector or not selected_projector.get("identity_verified")
                          or loaded_projector != selected_projector):
        blocking_reasons.append("Vision projector identity or active attachment is unverified")
    reported_vision = getattr(client, "vision_available", None) if client is not None else None
    vision_available = reported_vision if type(reported_vision) is bool else None
    if config.mmproj and vision_available is not True:
        blocking_reasons.append("Runtime did not confirm vision input support")
    if measured.get("status") != "completed":
        blocking_reasons.append("Измерение не завершено")
    if len(runs) != requested_runs:
        blocking_reasons.append("Выполнены не все запрошенные прогоны")
    context_verified = effective_context_matches(config, actual)
    if not context_verified:
        blocking_reasons.append("Фактический контекст не подтверждён")
    if not mtp_verified:
        blocking_reasons.append("MTP не подтверждён счётчиками runtime")
    for run in runs:
        if not isinstance(run.get("tokens"), (int, float)) or run["tokens"] < requested_tokens:
            blocking_reasons.append("Один из прогонов завершился до запрошенной длины ответа")
            break
        if (not isinstance(run.get("generation_seconds"), (int, float))
                or not isfinite(run["generation_seconds"]) or run["generation_seconds"] <= 0
                or not isinstance(run.get("tokens_per_second"), (int, float))
                or not isfinite(run["tokens_per_second"]) or run["tokens_per_second"] <= 0):
            blocking_reasons.append("Нет корректных данных о времени генерации")
            break
    before = measured.get("models_before")
    if method == METHOD:
        if measured.get("workload") != workload(requested_runs) or scenario_seconds(measured) is None:
            blocking_reasons.append("Не подтверждены методика или время агентского сценария")
        for run in runs:
            turns = run.get("turns") or []
            if (len(turns) != TURNS or run.get("tokens") != OUTPUT_TOKENS
                    or run.get("prompt_tokens") != TARGET_TOKENS
                    or not isinstance(run.get("scenario_seconds"), (int, float))
                    or not isfinite(run["scenario_seconds"]) or run["scenario_seconds"] <= 0
                    or any(t.get("tokens") != OUTPUT_TOKENS // TURNS or
                           t.get("prompt_tokens") != (i + 1) * TARGET_TOKENS // TURNS
                           for i, t in enumerate(turns))):
                blocking_reasons.append("Выполнен не весь фиксированный агентский сценарий")
                break
    runtime_name = measured.get("runtime_model_id") or measured.get("model") or config.model
    digest = measured.get("digest")
    if isinstance(before, list) and any(
        (item.get("name") or item.get("model")) != runtime_name
        and not (digest and item.get("digest") == digest)
        for item in before if isinstance(item, dict)):
        blocking_reasons.append("Перед замером в памяти были другие модели")
    if any(any(mark in str(warning).casefold() for mark in
               ("в памяти были другие модели", "конкурирующ", "competing activity", "truncat", "усечен"))
           for warning in warnings):
        blocking_reasons.append("Runtime сообщил о конкурирующей нагрузке или усечении")
    signature = hashlib.sha256(json.dumps({"method": method,
        "prompt_digest": hashlib.sha256(prompt.encode()).hexdigest(),
        "runs": requested_runs, "tokens": requested_tokens, "options": options},
        sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return {"model_id": config.model_id or None, "status": measured.get("status", "error"),
            "created_at": measured.get("created_at") or datetime.now(timezone.utc).isoformat(),
            "session_id": measured.get("session_id"),
            "runtime_model_id": measured.get("runtime_model_id") or config.model,
            "config": config.to_dict(), "effective_config": effective,
            "effective_config_verified": context_verified and mtp_verified,
            "context_evidence": {"requested": config.context, "effective": actual,
                                 "verified": context_verified,
                                 "source": info.get("context_source")},
            "artifact": artifact, "environment": environment,
            "vision_available": vision_available,
            "workload": measured.get("workload") if method == METHOD else {"method": method, "signature": signature,
                         "prompt_digest": hashlib.sha256(prompt.encode()).hexdigest(),
                         "runs_requested": requested_runs, "tokens_per_run": requested_tokens,
                         "options": options},
            "scenario_token_digest": measured.get("scenario_token_digest"),
            "runs": runs, "summary": measured.get("summary"), "memory": memory,
            "gpu_summary": gpu_summary, "measured_gpu_summary": measured_gpu_summary,
            "gpu_summary_scope": measured.get("gpu_summary_scope"),
            "gpu_peak_bytes": gpu_peak_bytes,
            "gpu_peak_source": "measured_gpu_summary.peak_vram_bytes (per device)" if peaks else None,
            "model_info": {key: info.get(key) for key in
                           ("quantization", "quantization_source", "model_size_bytes",
                            "model_size_source", "context_limit", "context_source",
                            "offload", "memory_source", "runtime_profile", "mtp_status", "moe_cache")
                           if key in info},
            "warnings": warnings, "blocking_reasons": blocking_reasons,
            "comparison_eligible": not blocking_reasons,
            **({"error": measured["error"]} if measured.get("error") else {})}


def _token_count(client, content: str, timeout: float) -> int | None:
    response = client.request("/tokenize", {"content": content, "with_pieces": False}, timeout=timeout)
    tokens = response.get("tokens") if isinstance(response, dict) else None
    if isinstance(tokens, list):
        return len(tokens)
    count = response.get("n_tokens") if isinstance(response, dict) else None
    return count if type(count) is int and count >= 0 else None


def _long_context_probe(client, model: str, context: int, stop: threading.Event,
                        config: LaunchConfig | None = None) -> dict:
    """Require long input, processing counters, output and a matching runtime context."""
    if getattr(client, "backend", None) != "llama.cpp":
        return {"validated": False, "reason": "Runtime tokenization proof unavailable"}
    reserve = min(128, max(16, context // 32))
    target = context - reserve - max(64, context // 100)
    if target < 256:
        return {"validated": False, "reason": "Context too small for long-input probe"}
    phrase = "Подробное техническое описание процессора, памяти и вычисления. "
    repeats = max(1, target // 15)
    try:
        for _ in range(8):
            if stop.is_set():
                raise InterruptedError("Long-context probe cancelled")
            prompt = phrase * repeats + "\nПродолжите одним техническим предложением."
            count = _token_count(client, prompt, 30)
            if count is None or count <= 0:
                return {"validated": False, "reason": "Tokenizer did not return token count"}
            if int(target * .95) <= count <= context - reserve - 16:
                break
            repeats = max(1, int(repeats * target / count * .98))
        else:
            return {"validated": False, "reason": "Could not size long input safely"}
        if stop.is_set():
            raise InterruptedError("Long-context probe cancelled")
        with without_generation_timeout(client):
            measured = client.generate(model, prompt, reserve, stop)
        reported = measured.get("prompt_tokens")
        processed = measured.get("prompt_processed_tokens")
        cached = measured.get("prompt_cached_tokens")
        output = measured.get("output_tokens")
        draft_n = measured.get("draft_n")
        draft_n_accepted = measured.get("draft_n_accepted")
        actual = client.resident(model).get("context_length")
        accepted = processed + (cached or 0) if type(processed) is int else None
        context_matches = effective_context_matches(config, actual) if config is not None else actual == context
        valid = (context_matches and type(reported) is int and type(accepted) is int
                 and type(output) is int and output >= 8
                 and count <= reported <= context - reserve
                 and accepted >= count and reported + output <= context)
        return {"validated": bool(valid), "requested_context": context,
                "tokenized_input": count, "accepted_tokens": accepted,
                "reported_prompt_tokens": reported, "output_tokens": output,
                "draft_n": draft_n, "draft_n_accepted": draft_n_accepted,
                "observed_context": actual,
                "reason": "Long input accepted without observed truncation" if valid
                          else "Runtime counters did not prove full long input"}
    except InterruptedError:
        raise
    except Exception as exc:
        if stop.is_set():
            raise InterruptedError("Long-context probe cancelled") from exc
        return {"validated": False, "reason": f"Long-context probe unavailable: {exc}"}


def _reusable_results(store, config: LaunchConfig, candidates: list[dict],
                     artifact: dict, environment: dict, runs: int,
                     needs_long: bool = False, results: list[dict] | None = None) -> dict[str, dict]:
    """Select only complete snapshots from the same artifact, environment and workload."""
    if not environment.get("verified") or not artifact.get("identity_verified"):
        return {}
    expected_workload = workload(runs)
    wanted = {item["key"]: item["config"].to_dict() for item in candidates}
    def same_settings(observed: dict, expected: dict, effective: bool = False) -> bool:
        ignored = {"capabilities", "runtime_name"}
        if not expected["mtp"]:
            ignored.add("draft")
        if effective:
            ignored.add("context")
        return all(observed.get(field) == value for field, value in expected.items()
                   if field not in ignored)
    found = {}
    for row in store.results(config.model_id) if results is None else results:
        if row.get("status") != "completed" or row.get("comparison_eligible") is not True \
                or row.get("effective_config_verified") is not True:
            continue
        old_artifact = row.get("artifact") or {}
        if (old_artifact.get("identity_verified") is not True
                or old_artifact.get("digest") != artifact.get("digest")
                or old_artifact.get("projector") != artifact.get("projector")):
            continue
        old_env = row.get("environment") or {}
        if old_env.get("verified") is not True or any(old_env.get(key) != environment.get(key)
                for key in ("backend", "runtime_build", "hardware", "driver",
                            "projector_digest", "projector_size_bytes", "projector_mtime_ns")):
            continue
        if row.get("workload") != expected_workload or scenario_seconds(row) is None:
            continue
        measured_runs = row.get("runs") or []
        if (len(measured_runs) != runs or any(
                not isinstance(run, dict) or not isinstance(run.get("tokens"), (int, float))
                or run["tokens"] != OUTPUT_TOKENS or len(run.get("turns") or []) != TURNS
                for run in measured_runs)):
            continue
        if needs_long:
            proof = row.get("long_context") or {}
            validated = (proof.get("validated") is True
                         and isinstance(proof.get("accepted_tokens"), int))
            unavailable_ollama = (environment.get("backend") == "ollama"
                                  and old_env.get("backend") == "ollama"
                                  and proof.get("validated") is False
                                  and proof.get("reason") == "Runtime tokenization proof unavailable")
            if not (validated or unavailable_ollama):
                continue
        for key, expected in wanted.items():
            requested = row.get("config") or {}
            if key in found or not same_settings(requested, expected):
                continue
            actual = row.get("effective_config") or {}
            if not same_settings(actual, expected, effective=True):
                continue
            if not effective_context_matches(LaunchConfig.from_dict(expected), actual.get("context")):
                continue
            found[key] = row
    return found


def restore_session(lease, initial: dict) -> str | None:
    """Restore after research with a fresh cancellation token; unload on failure."""
    try:
        lease.begin_restoration()
        if initial.get("status") == "ready" and initial.get("config"):
            restored = lease.start(LaunchConfig.from_dict(initial["config"]))
            if restored.get("status") != "ready":
                raise RuntimeError("Original session was not restored")
        else:
            lease.unload()
    except Exception as exc:
        error = str(exc)
        try:
            lease.unload()
        except Exception as cleanup_exc:
            error += f"; cleanup: {cleanup_exc}"
        return error
    return None


def run_research(session, store, config, plan: dict, emit=None,
                 cancel: threading.Event | None = None) -> dict:
    """Run a bounded baseline, feature, context and optional KV sequence."""
    if plan.get("mode") == "adaptive":
        from .adaptive import run_adaptive
        return run_adaptive(session, store, config, plan, emit, cancel)
    if plan.get("scope") == "experiment":
        from .experiment import run_experiment
        return run_experiment(session, store, config, plan, emit, cancel)
    config = config if isinstance(config, LaunchConfig) else LaunchConfig.from_dict(config)
    plan = dict(plan)
    plan.pop("budget_minutes", None)  # Old stopped jobs resume without their time limit.
    plan.setdefault("skip_existing", True)
    plan["benchmark_method"] = METHOD
    contexts, runs, target = _validate_plan(config, plan)
    if config.context not in contexts:
        config = replace(config, context=min(contexts))
    _emit(emit, "progress", {"message": "Проверка файла модели перед исследованием…"})
    config = verify_benchmark_model(store, config, cancel)
    verified_artifact = _artifact(store, config)
    plan.update(identity_verified=verified_artifact["identity_verified"], artifact_digest=verified_artifact["digest"])
    plan["contexts"] = contexts
    plan["target_context"] = target
    candidates = plan_candidates(config, plan)
    resume_id = plan.pop("resume_job_id", None)
    initial = session.snapshot
    if resume_id:
        job = next((j for j in store.research_jobs() if j["id"] == resume_id), None)
        if job is None:
            raise KeyError(resume_id)
        if job["status"] == "completed":
            raise ValueError("Completed research cannot be resumed")
        saved_plan = job["plan"]
        if saved_plan.get("benchmark_method") != METHOD:
            raise ValueError("Методика исследования изменилась; создайте новый план. Старые результаты сохранены.")
        if saved_plan.get("base_config") != config.to_dict():
            raise ValueError("Research config changed; start a new job")
        original_artifact = saved_plan.get("artifact") or {}
        current_artifact = _artifact(store, config)
        if not (original_artifact.get("identity_verified") and current_artifact.get("identity_verified")
                and original_artifact.get("digest") == current_artifact.get("digest")
                and original_artifact.get("projector") == current_artifact.get("projector")):
            raise ValueError("Artifact identity changed or is unverified; cannot reuse steps")
        old_env = saved_plan.get("baseline_environment") or {}
        new_env = environment_snapshot(config, session.client)
        if not (old_env.get("verified") and new_env.get("verified") and all(
                old_env.get(k) == new_env.get(k) for k in
                ("backend", "runtime_build", "hardware", "driver", "projector_digest"))):
            raise ValueError("Runtime or hardware changed; start a new research job")
        plan = {**saved_plan, **plan}
        plan.pop("budget_minutes", None)
        candidates = plan_candidates(config, plan)
        job = store.update_research(job["id"], {"status": "running", "stop_reason": None,
                                                   "restore_error": None, "error": None, "plan": plan})
    else:
        baseline_env = environment_snapshot(config, session.client)
        job = store.create_research({**plan, "base_config": config.to_dict(),
                                     "artifact": _artifact(store, config),
                                     "baseline_environment": baseline_env,
                                     "initial_session": initial,
                                     "candidate_keys": [c["key"] for c in candidates]})
        job = store.update_research(job["id"], {"status": "running", "completed_steps": []})
    stop_watch = threading.Event()
    end_reason = None
    restore_error = None
    completed = {step.get("key"): step for step in job["completed_steps"]
                 if step.get("key") and step.get("status") == "completed"}
    speed_candidates = [step for step in completed.values() if step.get("stage") in ("baseline", "acceleration")
                        and step.get("comparison_eligible") and step.get("effective_config_verified")
                        and isinstance(step.get("scenario_seconds"), (int, float))]
    long_proofs = {step.get("proof_key"): step.get("long_context") for step in completed.values()
                   if step.get("proof_key") and (step.get("long_context") or {}).get("validated") is True}
    attempted_keys: set[str] = set()
    try:
      with session.research_operation() as lease:
        def watch_cancel():
            nonlocal end_reason
            while not stop_watch.is_set():
                if cancel is not None and cancel.is_set():
                    end_reason = "cancelled"
                    session.cancel()
                    return
                stop_watch.wait(.05)
        watcher = threading.Thread(target=watch_cancel, daemon=True)
        watcher.start()
        try:
            _emit(emit, "research_started", {"job_id": job["id"], "total": len(candidates),
                                                "scope": plan.get("scope", "full"),
                                                "resumed": bool(resume_id)})
            index = 0
            while index < len(candidates):
                descriptor = candidates[index]
                index += 1
                key, stage = descriptor["key"], descriptor["stage"]
                if key in completed:
                    continue
                if (cancel is not None and cancel.is_set()) or lease.cancel_event.is_set():
                    end_reason = end_reason or "cancelled"
                    break
                candidate = descriptor["config"]
                if stage in ("context", "kv") and speed_candidates:
                    fastest = min(speed_candidates, key=lambda item: item["scenario_seconds"])
                    prior = LaunchConfig.from_dict(fastest["config"])
                    candidate = replace(candidate, mtp=prior.mtp, draft=prior.draft)
                needs_long = (plan.get("scope") != "mtp" and
                              (stage in ("context", "kv") or (stage == "baseline" and
                               not any(c["stage"] == "context" for c in candidates))))
                reusable = (_reusable_results(store, config, [{**descriptor, "config": candidate}],
                                              job["plan"]["artifact"],
                                              job["plan"]["baseline_environment"], runs,
                                              needs_long=needs_long)
                            if plan.get("skip_existing", True) else {})
                if key in reusable:
                    saved = reusable[key]
                    _emit(emit, "research_progress", {"job_id": job["id"], "index": index,
                                                      "total": len(candidates), "context": candidate.context,
                                                      "stage": stage, "reused": True})
                    step = {"key": key, "stage": stage, "context": candidate.context,
                            "config": candidate.to_dict(), "result_id": saved["id"],
                            "status": "completed", "reused": True,
                            "scenario_seconds": scenario_seconds(saved),
                            "comparison_eligible": True, "effective_config_verified": True,
                            "proof_key": json.dumps(candidate.to_dict(), sort_keys=True),
                            "long_context": saved.get("long_context") or {"validated": False,
                                "reason": "Long input was not verified for this setting"}}
                    job = store.update_research(job["id"],
                                                {"completed_steps": job["completed_steps"] + [step]})
                    completed[key] = step
                    if (step["long_context"] or {}).get("validated") is True:
                        long_proofs[step["proof_key"]] = step["long_context"]
                    if stage in ("baseline", "acceleration") and isinstance(step["scenario_seconds"], (int, float)):
                        speed_candidates.append(step)
                    _emit(emit, "research_result", {"job_id": job["id"], "result": saved,
                                                       "reused": True})
                    continue
                if len(attempted_keys) >= plan.get("max_configs", 12):
                    end_reason = "configuration_limit"
                    break
                attempted_keys.add(key)
                _emit(emit, "research_progress", {"job_id": job["id"], "index": index,
                                                    "total": len(candidates), "context": candidate.context,
                                                    "stage": stage, "reused": False})
                try:
                    started = lease.start(candidate)
                    if started.get("status") != "ready":
                        if (stage == "kv" or plan.get("scope") == "mtp") and not lease.cancel_event.is_set():
                            raise RuntimeError(started.get("error") or "Runtime не запустил конфигурацию")
                        end_reason = "cancelled" if lease.cancel_event.is_set() else "start_failed"
                        break
                    proof_key = json.dumps(candidate.to_dict(), sort_keys=True)
                    if needs_long and proof_key in long_proofs:
                        long_context = long_proofs[proof_key]
                    elif needs_long and not lease.cancel_event.is_set():
                        long_context = _long_context_probe(lease.client, lease.model_id,
                                                           candidate.context, lease.cancel_event, config=candidate)
                        if long_context.get("validated") is True:
                            long_proofs[proof_key] = long_context
                    else:
                        long_context = {"validated": False, "reason":
                                        "Long input was not verified for this MTP setting" if plan.get("scope") == "mtp"
                                        else "Long input is tested on context candidates"}
                    measured = lease.benchmark(runs=runs)
                    if measured is None:
                        raise RuntimeError("Benchmark returned no result")
                    result = prepare_result(store, candidate, measured, plan, lease.client)
                    result.update(research_id=job["id"], long_context=long_context)
                    saved = store.save_result(result)
                    duration = scenario_seconds(saved)
                    step = {"key": key, "stage": stage, "context": candidate.context,
                            "config": candidate.to_dict(), "result_id": saved["id"],
                            "status": saved["status"], "scenario_seconds": duration,
                            "comparison_eligible": saved["comparison_eligible"],
                            "effective_config_verified": saved["effective_config_verified"],
                            "proof_key": proof_key, "long_context": long_context}
                    steps = job["completed_steps"] + [step]
                    job = store.update_research(job["id"], {"completed_steps": steps})
                    _emit(emit, "research_result", {"job_id": job["id"], "result": saved})
                    if saved["status"] == "completed":
                        completed[key] = step
                        if stage in ("baseline", "acceleration") and step["comparison_eligible"] \
                                and step["effective_config_verified"]:
                            speed_candidates.append(step)
                    if saved["status"] != "completed":
                        if lease.cancel_event.is_set():
                            end_reason = end_reason or "cancelled"
                            break
                        if stage == "kv" or plan.get("scope") == "mtp":
                            continue  # One unsupported variant must not hide the others.
                        if "memory" in str(saved.get("error", "")).lower() or "oom" in str(saved.get("error", "")).lower():
                            plan["fit_failure"] = True
                            job = store.update_research(job["id"], {"plan": {**job["plan"], "fit_failure": True}})
                            fresh = plan_candidates(config, plan)
                            candidates = candidates[:index] + [c for c in fresh if c["key"] not in attempted_keys]
                            candidates = candidates[:plan.get("max_configs", 12)]
                            if index >= len(candidates):
                                end_reason = "fit_failure"
                                break
                            continue
                        end_reason = "measurement_failed"
                        break
                except InterruptedError:
                    end_reason = end_reason or "cancelled"
                    break
                except Exception as exc:
                    if (stage == "kv" or plan.get("scope") == "mtp") and not lease.cancel_event.is_set():
                        failed = prepare_result(store, candidate, {"status": "error", "error": str(exc)}, plan)
                        failed.update(research_id=job["id"], long_context={"validated": False, "reason": str(exc)})
                        saved = store.save_result(failed)
                        step = {"key": key, "stage": stage, "context": candidate.context,
                                "config": candidate.to_dict(), "result_id": saved["id"], "status": "error",
                                "error": str(exc), "comparison_eligible": False, "effective_config_verified": False}
                        job = store.update_research(job["id"], {"completed_steps": job["completed_steps"] + [step]})
                        _emit(emit, "research_result", {"job_id": job["id"], "result": saved})
                        continue
                    if not lease.cancel_event.is_set() and any(s in str(exc).lower() for s in ("memory", "oom")):
                        plan["fit_failure"] = True
                        job = store.update_research(job["id"], {"plan": {**job["plan"], "fit_failure": True},
                                                                "error": str(exc)})
                        fresh = plan_candidates(config, plan)
                        candidates = candidates[:index] + [c for c in fresh if c["key"] not in attempted_keys]
                        candidates = candidates[:plan.get("max_configs", 12)]
                        if index >= len(candidates):
                            end_reason = "fit_failure"
                            break
                        continue
                    end_reason = "cancelled" if lease.cancel_event.is_set() else "error"
                    job = store.update_research(job["id"], {"error": str(exc)})
                    break
        finally:
            stop_watch.set()
            watcher.join(timeout=1)
            # Restoration is a distinct phase after a cancelled request. The
            # session owner replaces its cancellation token under the lease.
            _emit(emit, "research_restoring", {"job_id": job["id"]})
            restore_error = restore_session(lease, initial)
    except Exception as exc:
        job = store.update_research(job["id"], {"status": "stopped",
                                                "stop_reason": "lease_or_storage_error", "error": str(exc)})
        raise
    status = "completed" if end_reason is None else ("cancelled" if end_reason == "cancelled" else "stopped")
    job = store.update_research(job["id"], {"status": status, "stop_reason": end_reason,
                                                "restore_error": restore_error})
    _emit(emit, "research_finished", job)
    return job


def resume_research(session, store, job_id: str, emit=None,
                    cancel: threading.Event | None = None) -> dict:
    """Explicitly retry incomplete steps of a compatible interrupted job."""
    job = next((row for row in store.research_jobs() if row["id"] == job_id), None)
    if job is None:
        raise KeyError(job_id)
    if job["status"] not in ("interrupted", "cancelled", "stopped", "failed"):
        raise ValueError("Only an interrupted or stopped research job can be resumed")
    plan = dict(job["plan"])
    if "base_config" not in plan:
        raise ValueError("This research has no resumable configuration snapshot")
    plan["resume_job_id"] = job_id
    return run_research(session, store, LaunchConfig.from_dict(plan["base_config"]),
                        plan, emit, cancel)
