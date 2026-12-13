"""Adaptive research within the same exclusive session lease as manual experiments."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from math import ceil, isfinite
import re
from statistics import median
import threading
import time

import json

from engine import Telemetry
from model_studio.configuration import LaunchConfig, effective_context_matches
from .adaptive_workload import (
    DOCUMENT_METHOD, FIRST_USEFUL_SECONDS, LEGACY_LONG_TOOL_METHOD, LONG_PROTOCOL, LONG_TOOL_METHOD, MAX_OUTPUT, METHOD,
    OPENCODE_METHOD, PRACTICAL_INPUTS, TURN_SECONDS, InteractiveTimeout, measure, measure_tool_context,
)
from .agent import scenario_seconds
from .moe_cache import expert_cache_mib, expert_cache_observed, expert_cache_variant, with_expert_cache_mib
from .research import (_artifact, _emit, environment_snapshot, prepare_result,
                       restore_session, verify_benchmark_model)

K = 1024
CEILING = 256 * K
MIN_DOCUMENT = 2 * K
CAPACITY_RESOLUTION = 16 * K
CAPACITY_BISECTIONS = 3
LONG_PROBE_LIMIT = len(PRACTICAL_INPUTS)
STARTUP_SECONDS = 120
SPEED_MARGIN = .075
OPENCODE_ABSOLUTE_MARGIN = 2
OPENCODE_MARGIN = .15
WINDOW_POLICY = "opencode_history_boundary_v1"
BASELINES = {"chat": 8 * K, "opencode": 32 * K, "documents": 16 * K}
STAGES = {
    "baseline": ("Базовый замер", "Проверка выбранной цели на начальной конфигурации"),
    "moe_cache": ("Кэш экспертов MoE", "Проверка влияния кэша экспертов на время задачи и доступное окно"),
    "acceleration": ("Ускорение", "Сравнение MTP и базовой конфигурации на одинаковом сценарии"),
    "kv": ("Память KV", "Проверка качества и времени с другим форматом KV"),
    "context": ("Выделенное окно", "Проверка запуска с большим окном и обычного короткого сценария"),
    "confirmation": ("Подтверждение", "Повтор двух близких результатов для проверки устойчивости"),
    "placement": ("Размещение слоёв", "Проверка частичной выгрузки слоёв в RAM после ошибки памяти"),
    "long_input": ("Практическая история OpenCode", "Проверка извлечения фактов из инструментальной истории с лимитом ожидания ответа"),
}
STOP_TEXT = {
    "budget": "Исчерпан бюджет измерений",
    "budget_forecast": "По предыдущему замеру следующий шаг не укладывается в оставшийся бюджет",
    "cancelled": "Автоподбор остановлен пользователем",
    "configuration_limit": "Достигнут предел числа проверок",
    "no_verified_result": "Ни одна конфигурация не прошла проверку цели и фактических настроек",
    "unsupported_runtime": "Проверка полного входа для документов требует llama.cpp",
    "error": "Автоподбор прерван из-за ошибки",
}


def _integer(plan, key, default, low, high):
    value = plan.get(key, default)
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{key}: допустимы целые числа от {low} до {high}")
    return value


def _expansion_sizes(context, ceiling):
    while context < ceiling:
        context = min(ceiling, context * 2)
        yield context


def _positive_seconds(value):
    return value if type(value) in (float, int) and isfinite(value) and value > 0 else None


def _timing_history(rows, config, goal, runs):
    expected = DOCUMENT_METHOD if goal == "documents" else OPENCODE_METHOD if goal == "opencode" else f"{METHOD}:{goal}"
    samples = []
    for row in rows[:30]:
        prior = row.get("config") or {}
        workload = row.get("workload") or {}
        if (workload.get("method") != expected or workload.get("runs_requested") != runs
                or row.get("comparison_eligible") is not True
                or any(prior.get(key) != getattr(config, key)
                       for key in ("backend", "host", "executable", "managed", "gpu_layers"))):
            continue
        context = prior.get("context")
        duration = _positive_seconds(row.get("adaptive_elapsed_seconds"))
        scenario = scenario_seconds(row)
        if type(context) is int and context > 0 and (duration or scenario):
            samples.append((context, duration or (15 + scenario)))
    return samples


def _long_timing_history(rows, config):
    samples = []
    for row in rows:
        prior = row.get("config") or {}
        proof = row.get("long_context") or {}
        accepted = proof.get("accepted_tokens")
        duration = scenario_seconds(row)
        if ((row.get("workload") or {}).get("method") in (LONG_TOOL_METHOD, LEGACY_LONG_TOOL_METHOD)
                and proof.get("input_verified") is True
                and type(accepted) is int and accepted > 0 and duration
                and all(prior.get(key) == getattr(config, key)
                        for key in ("backend", "host", "executable", "managed", "gpu_layers"))):
            samples.append((accepted, duration))
    return samples


def _extrapolate_long(samples, context):
    if not samples:
        return None
    nearest, duration = min(samples, key=lambda pair: abs(context - pair[0]))
    ratio = context / nearest
    return duration * ratio ** (1.15 if ratio > 1 else .85)


def _remaining_estimate(goal, runs, baseline, ceiling, stages, samples, *,
                        source=None, budget=None, limit=None, stage="baseline",
                        candidate_context=None, completed=None, reused=False,
                        long_seconds=None, long_reused=False, reusable_sizes=(),
                        long_attempt_count=0, final_mtp_pending=True, anchored=False, windows_complete=False):
    """Estimate the planned path plus optional branches, not a completion deadline."""
    completed = completed or {}
    context = candidate_context or baseline
    next_contexts = list(_expansion_sizes(context, ceiling)) if "context" in stages and not windows_complete else []
    phase_order = ("baseline", "moe_cache", "acceleration", "kv", "placement", "context", "confirmation", "long_input")
    cursor = phase_order.index(stage)
    required = [(stage, context)] if not reused and stage != "long_input" else []
    optional = []
    for later, count in (("moe_cache", 1), ("acceleration", 0 if anchored else 3), ("confirmation", 2)):
        if later in stages and phase_order.index(later) >= cursor:
            remaining = count - completed.get(later, 0) - int(stage == later)
            optional += [(later, context)] * max(0, remaining)
    if anchored and not windows_complete and cursor <= phase_order.index("context"):
        optional.extend([("context", context), ("context", context)])
    if (goal == "opencode" and "acceleration" in stages and final_mtp_pending
            and cursor <= phase_order.index("context")):
        optional.append(("acceleration", context))
    upcoming = [size for size in next_contexts if size not in reusable_sizes]
    if cursor <= phase_order.index("context"):
        # Estimate a normal traversal. Allocation failures and bisection need separate live estimates.
        if upcoming:
            required.append(("context", upcoming[0]))
            optional.extend(("context", size) for size in upcoming[1:])
    if limit is not None:
        required = required[:max(0, limit)]
        optional = optional[:max(0, limit - len(required))]

    def range_for(size):
        if samples:
            measured_context, elapsed = min(samples, key=lambda pair: abs(size - pair[0]))
            scale = size / measured_context if goal == "documents" else 1
            base = elapsed * max(.5, scale)
            spread = max(1, scale) if goal == "documents" else 1
            return .55 * base, base * (2 if spread <= 2 else 3)
        if goal == "documents":
            scale = max(.25, size / (16 * K))
            return (10 + 5 * runs) * scale, (60 + 60 * runs) * scale
        return 10 + 3 * runs, 25 + 25 * runs

    low = sum(range_for(size)[0] for _, size in required)
    high = sum(range_for(size)[1] for _, size in required + optional)
    if "long_input" in stages and not long_reused:
        low += min(30, max(5, .5 * long_seconds)) if long_seconds is not None else 10
        probes_left = max(0, LONG_PROBE_LIMIT - long_attempt_count)
        high += probes_left * (TURN_SECONDS + 15)
        if probes_left:
            high += min(STARTUP_SECONDS, range_for(context)[1])
    # Report in coarse increments so changes under a few seconds don't imply precision.
    unit = 5 if high < 120 else 30 if high < 1800 else 300
    low = int(low // unit) * unit
    high = ceil(high / unit) * unit
    if budget is not None:
        remaining = max(0, ceil(budget))
        low, high = min(low, remaining), min(high, remaining)
    explanation = source or "Приблизительно по этапам плана, без замера этой конфигурации"
    if optional:
        explanation += ". Диапазон для обычного прохода без повторов после ошибок"
    if "long_input" in stages:
        explanation += ". История проверяется запросами 4–16K, независимо от размера выделенного окна"
    elif goal == "documents":
        explanation += ". Время длинного ввода может существенно отличаться"
    return {"estimate_min_seconds": low, "estimate_max_seconds": high, "estimate_source": explanation}


def preview_adaptive(store, config, plan, *, inspect_history=True):
    config = config if isinstance(config, LaunchConfig) else LaunchConfig.from_dict(config)
    goal = plan.get("goal", "chat")
    if goal not in BASELINES:
        raise ValueError("Неизвестная цель автоподбора")
    model = next((row for row in store.models() if row["id"] == config.model_id), {})
    catalog_limit = model.get("context_limit")
    declared = plan.get("model_context_limit")
    known_limit = catalog_limit if type(catalog_limit) is int and catalog_limit > 0 else None
    fixed = config.backend == "llama.cpp" and not config.managed
    default_limit = config.context if fixed else known_limit or declared or CEILING
    explicit_limit = _integer(plan, "max_context", default_limit, 1, 2_147_483_647)
    limit_source = ("метаданные модели" if "max_context" not in plan and (known_limit or declared)
                    else "запрошенный предел" if "max_context" in plan else "предел поиска")
    if declared is not None:
        declared = _integer(plan, "model_context_limit", None, 1, 2_147_483_647)
    limits = [(explicit_limit, limit_source)]
    if type(catalog_limit) is int and catalog_limit > 0:
        limits.append((catalog_limit, "метаданные модели"))
    if declared:
        limits.append((declared, "указанный предел модели"))
    if explicit_limit > CEILING and not declared and not known_limit and config.managed:
        limits.append((CEILING, "для большего контекста нужны метаданные модели"))
    if config.backend == "llama.cpp" and not config.managed:
        limits.append((config.context, "контекст внешнего сервера"))
    ceiling, ceiling_source = min(limits, key=lambda pair: pair[0])
    if fixed and ceiling < config.context:
        raise ValueError("Уменьшите контекст на внешнем сервере или измените предел автоподбора")
    baseline = config.context if fixed else min(BASELINES[goal], ceiling)
    supported = goal != "documents" or (config.backend == "llama.cpp" and baseline >= MIN_DOCUMENT)
    if goal == "documents" and config.backend == "llama.cpp" and baseline < MIN_DOCUMENT:
        raise ValueError("Для проверки документов нужен контекст от 2048 токенов")
    managed = config.backend == "llama.cpp" and config.managed
    stage_keys = (["baseline"] + (["moe_cache"] if managed and expert_cache_mib(config.extra_args) is not None else [])
                  + (["acceleration"] if managed and "mtp" in config.capabilities else [])
                  + (["kv"] if managed and "kv-cache" in config.capabilities else [])
                  + (["placement"] if managed and config.gpu_layers > 0 else [])
                  + (["context"] if goal != "chat" and baseline < ceiling else [])
                  + (["confirmation"] if goal != "documents" else [])
                  + (["long_input"] if goal == "opencode" and config.backend == "llama.cpp" else []))
    budget = (_integer(plan, "budget_seconds", None, 1, 86400)
              if plan.get("budget_seconds") is not None else None)
    runs = _integer(plan, "runs", 1, 1, 5)
    max_configs = (_integer(plan, "max_configs", None, 1, 32)
                   if plan.get("max_configs") is not None else None)
    reuse = plan.get("skip_existing", True)
    if type(reuse) is not bool:
        raise ValueError("skip_existing must be boolean")
    past = store.results(config.model_id, limit=120) if supported and config.model_id else []
    samples = _timing_history(past, config, goal, runs)
    long_samples = _long_timing_history(past[:100], config) if "long_input" in stage_keys else []
    long_seconds = _extrapolate_long(long_samples, PRACTICAL_INPUTS[0])
    source = ("По сохранённым замерам длинного ввода этой модели и этапам плана" if long_samples else
              "По сохранённым замерам этой модели и этапам плана" if samples else None)
    window = _default_window_plan(goal, baseline)
    reusable = []
    if inspect_history and reuse and any(row.get("adaptive_goal") == goal and _winner_eligible(row) for row in past):
        artifact, env = _artifact(store, config), environment_snapshot(config)
        candidate = config
        if goal == "opencode" and "context" in stage_keys:
            window, _, candidate = _history_window_plan(config, baseline, ceiling, past, runs, artifact, env)
        sizes = {baseline}
        if "context" in stage_keys:
            sizes.update(_expansion_sizes(baseline, ceiling))
            if window["window_anchor_context"]:
                sizes.update((window["window_anchor_context"], window["window_first_context"]))
        reusable = [size for size in sorted(sizes)
                    if _reuse(past, replace(candidate, context=size), goal, runs, artifact, env)]
    estimate_context = window["window_first_context"] or baseline
    estimate_ceiling = window["window_slow_bound_context"] or ceiling
    forecast = (_remaining_estimate(goal, runs, estimate_context, estimate_ceiling, stage_keys, samples, source=source,
                 budget=budget, limit=max_configs, long_seconds=long_seconds,
                 reused=estimate_context in reusable, reusable_sizes=reusable,
                 anchored=window["window_source"] == "history") if supported else
                {"estimate_min_seconds": None, "estimate_max_seconds": None, "estimate_source": None})
    displayed_stages = (["context", *(stage for stage in stage_keys if stage not in ("baseline", "context"))]
                        if window["window_source"] == "history" else stage_keys)
    if goal == "opencode" and fixed:
        window["window_reason"] = "Окно задаёт внешний сервер. Проверяем его на сценарии OpenCode"
    return {"goal": goal, "budget_seconds": budget, "runs": runs, "supported": supported, **window,
            "max_configs": max_configs, "reusable_contexts": reusable, **forecast,
            "max_context": ceiling, "model_context_limit": known_limit or declared, "baseline_context": baseline,
            "history_probe_targets": list(PRACTICAL_INPUTS) if "long_input" in stage_keys else [],
            "first_useful_limit_seconds": FIRST_USEFUL_SECONDS if goal == "opencode" else None,
            "stages": [{"stage": key, "title": STAGES[key][0], "reason": STAGES[key][1]} for key in displayed_stages],
            "reason": f"Предел {ceiling:,} токенов ({ceiling_source})".replace(",", " "),
            "supported_reason": None if supported else STOP_TEXT["unsupported_runtime"]}


def _same_environment(row, current):
    keys = ("backend", "host", "runtime_build", "hardware", "driver",
            "projector_digest", "projector_size_bytes", "projector_mtime_ns")
    return (row.get("verified") is True and current.get("verified") is True
            and all(row.get(key) == current.get(key) for key in keys))


def _settings(config):
    return {key: value for key, value in config.items()
            if key not in {"capabilities", "runtime_name"} and (key != "draft" or config.get("mtp"))}


def _winner_eligible(row):
    return (row.get("status") == "completed" and row.get("comparison_eligible") is True
            and row.get("effective_config_verified") is True
            and (row.get("environment") or {}).get("verified") is True
            and (row.get("goal_evidence") or {}).get("validated") is True
            and scenario_seconds(row) is not None)


def _reuse(rows, candidate, goal, runs, artifact, env):
    desired = _settings(candidate.to_dict())
    for row in rows:
        workload = row.get("workload") or {}
        evidence = row.get("goal_evidence") or {}
        if (_winner_eligible(row) and row.get("adaptive_goal") == goal
                and workload.get("method") == (DOCUMENT_METHOD if goal == "documents" else OPENCODE_METHOD if goal == "opencode" else f"{METHOD}:{goal}")
                and workload.get("runs_requested") == runs
                and evidence.get("method") == METHOD and len(evidence.get("checks") or []) == runs
                and all(check.get("validated") is True for check in evidence["checks"])
                and row.get("artifact") == artifact and _same_environment(row.get("environment") or {}, env)
                and _settings(row.get("config") or {}) == desired
                and all((row.get("effective_config") or {}).get(key) == value
                        for key, value in desired.items() if key != "context")
                and effective_context_matches(candidate, (row.get("effective_config") or {}).get("context"))):
            return row
    return None


def _opencode_time_tied(left, right, margin=SPEED_MARGIN):
    """Treat 6 s and 8 s as equivalent for interactive whole-task choices."""
    return abs(left - right) <= max(OPENCODE_ABSOLUTE_MARGIN, min(left, right) * margin)


def _materially_faster(candidate, reference, goal):
    if goal == "opencode":
        return candidate < reference and not _opencode_time_tied(candidate, reference)
    return candidate < reference * (1 - SPEED_MARGIN)


def _default_window_plan(goal, baseline):
    return {"window_policy": WINDOW_POLICY if goal == "opencode" else None,
            "window_source": "default", "window_anchor_context": None,
            "window_first_context": baseline, "window_slow_bound_context": None,
            "window_reason": "Совпадающих замеров для выбора границы нет. Начинаем с базового окна"
            if goal == "opencode" else None}


def _historical_window_candidate(config, row):
    saved = row.get("config") or {}
    size = saved.get("context")
    if type(size) is not int or size <= 0:
        return None
    axes = {"context"}
    expected, observed = _settings(config.to_dict()), _settings(saved)
    if config.managed and config.backend == "llama.cpp":
        axes.add("gpu_layers")
        if "kv-cache" in config.capabilities:
            axes.add("kv_type")
        if "mtp" in config.capabilities:
            axes.update(("mtp", "draft"))
        if observed.get("extra_args") != expected.get("extra_args"):
            args = saved.get("extra_args") or ()
            original = expert_cache_mib(config.extra_args)
            if (original is not None and with_expert_cache_mib(args, original) == config.extra_args
                    and expert_cache_observed(args, (row.get("model_info") or {}).get("moe_cache"))):
                axes.add("extra_args")
    if ({key: value for key, value in expected.items() if key not in axes}
            != {key: value for key, value in observed.items() if key not in axes}):
        return None
    values = {key: saved[key] for key in axes if key in saved}
    try:
        return replace(config, **values)
    except (TypeError, ValueError):
        return None


def _history_window_plan(config, baseline, ceiling, past, runs, artifact, env):
    default = _default_window_plan("opencode", baseline)
    if not artifact.get("identity_verified") or not env.get("verified"):
        return default, {}, config
    pools = {}
    for row in past:
        if (row.get("adaptive_goal") != "opencode" or row.get("artifact") != artifact
                or not _same_environment(row.get("environment") or {}, env)):
            continue
        candidate = _historical_window_candidate(config, row)
        if candidate is None or not baseline <= candidate.context <= ceiling:
            continue
        settings = _settings(candidate.to_dict())
        key = json.dumps({k: v for k, v in settings.items() if k != "context"}, sort_keys=True)
        representative, grouped, timeouts = pools.setdefault(key, (candidate, {}, set()))
        if _reuse([row], candidate, "opencode", runs, artifact, env):
            grouped.setdefault(candidate.context, []).append(row)
        elif row.get("adaptive_interactive_timeout") and _observed_window(row):
            timeouts.add(candidate.context)

    routes = []
    for candidate, grouped, timeouts in pools.values():
        durations = {}
        for size, trials in grouped.items():
            first = trials[0]
            series = first.get("research_id")
            durations[size] = (median(scenario_seconds(row) for row in trials if row.get("research_id") == series)
                               if series else scenario_seconds(first))
        if not durations or (max(durations) == baseline and ceiling > baseline):
            continue
        fastest = min(durations.values())
        anchor = max(size for size, seconds in durations.items() if _opencode_time_tied(seconds, fastest))
        slower = {size for size, seconds in durations.items() if seconds > fastest and not _opencode_time_tied(seconds, fastest, OPENCODE_MARGIN)}
        bound = min((size for size in (slower | (timeouts - durations.keys())) if size > anchor), default=None)
        routes.append((candidate, durations, fastest, anchor, bound))
    if not routes:
        return default, {}, config
    fastest = min(route[2] for route in routes)
    candidate, durations, _, anchor, bound = max(
        (route for route in routes if _opencode_time_tied(route[2], fastest)),
        key=lambda route: (route[3], -route[2], len(route[1])),
    )
    first = min(ceiling, 2 * anchor, bound if bound is not None else ceiling)
    return ({**default, "window_source": "history", "window_anchor_context": anchor, "window_first_context": first,
             "window_slow_bound_context": bound,
             "window_reason": (f"По совпадающим замерам окно {anchor:,} токенов близко к лучшему времени. "
                               f"Начинаем проверку с {first:,} токенов.").replace(",", " ")}, durations, candidate)


def matching_tool_context(row, evidence_rows, *, legacy=False):
    """Match independent evidence for the exact setup and this probe protocol."""
    matches = []
    for evidence in evidence_rows:
        proof = evidence.get("long_context") or {}
        artifact = evidence.get("artifact") or {}
        expected = row.get("artifact") or {}
        if ((evidence.get("workload") or {}).get("method") == (LEGACY_LONG_TOOL_METHOD if legacy else LONG_TOOL_METHOD)
                and evidence.get("adaptive_goal") == "opencode"
                and evidence.get("comparison_eligible") is True
                and evidence.get("effective_config_verified") is True
                and evidence.get("status") == "completed" and proof.get("validated") is True
                and proof.get("prompt_protocol") == LONG_PROTOCOL
                and type(proof.get("accepted_tokens")) is int
                and (legacy or (type(proof.get("requested_input_tokens")) is int
                                and 0 < proof["accepted_tokens"] <= proof["requested_input_tokens"] <= PRACTICAL_INPUTS[-1]
                                and proof.get("first_useful_limit_seconds") == FIRST_USEFUL_SECONDS
                                and type(proof.get("first_useful_seconds")) in (float, int)
                                and 0 <= proof["first_useful_seconds"] <= FIRST_USEFUL_SECONDS))
                and artifact.get("identity_verified") is True and artifact.get("digest")
                and artifact == expected
                and _same_environment(evidence.get("environment") or {}, row.get("environment") or {})
                and _settings(evidence.get("config") or {}) == _settings(row.get("config") or {})
                and (evidence.get("effective_config") or {}).get("context") ==
                (row.get("effective_config") or {}).get("context")):
            matches.append(evidence)
    return max(matches, key=lambda evidence: evidence["long_context"]["accepted_tokens"], default=None)


def _matching_failed_tool_context(row, evidence_rows, target):
    """Reuse a conclusive, visibly answered extraction failure with the fixed parser."""
    for evidence in evidence_rows:
        proof = evidence.get("long_context") or {}
        if ((evidence.get("workload") or {}).get("method") == LONG_TOOL_METHOD
                and evidence.get("status") == "completed" and evidence.get("effective_config_verified") is True
                and proof.get("answer_parser_version") == 2 and proof.get("final_answer_seen") is True
                and proof.get("validated") is False and proof.get("extraction_verified") is False
                and proof.get("input_verified") is True and proof.get("requested_input_tokens") == target
                and proof.get("prompt_protocol") == LONG_PROTOCOL
                and type(proof.get("first_useful_seconds")) in (float, int)
                and 0 <= proof["first_useful_seconds"] <= FIRST_USEFUL_SECONDS
                and evidence.get("blocking_reasons") == [proof.get("reason")]
                and row.get("artifact") == evidence.get("artifact")
                and _same_environment(row.get("environment") or {}, evidence.get("environment") or {})
                and _settings(row.get("config") or {}) == _settings(evidence.get("config") or {})
                and _observed_window(row) == _observed_window(evidence)):
            return evidence
    return None


def _tested_input(row):
    counts = [turn["prompt_tokens"] for run in row.get("runs", []) for turn in run.get("turns", [])
              if type(turn.get("prompt_tokens")) is int and turn["prompt_tokens"] > 0]
    return max(counts, default=None)


def describe_adaptive_result(job, rows):
    """Project this job's saved evidence without re-running or rewriting any measurements."""
    by_id = {row["id"]: row for row in rows}
    winner = by_id.get(job.get("winner_result_id"))
    if not winner:
        return {}
    settings = _settings(winner.get("config") or {})
    workload = winner.get("workload") or {}
    times = {}
    for step in job.get("completed_steps") or []:
        row = by_id.get(step.get("result_id"))
        if not row or step.get("stage") == "confirmation" or not _winner_eligible(row):
            continue
        candidate = _settings(row.get("config") or {})
        context = candidate.get("context")
        observed = row.get("workload") or {}
        if (type(context) is int and context > 0 and candidate == {**settings, "context": context}
                and row.get("adaptive_goal") == winner.get("adaptive_goal")
                and all(observed.get(key) == workload.get(key) for key in ("method", "runs_requested"))
                and row.get("artifact") == winner.get("artifact")
                and _same_environment(row.get("environment") or {}, winner.get("environment") or {})):
            times[context] = scenario_seconds(row)
    view = {"context_comparison": [{"context": ctx, "seconds": seconds} for ctx, seconds in sorted(times.items())]}
    if job.get("selection_policy") == "opencode_interactive_v2":
        from .decision import decision_view
        view.update(decision_view(job, rows))
    ceiling = (job.get("plan") or {}).get("resolved_max_context")
    if type(ceiling) is int and winner.get("model_id"):
        previous_windows = set()
        for row in rows:
            window = (row.get("effective_config") or {}).get("context")
            if (row.get("model_id") != winner["model_id"] or row.get("status") != "completed"
                    or row.get("effective_config_verified") is not True or type(window) is not int or window <= ceiling):
                continue
            try:
                if datetime.fromisoformat(row["created_at"]) < datetime.fromisoformat(job["created_at"]):
                    previous_windows.add(window)
            except (KeyError, TypeError, ValueError):
                continue
        view["earlier_larger_contexts"] = sorted(previous_windows)
    evidence = by_id.get(job.get("winner_long_context_result_id"))
    if evidence and matching_tool_context(winner, [evidence], legacy=job.get("selection_policy") == "opencode_long_first_v1"):
        view["long_input_attempt"] = evidence["long_context"]
    else:
        attempt = by_id.get(job.get("winner_long_context_attempt_id"))
        if attempt and attempt.get("adaptive_evidence_for") == winner["id"] and attempt.get("research_id") == job["id"]:
            view["long_input_attempt"] = attempt.get("long_context") or {}
    largest_attempt = by_id.get(job.get("capacity_long_context_attempt_id"))
    if largest_attempt and largest_attempt.get("research_id") == job["id"]:
        proof = largest_attempt.get("long_context") or {}
        view["capacity_long_input_attempt"] = {
            "requested_context": (largest_attempt.get("config") or {}).get("context"), **proof}
    return view


def _observed_window(row):
    actual = row.get("adaptive_observed_context")
    if type(actual) is int and actual > 0:
        return actual
    evidence = row.get("context_evidence") or {}
    actual = (row.get("effective_config") or {}).get("context")
    if (evidence.get("verified") is True or row.get("effective_config_verified") is True
            ) and type(actual) is int and actual > 0:
        return actual
    return None


def _long_estimate(row, launch_seconds, input_tokens):
    first_turn = next((turn for run in row.get("runs", []) for turn in run.get("turns", [])), {})
    tokens = first_turn.get("prompt_tokens")
    prefill = first_turn.get("prompt_seconds")
    estimate = 1.35 * input_tokens * prefill / tokens if tokens and prefill else 0
    return max(5, estimate + launch_seconds + scenario_seconds(row))


def _variants(config, stage):
    if stage == "acceleration":
        if config.mtp:
            yield replace(config, mtp=False)
        for draft in (1, 2, 4):
            candidate = replace(config, mtp=True, draft=draft)
            if candidate != config:
                yield candidate
    else:
        for kind in ("f16", "q8_0", "q4_0"):
            if kind != config.kv_type:
                yield replace(config, kv_type=kind)


def _rank(row, goal):
    duration = scenario_seconds(row)
    context = row["effective_config"]["context"]
    if goal == "documents":
        return -context, duration
    if goal == "opencode":
        return duration, -context
    ttft = row["summary"].get("median_ttft_seconds")
    return duration, ttft if ttft is not None else duration, context


def _allocation_failure(row):
    error = str(row.get("error", "")).casefold()
    return bool(re.search(r"\boom\b", error)) or any(indicator in error for indicator in (
        "out of memory", "out_of_memory", "not enough memory", "memoryerror", "bad_alloc",
        "failed to allocate", "allocation failed", "unable to allocate", "cannot allocate",
        "недостаточно памяти", "не хватает памяти", "не удалось выделить память",
    ))


def _memory_pressure(row):
    if row is None:
        return True
    if row.get("status") == "error":
        return _allocation_failure(row)
    residency = row.get("adaptive_residency") or {}
    percent = residency.get("gpu_percent")
    return type(percent) in (float, int) and percent < 95


def _same_mtp_pair(left, right):
    left, right = _settings(left.get("config") or {}), _settings(right.get("config") or {})
    relevant = {"mtp", "draft"}
    return (any(left.get(key) != right.get(key) for key in relevant)
            and {key: val for key, val in left.items() if key not in relevant}
            == {key: val for key, val in right.items() if key not in relevant})


def _decode_advantage(reference, candidate, confirmations):
    samples = (reference, candidate, confirmations.get(reference["id"]), confirmations.get(candidate["id"]))
    if not all(samples):
        return False

    def turn_counts(row):
        return [turn["tokens"] for run in row.get("runs", []) for turn in run.get("turns", [])
                if type(turn.get("tokens")) is int and turn["tokens"] > 0]

    for left, right in ((samples[0], samples[1]), (samples[2], samples[3])):
        lhs, rhs = turn_counts(left), turn_counts(right)
        if (len(lhs) != len(rhs) or min(sum(lhs), sum(rhs)) < 48
                or any(min(x, y) < .8 * max(x, y) for x, y in zip(lhs, rhs))):
            return False
    rates = [_positive_seconds((row.get("summary") or {}).get("median_tokens_per_second")) for row in samples]
    return all(rates) and rates[1] > rates[0] * 1.075 and rates[3] > rates[2] * 1.075


def _kv_memory_advantage(compact, precise):
    """Compare model placement: below 95% on GPU, require a gain of at least five percentage points."""
    compact = compact.get("adaptive_residency") or {}
    precise = precise.get("adaptive_residency") or {}
    compact_share, precise_share = compact.get("gpu_percent"), precise.get("gpu_percent")
    if (type(compact_share) in (float, int) and type(precise_share) in (float, int)
            and precise_share < 95 and compact_share - precise_share >= 5):
        return True
    compact_ram, precise_ram = compact.get("ram_estimate_bytes"), precise.get("ram_estimate_bytes")
    return (type(compact_ram) in (float, int) and type(precise_ram) in (float, int)
            and 0 <= compact_ram < precise_ram
            and precise_ram - compact_ram >= max(512 * 1024 ** 2, precise_ram * .1))


def _kv_is_downgrade(compact, precise):
    precision = {"f16": 3, "q8_0": 2, "q4_0": 1}
    compact_settings = _settings(compact["config"])
    precise_settings = _settings(precise["config"])
    compact_kv, precise_kv = compact_settings.get("kv_type"), precise_settings.get("kv_type")
    return (compact_kv in precision and precise_kv in precision
            and precision[compact_kv] < precision[precise_kv]
            and compact["effective_config"]["context"] == precise["effective_config"]["context"]
            and precise_settings == {**compact_settings, "kv_type": precise_kv})


def _kv_time_gain(compact, precise):
    compact_seconds, precise_seconds = scenario_seconds(compact), scenario_seconds(precise)
    return (compact_seconds is not None and precise_seconds is not None
            and precise_seconds - compact_seconds > max(OPENCODE_ABSOLUTE_MARGIN, precise_seconds * OPENCODE_MARGIN))


def _kv_downgrade_reason(compact, precise, confirmations):
    """Justify a lower-precision KV cache on the same effective window and setup."""
    if not _kv_is_downgrade(compact, precise):
        return None
    if _kv_memory_advantage(compact, precise):
        return "placement"
    if not _kv_time_gain(compact, precise):
        return None
    compact_repeat, precise_repeat = confirmations.get(compact["id"]), confirmations.get(precise["id"])
    if compact_repeat and precise_repeat:
        return "confirmed_speed" if _kv_time_gain(compact_repeat, precise_repeat) else None
    if scenario_seconds(compact) * 2 <= scenario_seconds(precise):
        return "large_measured_gain"
    return None


def _kv_eligible_rows(rows, confirmations):
    return [row for row in rows if not any(
        _kv_is_downgrade(row, other) and not _kv_downgrade_reason(row, other, confirmations)
        for other in rows)]


def _prefer_smaller_expert_cache(reference, near_ties):
    settings = _settings(reference["config"])
    base_args = settings.get("extra_args") or []
    amount = expert_cache_mib(base_args)
    if amount is None:
        return reference
    candidates = []
    for row in near_ties:
        other = _settings(row["config"])
        args = other.get("extra_args") or []
        size = expert_cache_mib(args)
        if (size is not None and size < amount and other == {**settings, "extra_args": args}
                and with_expert_cache_mib(args, amount) == tuple(base_args) and not _kv_memory_advantage(reference, row)):
            candidates.append((size, row))
    return min(candidates, key=lambda pair: pair[0])[1] if candidates else reference


def _choose(rows, goal, confirmation=None):
    rows = [row for row in rows if _winner_eligible(row)]
    if not rows:
        return None
    confirmation = confirmation or {}
    if goal == "opencode":
        rows = _kv_eligible_rows(rows, confirmation)
    if goal == "documents":
        return min(rows, key=lambda row: _rank(row, goal))

    def time_score(row):
        value = _rank(row, goal)[0]
        repeat = confirmation.get(row["id"])
        return (value + _rank(repeat, goal)[0]) / 2 if repeat else value

    fastest = min(rows, key=time_score)
    if goal == "opencode":
        close = [row for row in rows if _opencode_time_tied(time_score(row), time_score(fastest))]
        responsive = min(close, key=lambda row: (-row["effective_config"]["context"], time_score(row)))
        responsive = _prefer_smaller_expert_cache(responsive, close)
        plain = next((row for row in close if not row["config"]["mtp"] and
                      _same_mtp_pair(responsive, row)), responsive)
        for challenger in sorted(close, key=time_score):
            if _same_mtp_pair(plain, challenger) and _decode_advantage(plain, challenger, confirmation):
                return challenger
        return plain
    close = [row for row in rows if time_score(row) <= time_score(fastest) * (1 + SPEED_MARGIN)]
    def first_visible(row):
        delay = _rank(row, goal)[1]
        repeat = confirmation.get(row["id"])
        return (delay + _rank(repeat, goal)[1]) / 2 if repeat else delay
    return min(close, key=lambda row: (first_visible(row), time_score(row)))


def run_adaptive(session, store, config, plan, emit=None, cancel=None, *, save=True, job_id=None):
    """Persist each observed result before attempting further configurations."""
    if not save:
        raise ValueError("Adaptive research requires saved results")
    if not plan.get("acknowledged_external"):
        raise ValueError("Подтвердите, что внешние клиенты могут повлиять на замеры")
    config = config if isinstance(config, LaunchConfig) else LaunchConfig.from_dict(config)
    job_id = job_id or plan.get("resume_job_id")
    previous = None
    if job_id:
        previous = next((row for row in store.research_jobs() if row["id"] == job_id), None)
        if previous is None:
            raise KeyError(job_id)
        if previous["status"] not in ("stopped", "failed", "cancelled", "interrupted"):
            raise ValueError("Продолжить можно только прерванный автоподбор")
        if "max_context" not in plan and previous["plan"].get("resolved_max_context"):
            plan = {**plan, "max_context": previous["plan"]["resolved_max_context"]}
        if "budget_seconds" not in plan and previous["plan"].get("budget_seconds") is not None:
            plan = {**plan, "budget_seconds": previous["plan"]["budget_seconds"]}
    preview = preview_adaptive(store, config, plan, inspect_history=False)
    goal, runs = preview["goal"], preview["runs"]
    baseline = replace(config, context=preview["baseline_context"])
    ceiling, max_configs = preview["max_context"], preview["max_configs"]
    stages = {stage["stage"] for stage in preview["stages"]}
    planned_steps = 1 + len(list(_expansion_sizes(baseline.context, ceiling))) * int("context" in stages)
    planned_steps += int("moe_cache" in stages) + 3 * int("acceleration" in stages) + 2 * int("confirmation" in stages)
    total_steps = (max_configs or planned_steps) + int("long_input" in stages)
    initial = session.snapshot
    budget = preview["budget_seconds"]
    deadline = time.monotonic() + budget if budget is not None else float("inf")
    saved_plan = {key: value for key, value in plan.items() if key != "resume_job_id"}
    saved_plan.update(mode="adaptive", goal=goal, base_config=config.to_dict(),
                      adaptive_method=METHOD, budget_seconds=preview["budget_seconds"],
                      resolved_max_context=ceiling, baseline_context=baseline.context,
                      **{key: value for key, value in preview.items() if key.startswith("window_")})
    if previous:
        old_plan = previous["plan"]
        if any(old_plan.get(key) != saved_plan[key] for key in
               ("adaptive_method", "goal", "base_config", "resolved_max_context")):
            raise ValueError("Параметры модели или методика изменились. Запустите новый автоподбор.")
        job = previous
    else:
        job = store.create_research(saved_plan)
    job = store.update_research(job["id"], {"status": "running", "goal": goal, "plan": saved_plan,
                                           "selection_policy": "opencode_interactive_v2" if goal == "opencode" else None,
                                           "window_policy": WINDOW_POLICY if goal == "opencode" else None,
                                           "winner_result_id": None, "winner_reason": None, "confirmation_result_ids": {},
                                           "winner_scenario_seconds": None, "winner_tested_input_tokens": None,
                                           "winner_first_tool_seconds": None,
                                           "winner_first_tool_completed_seconds": None,
                                           "winner_followup_seconds": None, "winner_followup_cached_tokens": None,
                                           "winner_history_target_tokens": None,
                                           "winner_kv_reason": None,
                                           "winner_long_context_result_id": None,
                                           "winner_long_context_attempt_id": None,
                                           "winner_long_context_verified": False,
                                           "winner_long_context_reason": None,
                                           "winner_long_context_accepted_tokens": None,
                                           "largest_observed_context": None, "largest_observed_result_id": None,
                                           "capacity_context": None, "capacity_result_id": None,
                                           "capacity_long_context_result_id": None,
                                           "capacity_long_context_attempt_id": None,
                                           "capacity_long_context_fallback_attempt_id": None,
                                           "capacity_long_context_attempt_ids": [],
                                           "capacity_long_context_verified": False,
                                           "capacity_long_context_accepted_tokens": None,
                                           "capacity_long_context_reason": None,
                                           "alternative_result_id": None, "alternative_context": None,
                                           "alternative_scenario_seconds": None,
                                           "error": None, "restore_error": None, "stop_reason": None,
                                           "reason": preview["reason"], "partial": False})
    _emit(emit, "research_started", {"job_id": job["id"], "total": total_steps, "goal": goal,
                                    "scope": "adaptive", "resumed": bool(job_id),
                                    "budget_seconds": budget, "model_id": config.model_id,
                                    **{key: preview[key] for key in ("estimate_min_seconds", "estimate_max_seconds",
                                                                    "estimate_source")}})
    end = None
    detail = None
    restore_error = None
    rows = []
    attempted = {}
    timings = []
    historical_timings = []
    stage_counts = {}
    progress_phase = None
    confirmations = {}
    kv_confirmation_started = False
    targeted_pair = None
    final_mtp_pending = True
    window = _default_window_plan(goal, baseline.context)
    window_times = {}
    windows_complete = False
    history_window_config = config
    window_estimate_ceiling = ceiling
    touched_runtime = False
    long_reason = None
    long_attempts = []
    long_samples = []
    moe_cache_reduced = False
    finish_watch = threading.Event()
    tested_probe_profile = None
    work_stop = threading.Event()

    def interruption():
        if cancel is not None and cancel.is_set():
            return "cancelled"
        if time.monotonic() >= deadline:
            return "budget"
        if lease.cancel_event.is_set():
            return "cancelled"
        return None

    def watch():
        while not finish_watch.is_set():
            if interruption():
                work_stop.set()
                session.cancel()
                return
            finish_watch.wait(.05)

    def forecast(stage, candidate, *, reused=False, long_seconds=None):
        samples = timings or historical_timings
        source = ("По замерам текущего подбора и оставшимся этапам" if timings else
                  "По сохранённым замерам этой модели и оставшимся этапам" if historical_timings else None)
        if reused:
            source = (source or "По оставшимся этапам") + ". Этот замер взят из истории"
        context = candidate.context
        reusable_sizes = set()
        if not windows_complete and (progress_phase or stage) in ("baseline", "context") and "context" in stages:
            for size in _expansion_sizes(context, ceiling):
                if _reuse(history, replace(candidate, context=size), goal, runs, artifact, env):
                    reusable_sizes.add(size)
        if reusable_sizes:
            source = (source or "По оставшимся этапам") + ". Учтены совпадающие замеры для роста контекста"
        proven = bool(goal == "opencode" and any(_winner_eligible(row) and matching_tool_context(row, history)
                                                   for row in rows))
        if long_seconds is None and goal == "opencode" and not proven:
            measured = [row for row in rows if _winner_eligible(row)]
            if measured:
                row = measured[-1]
                long_seconds = probe_seconds(row, PRACTICAL_INPUTS[0])
        return _remaining_estimate(goal, runs, baseline.context, window_estimate_ceiling, stages, samples, source=source,
                                   budget=(deadline - time.monotonic()) if budget is not None else None,
                                   limit=max_configs - len(attempted) if max_configs is not None else None,
                                   stage=progress_phase or stage, candidate_context=context, completed=stage_counts,
                                   reused=reused, long_seconds=long_seconds, long_reused=proven,
                                   reusable_sizes=reusable_sizes, long_attempt_count=len(long_attempts),
                                   final_mtp_pending=final_mtp_pending, anchored=window["window_source"] == "history",
                                   windows_complete=windows_complete)

    def start_candidate(candidate):
        if goal == "opencode":
            return lease.start(candidate, readiness_timeout=STARTUP_SECONDS)
        return lease.start(candidate)

    def try_candidate(candidate, stage, reason=None, *, confirm=None, estimate=None,
                      cache_base=None, cache_observed=None, allocation_only=False):
        nonlocal job, end, touched_runtime, ceiling
        key = (candidate.context, candidate.mtp, candidate.draft if candidate.mtp else None,
               candidate.kv_type, candidate.gpu_layers, candidate.extra_args, confirm)
        if key in attempted:
            return attempted[key]
        end = interruption()
        if end:
            return None
        if max_configs is not None and len(attempted) >= max_configs:
            end = "configuration_limit"
            return None
        row = (_reuse(history, candidate, goal, runs, artifact, env)
               if not allocation_only and confirm is None else None)
        reused = row is not None
        if not reused and timings and estimate is None:
            last_context, last_elapsed = timings[-1]
            scale = max(1.0, candidate.context / last_context) if goal == "documents" else 1.0
            estimate = last_elapsed * scale
        if not reused and estimate is not None and estimate > deadline - time.monotonic():
            end = "budget_forecast"
            return None
        reason = reason or STAGES[stage][1]
        _emit(emit, "research_progress", {"job_id": job["id"], "index": len(attempted) + 1,
                                         "total": max(total_steps, len(attempted) + 1), "stage": stage, "context": candidate.context,
                                         "reason": reason, "message": reason, "reused": reused,
                                         "config": candidate.to_dict(), "estimate_seconds": estimate,
                                         "allocation_only": allocation_only, **window,
                                         **forecast(stage, candidate, reused=reused)})
        began = time.monotonic()
        if not reused:
            actual = None
            try:
                touched_runtime = True
                started = start_candidate(candidate)
                if started.get("status") != "ready":
                    raise RuntimeError(started.get("error") or "Runtime отклонил конфигурацию")
                client, runtime_model = lease.client, lease.model_id
                resident = client.resident(runtime_model)
                actual = resident.get("context_length")
                if not effective_context_matches(candidate, actual):
                    raise RuntimeError(f"Фактический контекст {actual!r} не соответствует запрошенному {candidate.context}")
                info = getattr(client, "model_info", {})
                native = info.get("training_context_limit")
                if type(native) is int and 0 < native < ceiling and (
                        candidate.backend != "llama.cpp" or candidate.managed):
                    ceiling = native
                    saved_plan["observed_model_context_limit"] = native
                    job = store.update_research(job["id"], {"plan": saved_plan})
                if candidate.context > ceiling:
                    raise RuntimeError(f"Контекст превышает предел модели ({ceiling})")
                before = client.loaded_models()
                if allocation_only:
                    measured = {"status": "observed_context", "method": "studio-adaptive-allocation-v1:opencode"}
                else:
                    measured = measure(client, runtime_model, goal, candidate.context, runs, lease.cancel_event)
                measured.update(placement_after_warmup=resident, models_before=before,
                                model_info=info,
                                digest=resident.get("digest"), session_id=started.get("session_id"))
                result = prepare_result(store, candidate, measured, client=client)
                proof = measured.get("goal_evidence") or {}
                result["goal_evidence"] = proof
                if goal == "documents":
                    result["long_context"] = {**proof, "observed_context": actual}
                result["adaptive_residency"] = {"offload": result["memory"].get("offload"),
                                                "gpu_percent": result["memory"].get("gpu_percent"),
                                                "ram_estimate_bytes": result["memory"].get("ram_estimate_bytes")}
                if not proof.get("validated"):
                    result["comparison_eligible"] = False
                    result["blocking_reasons"].append(proof.get("reason") or
                                                      "Проверено выделение окна без генерации")
                observed_cache = info.get("moe_cache")
                if observed_cache:
                    result["model_info"]["moe_cache"] = observed_cache
                if cache_base is not None or (expert_cache_mib(candidate.extra_args) is not None
                        and expert_cache_mib(candidate.extra_args) != expert_cache_mib(config.extra_args)):
                    confirmed_cache = expert_cache_observed(candidate.extra_args, observed_cache, cache_observed)
                    result["adaptive_moe_cache_verified"] = confirmed_cache
                    if not confirmed_cache:
                        result["comparison_eligible"] = False
                        result["blocking_reasons"].append("Runtime не подтвердил заданный кэш экспертов")
            except Exception as exc:
                end = interruption()
                if end:
                    return None
                result = prepare_result(store, candidate, {"status": "error", "error": str(exc)})
                if isinstance(exc, InteractiveTimeout):
                    result["adaptive_interactive_timeout"] = True
                reason = str(exc)
            elapsed = time.monotonic() - began
            result.update(adaptive_goal=goal, adaptive_stage=stage, research_id=job["id"],
                          adaptive_elapsed_seconds=elapsed, adaptive_allocation_only=allocation_only,
                          adaptive_observed_context=actual if effective_context_matches(candidate, actual) else None)
            if cache_base is not None:
                result["adaptive_moe_cache_base_args"] = list(cache_base.extra_args)
                result["adaptive_moe_cache_from_mib"] = expert_cache_mib(cache_base.extra_args)
                result["adaptive_moe_cache_mib"] = expert_cache_mib(candidate.extra_args)
            row = store.save_result(result)
            if row["status"] == "completed":
                timings.append((candidate.context, elapsed))
        if confirm is None:
            rows.append(row)
        elif _winner_eligible(row):
            confirmations[confirm] = row
        attempted[key] = row
        stage_counts[stage] = stage_counts.get(stage, 0) + 1
        winner = _choose(rows, goal, confirmations if len(confirmations) > 1 else None)
        step = {"stage": stage, "context": candidate.context, "config": candidate.to_dict(),
                "result_id": row["id"], "status": row["status"], "reused": reused,
                "allocation_only": allocation_only,
                "reason": (row.get("error") or (row.get("goal_evidence") or {}).get("reason") or reason),
                "comparison_eligible": _winner_eligible(row), "scenario_seconds": scenario_seconds(row)}
        job = store.update_research(job["id"], {"completed_steps": job["completed_steps"] + [step],
                                               "winner_result_id": winner["id"] if winner else None,
                                               "reason": step["reason"]})
        _emit(emit, "research_result", {"job_id": job["id"], "result": row, "reused": reused})
        return row

    def try_cache_reduction(candidate, result):
        nonlocal moe_cache_reduced
        if end or moe_cache_reduced or not result or result["status"] != "error" or not _allocation_failure(result):
            return candidate, result
        alternative = expert_cache_variant(candidate, allocation_failed=True)
        if alternative is None:
            return candidate, result
        moe_cache_reduced = True
        old, new = expert_cache_mib(candidate.extra_args), expert_cache_mib(alternative.extra_args)
        fitted = try_candidate(alternative, "moe_cache",
                               f"Ошибка выделения памяти. Проверяем кэш экспертов {new} вместо {old} МиБ.",
                               cache_base=candidate)
        return (alternative, fitted) if fitted and _winner_eligible(fitted) else (candidate, result)

    def try_cache_growth(candidate, result):
        nonlocal touched_runtime, end
        if (end or moe_cache_reduced or "moe_cache" not in stages or not result or not _winner_eligible(result)
                or (max_configs is not None and len(attempted) >= max_configs)):
            return candidate, result
        prior = _settings(candidate.to_dict())
        alternative = None
        for row in history:
            adjusted = row.get("config") or {}
            amount = row.get("adaptive_moe_cache_mib")
            if (row.get("adaptive_moe_cache_base_args") == list(candidate.extra_args)
                    and type(amount) is int and amount > expert_cache_mib(candidate.extra_args)
                    and _settings(adjusted) == {**prior, "extra_args": adjusted.get("extra_args")}):
                cached = LaunchConfig.from_dict(adjusted)
                if _reuse([row], cached, goal, runs, artifact, env):
                    alternative = cached
                    break
        if alternative is None:
            active = lease.snapshot
            if _settings(active.get("config") or {}) != prior or active.get("status") != "ready":
                stop = interruption()
                if stop:
                    end = stop
                    return candidate, result
                estimate = _positive_seconds(result.get("adaptive_elapsed_seconds"))
                if estimate and estimate >= deadline - time.monotonic():
                    return candidate, result
                reason = "Базовый замер взят из истории. Запускаем его конфигурацию для проверки свободной VRAM."
                _emit(emit, "research_progress", {"job_id": job["id"], "index": len(attempted) + 1,
                      "total": max(total_steps, len(attempted) + 1), "stage": "moe_cache",
                      "reason": reason, "message": reason, "context": candidate.context,
                      "config": candidate.to_dict(), "estimate_seconds": estimate,
                      **forecast("moe_cache", candidate)})
                touched_runtime = True
                try:
                    active = start_candidate(candidate)
                except (OSError, RuntimeError, ValueError):
                    end = interruption()
                    return candidate, result
            if active.get("status") == "ready" and not interruption():
                client = lease.client
                cache_info = getattr(client, "model_info", {}).get("moe_cache")
                if getattr(client, "local", False) and expert_cache_observed(candidate.extra_args, cache_info):
                    alternative = expert_cache_variant(candidate, telemetry=Telemetry(client).snapshot(),
                                                       observed=cache_info)
        if alternative is None:
            return candidate, result
        old, new = expert_cache_mib(candidate.extra_args), expert_cache_mib(alternative.extra_args)
        measured = try_candidate(alternative, "moe_cache",
                                 f"Проверяем кэш экспертов {new} вместо {old} МиБ на том же сценарии.",
                                 cache_base=candidate,
                                 cache_observed=(result.get("model_info") or {}).get("moe_cache"))
        if (measured and _winner_eligible(measured) and
                _materially_faster(scenario_seconds(measured), scenario_seconds(result), goal)):
            return alternative, measured
        return candidate, result

    def try_placement(candidate, result):
        if (end or candidate.context > ceiling or not candidate.managed
                or candidate.backend != "llama.cpp" or not candidate.gpu_layers
                or not result or result["status"] != "error" or not _memory_pressure(result)):
            return candidate, result
        layers = min(candidate.gpu_layers // 2, 24)
        retry = replace(candidate, gpu_layers=layers)
        fitted = try_candidate(retry, "placement",
                               f"Ошибка размещения в памяти. Проверяем запуск с {layers} слоями на GPU.")
        if fitted and _winner_eligible(fitted):
            return retry, fitted
        return candidate, result

    def confirm_pair(finalists, reason, *, allow_archived_baselines=False):
        for finalist in finalists:
            if finalist["id"] in confirmations:
                continue
            old_runs = [row for row in history if row["id"] != finalist["id"]]
            old_runs.sort(key=lambda row: row.get("research_id") != finalist.get("research_id"))
            matched = _reuse(old_runs, LaunchConfig.from_dict(finalist["config"]), goal, runs, artifact, env)
            if matched:
                confirmations[finalist["id"]] = matched
        missing = [row for row in finalists if row["id"] not in confirmations]
        if (not missing or (not allow_archived_baselines and not timings and len(missing) == len(finalists))
                or (max_configs is not None and len(attempted) + len(missing) > max_configs)):
            return
        estimates = []
        for finalist in missing:
            elapsed = _positive_seconds(finalist.get("adaptive_elapsed_seconds"))
            if elapsed is None:
                # Older results may only have scenario time. Include typical full-step
                # time from this window when available; the scenario is a lower bound.
                samples = [seconds for context, seconds in timings if context == finalist["config"]["context"]]
                elapsed = max(scenario_seconds(finalist), median(samples) if samples else 0)
            estimates.append(elapsed)
        total = sum(estimates)
        if total + .5 * total / len(estimates) >= deadline - time.monotonic():
            return
        for finalist, estimate in zip(missing, estimates):
            try_candidate(LaunchConfig.from_dict(finalist["config"]), "confirmation", reason,
                          confirm=finalist["id"], estimate=estimate)
            if end:
                break

    def prefer_kv(candidate, current):
        nonlocal kv_confirmation_started
        if not current or not _winner_eligible(current):
            return True
        if goal != "opencode":
            candidate_seconds, current_seconds = scenario_seconds(candidate), scenario_seconds(current)
            return (_materially_faster(candidate_seconds, current_seconds, goal)
                    or (_memory_pressure(current) and not _memory_pressure(candidate)
                        and candidate_seconds <= current_seconds * (1 + OPENCODE_MARGIN)))
        if _kv_is_downgrade(candidate, current):
            compact, precise = candidate, current
        elif _kv_is_downgrade(current, candidate):
            compact, precise = current, candidate
        else:
            return False
        justified = _kv_downgrade_reason(compact, precise, confirmations)
        if not justified and _kv_time_gain(compact, precise) and not kv_confirmation_started:
            kv_confirmation_started = True
            confirm_pair((precise, compact), "Повторяем пару KV на том же окне для проверки выигрыша времени",
                         allow_archived_baselines=True)
            justified = _kv_downgrade_reason(compact, precise, confirmations)
        return bool(justified) if candidate is compact else not justified

    def tune_window(current, found, *, try_base_mtp=True):
        current, found = try_cache_reduction(current, found)
        if expert_cache_mib(current.extra_args) == expert_cache_mib(config.extra_args):
            current, found = try_cache_growth(current, found)
        if try_base_mtp and "acceleration" in stages:
            for candidate in _variants(current, "acceleration"):
                result = try_candidate(candidate, "acceleration")
                if end:
                    break
                if result and _winner_eligible(result) and (not found or not _winner_eligible(found)
                        or _materially_faster(scenario_seconds(result), scenario_seconds(found), goal)):
                    found, current = result, candidate
                    continue
                if goal != "opencode" and candidate.mtp and candidate.draft >= 2 and found and _winner_eligible(found):
                    break
        if "kv" in stages and not end and (goal == "opencode" or _memory_pressure(found)):
            try_q4 = _memory_pressure(found)
            for candidate in _variants(current, "kv"):
                if candidate.kv_type == "f16" and goal != "opencode":
                    continue
                if candidate.kv_type == "q4_0" and not try_q4:
                    break
                pressured = _memory_pressure(found)
                result = try_candidate(candidate, "kv",
                                       "Сравниваем формат KV на том же сценарии" if not pressured
                                       else "Проверяем формат KV после нагрузки на память")
                if end:
                    break
                if result and _winner_eligible(result):
                    if prefer_kv(result, found):
                        found, current = result, candidate
                    try_q4 = _memory_pressure(result)
                elif result and _memory_pressure(result):
                    try_q4 = True
        return try_placement(current, found)

    def search():
        nonlocal detail, progress_phase
        current = baseline
        found = try_candidate(current, "baseline")
        current, found = tune_window(current, found)
        if not found or not _winner_eligible(found):
            minimum = MIN_DOCUMENT if goal == "documents" else 2 * K
            if config.managed or config.backend == "ollama":
                smaller = min(ceiling, current.context // 2)
                while not end and smaller >= minimum:
                    candidate = replace(current, context=smaller)
                    found = try_candidate(candidate, "baseline",
                                          "Базовый размер не подтверждён. Проверяем меньший контекст.")
                    if found and _winner_eligible(found):
                        current = candidate
                        break
                    smaller //= 2
            if not found or not _winner_eligible(found):
                detail = "Базовый сценарий или среда не подтверждены"
                opened = max((row for row in rows if _observed_window(row)), key=_observed_window, default=None)
                if goal != "opencode" or opened is None:
                    return
                current, found = LaunchConfig.from_dict(opened["config"]), opened
        if goal == "chat":
            detail = "Сравнение чата выполнено на подтверждённом размере контекста"
            return
        bound = ceiling + 1
        bisected = 0
        latency_boundary = False
        tried_pressure = False
        slow_windows = 0
        path = list(_expansion_sizes(current.context, ceiling))
        if goal == "opencode":
            hints = set()
            for row in history:
                size = _observed_window(row)
                # History suggests a size to revisit. _reuse independently requires exact provenance.
                if (row.get("model_id") == config.model_id and row.get("status") == "completed"
                        and type(size) is int and current.context < size < ceiling and size not in path):
                    hints.add(size)
            if hints:
                path.append(max(hints))
                path.sort()
        context = path.pop(0) if path else current.context
        while not end and context > current.context:
            progress_phase = "context"
            candidate = replace(current, context=context)
            allocation_only = goal == "opencode" and slow_windows >= 2
            reason = (f"Открываем окно {context} без генерации после двух медленных окон" if allocation_only
                      else f"Проверка {context} токенов после подтверждения {current.context}")
            result = try_candidate(candidate, "context", reason, allocation_only=allocation_only)
            if result and result.get("adaptive_interactive_timeout"):
                slow_windows += 1
                if slow_windows >= 2 and bound > ceiling and path:
                    path = [ceiling]
            elif result and _winner_eligible(result):
                slow_windows = 0
            if end:
                break
            pressure = bool(not allocation_only and result and _memory_pressure(result))
            if pressure:
                candidate, result = try_cache_reduction(candidate, result)
            if pressure and (not result or not _winner_eligible(result)) and "kv" in stages and (goal != "opencode" or not tried_pressure):
                original = result
                for variant in _variants(candidate, "kv"):
                    if variant.kv_type == "f16":
                        continue
                    result = try_candidate(variant, "kv",
                                           "Больший контекст не прошёл проверку. Пробуем другой формат KV.")
                    if end or _winner_eligible(result):
                        if result and _winner_eligible(result):
                            candidate = variant
                        break
                if not result or not _winner_eligible(result):
                    result = original
            if not allocation_only and (goal != "opencode" or not tried_pressure):
                candidate, result = try_placement(candidate, result)
            if pressure and (not result or not _winner_eligible(result)):
                tried_pressure = True
            if end:
                break
            distinctly_slower = False
            if goal == "opencode" and result and _winner_eligible(result):
                comparable = _settings(candidate.to_dict())
                lower = [scenario_seconds(row) for row in rows if _winner_eligible(row)
                         and row["config"]["context"] < candidate.context
                         and _settings(row["config"]) == {**comparable, "context": row["config"]["context"]}]
                duration = scenario_seconds(result)
                if lower and duration > min(lower) and not _opencode_time_tied(duration, min(lower), OPENCODE_MARGIN):
                    distinctly_slower = True
                    latency_boundary = True
            if not distinctly_slower and result and (_winner_eligible(result) or (goal == "opencode"
                    and (result.get("status") in ("completed", "observed_context") or result.get("adaptive_interactive_timeout"))
                    and _observed_window(result))):
                previous_seconds = scenario_seconds(found)
                found, current = result, candidate
                if (goal == "documents" and budget is None and candidate.context < ceiling
                        and scenario_seconds(result) >= max(60, 4 * previous_seconds)):
                    detail = "Контекст подтверждён. Дальнейший рост остановлен после резкого увеличения времени ответа."
                    break
                if bound > ceiling:
                    context = min(ceiling, path.pop(0)) if path and current.context < ceiling else current.context
                    continue
            else:
                bound = context
            resolution = CAPACITY_RESOLUTION if goal == "opencode" else K
            if (bound - current.context <= resolution or (goal == "opencode" and bisected >= CAPACITY_BISECTIONS)
                    or (latency_boundary and bisected >= 1)):
                detail = (f"На {bound} токенах сценарий заметно медленнее. Дальнейший рост окна пропущен"
                          if latency_boundary else
                          f"Размер {bound} не подтверждён. Сохранено наибольшее найденное рабочее окно.")
                break
            context = current.context + (bound - current.context) // 2
            bisected += 1

    def search_near_history():
        nonlocal detail, progress_phase, window_estimate_ceiling, windows_complete
        if window["window_source"] != "history":
            return False
        progress_phase = "context"
        anchor = window["window_anchor_context"]
        first = window["window_first_context"]
        expected = min(window_times.values())

        def trial(size, reason):
            return try_candidate(replace(history_window_config, context=size), "context", reason)

        def fast(row, limit):
            return bool(row and _winner_eligible(row) and (scenario_seconds(row) <= limit or
                        _opencode_time_tied(scenario_seconds(row), limit, OPENCODE_MARGIN)))

        upper = trial(first, window["window_reason"])
        lower = trial(anchor, f"Сверяем скорость на известном окне {anchor} токенов") if not end and anchor != first else upper
        if end:
            return True
        if lower and _winner_eligible(lower):
            expected = min(expected, scenario_seconds(lower))
        if not fast(lower, expected):
            for size in sorted((size for size in window_times if size < anchor), reverse=True)[:1]:
                lower = trial(size, "Скорость на опорном окне изменилась. Проверяем меньший размер")
                if lower and _winner_eligible(lower):
                    anchor, expected = size, scenario_seconds(lower)
            if not fast(lower, expected) and not fast(upper, expected):
                return False
        good = upper if fast(upper, expected) else lower
        low = good["config"]["context"]
        high = None if good is upper else first
        while not end and high is None and low < ceiling and first != anchor:
            target = min(ceiling, low * 2)
            result = trial(target, f"На {low} токенах сценарий остался отзывчивым. Пробуем следующее окно")
            if not fast(result, expected):
                high = target
                break
            good, low = result, target
            expected = min(expected, scenario_seconds(result))
        if not end and high is not None and high - low > CAPACITY_RESOLUTION:
            window_estimate_ceiling = high
            middle = ((low + high) // 2 // K) * K
            result = trial(middle, f"Уточняем границу быстрого окна между {low} и {high} токенами")
            if fast(result, expected):
                good, low = result, middle
            else:
                high = middle
        if high is not None:
            detail = f"На {high} токенах быстрый сценарий не подтверждён. Дальнейший рост окна пропущен"
        progress_phase = None
        windows_complete = True
        if not end:
            finalist = _choose(rows, goal) or good
            tune_window(LaunchConfig.from_dict(finalist["config"]), finalist, try_base_mtp=False)
        return True

    def challenge_mtp_at_final_window():
        nonlocal targeted_pair, progress_phase, final_mtp_pending
        progress_phase = None
        final_mtp_pending = False
        if goal != "opencode" or end or "acceleration" not in stages:
            return
        reference = _choose(rows, goal)
        if reference is None:
            return
        base = LaunchConfig.from_dict(reference["config"])
        if base.mtp:
            challenger = replace(base, mtp=False)
        else:
            from .recommendations import historical_mtp_draft

            draft = historical_mtp_draft(reference, history)
            if draft is None:
                baseline_trials = [row for row in rows if _winner_eligible(row)
                                   and row["config"]["context"] == baseline.context and row["config"]["mtp"]]
                seed = _choose(baseline_trials, goal)
                draft = seed["config"]["draft"] if seed else 2
            challenger = replace(base, mtp=True, draft=draft)
        result = try_candidate(challenger, "acceleration",
                               "Проверяем MTP на выбранном окне с теми же настройками и сценарием")
        if result and _winner_eligible(result):
            targeted_pair = (reference, result)

    def repeat_finalists():
        nonlocal progress_phase
        progress_phase = None
        if end or goal == "documents":
            return
        eligible = {row["id"]: row for row in rows if _winner_eligible(row)}
        comparable = list(eligible.values())
        if goal == "opencode":
            comparable = _kv_eligible_rows(comparable, confirmations)
        finalists = sorted(comparable, key=lambda row: _rank(row, goal))[:2]
        def close_pair(left, right):
            first, second = sorted((scenario_seconds(left), scenario_seconds(right)))
            return (_opencode_time_tied(first, second, OPENCODE_MARGIN) if goal == "opencode"
                    else second <= first * (1 + SPEED_MARGIN))

        if targeted_pair:
            base, trial = targeted_pair
            if close_pair(base, trial):
                finalists = sorted(targeted_pair, key=lambda row: _rank(row, goal))
        if (len(finalists) != 2 or finalists[0]["config"] == finalists[1]["config"]
                or not close_pair(*finalists)):
            return
        confirm_pair(finalists, "Повторяем близкие результаты на том же сценарии")

    def probe_seconds(row, input_tokens):
        historical = _extrapolate_long(long_samples, input_tokens)
        if historical is not None:
            return min(TURN_SECONDS, historical)
        return min(TURN_SECONDS, _long_estimate(row, 0, input_tokens))

    def history_too_slow(proof, target):
        return proof["first_useful_seconds"] * target / proof["accepted_tokens"] > FIRST_USEFUL_SECONDS

    def verify_tool_finalist():
        nonlocal long_reason, detail, tested_probe_profile
        if goal != "opencode":
            return
        if config.backend != "llama.cpp":
            long_reason = "Проверка точного объёма инструментальной истории требует llama.cpp"
            return
        if end in ("cancelled", "budget", "error") or interruption():
            long_reason = "История не проверена: измерения прерваны"
            return
        finalists = [row for row in rows if _winner_eligible(row)]
        repeats = confirmations if len(confirmations) > 1 else None
        pick = _choose(finalists, goal, repeats)
        if pick is None:
            return
        alternates = [row for row in finalists if row["id"] != pick["id"]]
        candidates = [pick, _choose(alternates, goal, repeats)]
        for finalist in (row for row in candidates if row):
            if interruption() or len(long_attempts) >= LONG_PROBE_LIMIT:
                break
            context = _observed_window(finalist)
            targets = list(dict.fromkeys(min(size, context - MAX_OUTPUT - 32) for size in PRACTICAL_INPUTS))
            targets = [size for size in targets if size >= 1024]
            existing = matching_tool_context(finalist, history)
            if existing:
                tested_probe_profile = finalist["id"]
                _emit(emit, "research_result", {"job_id": job["id"], "result": existing, "reused": True})
                if not job_id or existing.get("research_id") != job_id:
                    return
                proof = existing["long_context"]
                targets = [size for size in targets if size > proof["requested_input_tokens"]]
                if not targets or history_too_slow(proof, targets[0]):
                    return
            for target in targets:
                if interruption() or len(long_attempts) >= LONG_PROBE_LIMIT:
                    break
                failed = _matching_failed_tool_context(finalist, history, target)
                if failed:
                    long_reason = "Повторно использована проверка истории: " + failed["long_context"]["reason"]
                    _emit(emit, "research_result", {"job_id": job["id"], "result": failed, "reused": True})
                    break
                if probe_seconds(finalist, target) >= deadline - time.monotonic():
                    long_reason = "Прогноз проверки истории превышает остаток бюджета"
                    break
                evidence = verify_long(finalist, target)
                if not matching_tool_context(finalist, [evidence]):
                    break
                tested_probe_profile = finalist["id"]
                proof = evidence["long_context"]
                next_target = next((size for size in targets if size > target), None)
                if next_target and history_too_slow(proof, next_target):
                    detail = "Увеличение истории остановлено: по замеру следующая ступень не уложится в 30 с ожидания"
                    break
            if tested_probe_profile:
                break

    def verify_long(finalist, target):
        nonlocal touched_runtime, long_reason, end
        estimate = probe_seconds(finalist, target)
        candidate = LaunchConfig.from_dict(finalist["config"])
        reason = STAGES["long_input"][1]
        _emit(emit, "research_progress", {"job_id": job["id"], "index": len(attempted) + len(long_attempts) + 1,
                                         "total": max(total_steps, len(attempted) + len(long_attempts) + 1),
                                         "stage": "long_input",
                                         "reason": reason, "message": reason, "context": candidate.context,
                                         "target_input_tokens": target, "first_useful_limit_seconds": FIRST_USEFUL_SECONDS,
                                         "config": candidate.to_dict(), "estimate_seconds": estimate,
                                         **forecast("long_input", candidate, long_seconds=estimate)})
        try:
            touched_runtime = True
            started = start_candidate(candidate)
            if started.get("status") != "ready":
                raise RuntimeError(started.get("error") or "Runtime отклонил конфигурацию")
            client, runtime_model = lease.client, lease.model_id
            resident = client.resident(runtime_model)
            actual = resident.get("context_length")
            if actual != finalist["effective_config"]["context"]:
                raise RuntimeError("Развёрнутый контекст отличается от контекста замера инструментов")
            before = client.loaded_models()
            measured = measure_tool_context(client, runtime_model, candidate.context, lease.cancel_event, input_tokens=target)
            measured.update(placement_after_warmup=resident, models_before=before,
                            model_info=getattr(client, "model_info", {}))
            saved = prepare_result(store, candidate, measured, client=client)
            proof = measured["long_context"]
            if not proof["validated"]:
                saved["comparison_eligible"] = False
                saved["blocking_reasons"].append(proof["reason"])
            saved["long_context"] = {**proof, "observed_context": actual}
            amount = expert_cache_mib(candidate.extra_args)
            if amount is not None and amount != expert_cache_mib(config.extra_args):
                cache_rows = getattr(client, "model_info", {}).get("moe_cache")
                if cache_rows:
                    saved["model_info"]["moe_cache"] = cache_rows
                if not expert_cache_observed(candidate.extra_args, cache_rows):
                    saved["comparison_eligible"] = False
                    saved["blocking_reasons"].append("Runtime не подтвердил заданный кэш экспертов")
            long_reason = proof["reason"] if saved["comparison_eligible"] else "; ".join(saved["blocking_reasons"])
        except Exception as exc:
            end = interruption() or end
            long_reason = STOP_TEXT.get(end) or str(exc)
            saved = prepare_result(store, candidate, {"status": "error", "error": str(exc),
                                                      "method": LONG_TOOL_METHOD})
            saved["long_context"] = {"validated": False, "reason": long_reason,
                                     "requested_context": candidate.context, "requested_input_tokens": target,
                                     "first_useful_limit_seconds": FIRST_USEFUL_SECONDS,
                                     "interactive_timeout": isinstance(exc, InteractiveTimeout)}
        saved.update(adaptive_goal=goal, adaptive_stage="long_input", research_id=job["id"],
                     adaptive_evidence_for=finalist["id"])
        evidence = store.save_result(saved)
        long_attempts.append(evidence)
        history.insert(0, evidence)
        long_samples.extend(_long_timing_history([evidence], candidate))
        _emit(emit, "research_result", {"job_id": job["id"], "result": evidence})
        return evidence

    def persist_decision():
        nonlocal job, detail
        verified_repeats = confirmations if len(confirmations) > 1 else None
        winner = _choose(rows, goal, verified_repeats)
        observed = max((row for row in rows if _observed_window(row)),
                       key=_observed_window, default=None)
        if winner is None:
            if goal == "opencode" and observed:
                job = store.update_research(job["id"], {"largest_observed_result_id": observed["id"],
                                                         "largest_observed_context": _observed_window(observed)})
            return
        reason = {"chat": "Сравнили время полного ответа. Среди близких результатов предпочтение получил профиль, который быстрее начинает отвечать",
                  "opencode": "Проверены вызов инструмента и использование его ответа",
                  "documents": "Наибольший контекст, в котором подтверждено извлечение трёх фактов"}[goal]
        if goal == "chat" and sum(_winner_eligible(row) for row in rows) == 1:
            reason = "Одна конфигурация прошла проверку чата. Её можно использовать для запуска"
        fields = {}
        evidence = None
        if goal == "opencode":
            fields["confirmation_result_ids"] = {key: repeat["id"] for key, repeat in confirmations.items()}
            capacity = next((row for row in rows if row["id"] == tested_probe_profile), None)
            if capacity is None and _winner_eligible(winner) and matching_tool_context(winner, history):
                capacity = winner
            if capacity:
                winner = capacity
                evidence = matching_tool_context(winner, history)
                reason += (". Выбран отзывчивый профиль с подтверждённой инструментальной историей. "
                           "Разницу до 2 с или 7,5% считаем сопоставимой и предпочитаем более широкое окно")
                if targeted_pair and any(_same_mtp_pair(row, winner) and
                                         _decode_advantage(row, winner, confirmations) for row in targeted_pair):
                    reason += ". На этом же окне повторные замеры подтвердили более быструю генерацию"
            else:
                reason += (". Предварительный выбор по короткому сценарию. "
                           "Разницу до 2 с или 7,5% считаем сопоставимой. Инструментальная история пока не подтверждена")
            kv_reasons = {
                "placement": "Сжатый KV улучшил измеренное размещение памяти при тех же настройках",
                "confirmed_speed": "Парные замеры подтвердили ускорение полной задачи со сжатым KV",
                "large_measured_gain": "В сопоставимой паре сжатый KV дал крупный выигрыш времени",
            }
            kv_reason = next((basis for row in rows if _winner_eligible(row)
                              if (basis := _kv_downgrade_reason(winner, row, confirmations))), None)
            if kv_reason:
                reason += ". " + kv_reasons[kv_reason]
            proof = (evidence or {}).get("long_context") or {}
            if capacity:
                verification = f"Подтверждён полезный ввод {proof['accepted_tokens']} токенов"
                if observed:
                    verification += f". Наибольшее выделенное окно {_observed_window(observed)} токенов"
            else:
                verification = "Длинный вход пока не подтверждён"
            detail = ". ".join(part for part in (detail, verification) if part)
            winner_attempt = next((row for row in long_attempts
                                   if _settings(row["config"]) == _settings(winner["config"])), None)
            fields.update(
                largest_observed_result_id=observed["id"] if observed else None,
                largest_observed_context=_observed_window(observed) if observed else None,
                capacity_result_id=capacity["id"] if capacity else None,
                capacity_context=_observed_window(capacity) if capacity else None,
                capacity_long_context_result_id=evidence["id"] if evidence else None,
                capacity_long_context_attempt_id=long_attempts[0]["id"] if long_attempts else None,
                capacity_long_context_fallback_attempt_id=long_attempts[1]["id"] if len(long_attempts) > 1 else None,
                capacity_long_context_attempt_ids=[row["id"] for row in long_attempts],
                capacity_long_context_verified=bool(evidence),
                capacity_long_context_accepted_tokens=proof.get("accepted_tokens"),
                capacity_long_context_reason=long_reason or proof.get("reason") or "Проверка не выполнена",
                winner_long_context_result_id=evidence["id"] if evidence else None,
                winner_long_context_attempt_id=winner_attempt["id"] if winner_attempt else None,
                winner_long_context_verified=bool(evidence),
                winner_long_context_accepted_tokens=proof.get("accepted_tokens"),
                winner_long_context_reason=proof.get("reason") or long_reason or "История не подтверждена",
                winner_history_target_tokens=proof.get("requested_input_tokens"),
                winner_kv_reason=kv_reason,
                winner_first_tool_seconds=(winner.get("goal_evidence") or {}).get("first_tool_seconds"),
                winner_first_tool_completed_seconds=(winner.get("goal_evidence") or {}).get("first_tool_completed_seconds"),
                winner_followup_seconds=(winner.get("goal_evidence") or {}).get("cached_followup_seconds"),
                winner_followup_cached_tokens=(winner.get("goal_evidence") or {}).get("followup_cached_tokens"),
            )
        elif goal == "documents":
            faster = min((row for row in rows if _winner_eligible(row)), key=scenario_seconds)
            if faster["id"] != winner["id"] and scenario_seconds(winner) > 1.25 * scenario_seconds(faster):
                fields.update(alternative_result_id=faster["id"],
                              alternative_context=faster["effective_config"]["context"],
                              alternative_scenario_seconds=scenario_seconds(faster))
                reason += ". Замер меньшего окна доступен как более быстрый вариант"
        fields.update(winner_result_id=winner["id"], winner_reason=reason,
                      winner_scenario_seconds=scenario_seconds(winner),
                      winner_tested_input_tokens=_tested_input(winner))
        job = store.update_research(job["id"], fields)

    try:
        if not preview["supported"]:
            end = "unsupported_runtime"
        else:
            with session.research_operation() as lease:
                watcher = threading.Thread(target=watch, daemon=True)
                watcher.start()
                try:
                    config = verify_benchmark_model(store, config, work_stop)
                    artifact = _artifact(store, config)
                    env = environment_snapshot(config, getattr(session, "client", None))
                    past_rows = store.results(config.model_id)
                    history = (list(past_rows) if plan.get("skip_existing", True) else
                               [row for row in past_rows if job_id and row.get("research_id") == job_id])
                    if goal == "opencode" and "context" in stages:
                        window, window_times, history_window_config = _history_window_plan(
                            config, baseline.context, ceiling, history, runs, artifact, env)
                        window_estimate_ceiling = window["window_slow_bound_context"] or ceiling
                        saved_plan.update(window)
                        job = store.update_research(job["id"], {"plan": saved_plan})
                    historical_timings = _timing_history(past_rows, config, goal, runs)
                    long_samples = _long_timing_history(past_rows[:100], config)
                    if job_id:
                        prior = previous.get("winner_result_id")
                        prior_row = next((row for row in history if row["id"] == prior), None)
                        if prior_row:
                            prior_config = LaunchConfig.from_dict(prior_row["config"])
                            if _reuse([prior_row], prior_config, goal, runs, artifact, env):
                                rows.append(prior_row)
                                job = store.update_research(job["id"], {"winner_result_id": prior})
                    if not search_near_history():
                        search()
                    windows_complete = True
                    challenge_mtp_at_final_window()
                    repeat_finalists()
                    end = end or interruption()
                    verify_tool_finalist()
                    end = end or interruption()
                    persist_decision()
                finally:
                    finish_watch.set()
                    watcher.join(timeout=1)
                    if touched_runtime:
                        _emit(emit, "research_restoring", {"job_id": job["id"]})
                        restore_error = restore_session(lease, initial)
    except Exception as exc:
        end = end or ("cancelled" if cancel is not None and cancel.is_set()
                      else "budget" if time.monotonic() >= deadline else "error")
        job = store.update_research(job["id"], {"error": str(exc)})
    winner_id = job.get("winner_result_id")
    if end is None and not winner_id:
        end = "no_verified_result"
    status = "cancelled" if end == "cancelled" else "stopped" if end else "completed"
    reason = STOP_TEXT.get(end) or detail or preview["reason"]
    if end and detail and (goal == "opencode" or end == "no_verified_result"):
        reason += ". " + detail
    job = store.update_research(job["id"], {
        "status": status, "stop_reason": end, "restore_error": restore_error,
        "partial": bool((end and (rows or job["completed_steps"])) or
                        (goal == "opencode" and winner_id and not job.get("winner_long_context_verified"))), "reason": reason,
        "winner_result_id": winner_id,
    })
    _emit(emit, "research_finished", job)
    return job
