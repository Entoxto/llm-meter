"""Conservative recommendations computed from comparable saved evidence."""

from __future__ import annotations

from collections import defaultdict
from math import isfinite
from pathlib import Path
from statistics import median
from .agent import METHOD, scenario_seconds
from .moe_cache import expert_cache_mib


_TITLES = {"speed": "Быстрая генерация", "context": "Длинный ввод",
           "balanced": "Баланс скорости и памяти"}
_CONFIG_KEYS = ("backend", "model", "context", "host", "executable", "managed",
                "extra_args", "gpu_layers", "kv_type", "reasoning", "reasoning_budget", "mtp", "draft", "mmproj")


def _missing_long_context_reason(rows: list[dict]) -> str:
    for row in rows:
        if ((row.get("long_context") or {}).get("reason") == "Runtime tokenization proof unavailable"
                and (row.get("environment") or {}).get("backend") == "ollama"):
            return "Ollama: проверка длинного входа пока не реализована. Замеры скорости сохранены."
    if any("лимит" in str((r.get("long_context") or {}).get("reason", "")).lower()
           or "timeout" in str((r.get("long_context") or {}).get("reason", "")).lower() for r in rows):
        return "Проверка длинного входа не уложилась в лимит времени. Замеры скорости сохранены."
    return "Нет подтверждённой проверки длинного входа."


def _card(key: str, reason: str, row: dict | None = None, current: dict | None = None) -> dict:
    config = row.get("effective_config") or row.get("config") or {} if row else {}
    requested = row.get("config") or config if row else {}
    actual_context = config.get("context") if isinstance(config, dict) else None
    duration = scenario_seconds(row) if row else None
    summary = (row or {}).get("summary") or {}
    long = (row or {}).get("long_context") or {}
    controlled_runtime = config.get("backend") == "llama.cpp" and config.get("managed") is True
    exact = False
    if current and row and isinstance(requested, dict):
        exact = all((key in requested or (key == "reasoning_budget" and value is None))
                    and requested.get(key) == value for key, value in current.items()
                    if key in _CONFIG_KEYS)
        exact = exact and any(key in current for key in _CONFIG_KEYS)
    return {"key": key, "title": _TITLES.get(key, key), "available": row is not None,
            "reason": reason, "context": actual_context, "scenario_seconds": duration,
            "decode_tps": summary.get("median_tokens_per_second"),
            "ttft_seconds": summary.get("median_ttft_seconds"),
            "tested_input": long.get("accepted_tokens") if long.get("validated") else None,
            "expert_cache_mib": expert_cache_mib(requested.get("extra_args") or []) if controlled_runtime else None,
            "mtp": config.get("mtp") if controlled_runtime else None,
            "draft": config.get("draft") if controlled_runtime else None,
            "kv_type": config.get("kv_type") if controlled_runtime else None,
            "result_id": row.get("id") if row else None, "exact_current": exact}


def _eligible(row: dict, method: str = METHOD) -> bool:
    duration = scenario_seconds(row)
    environment = row.get("environment") or {}
    artifact = row.get("artifact") or {}
    workload = row.get("workload") or {}
    selected = (row.get("config") or {}).get("mmproj")
    projector = artifact.get("projector")
    module_proven = (not selected and not projector) or bool(
        selected and isinstance(projector, dict) and projector.get("identity_verified") is True
        and projector.get("digest") and environment.get("projector_digest") == projector.get("digest"))
    return (row.get("status") in ("completed", "complete")
            and duration is not None and workload.get("method") == method
            and row.get("comparison_eligible") is True
            and isinstance((row.get("effective_config") or {}).get("context"), int)
            and artifact.get("identity_verified") is True and bool(artifact.get("digest"))
            and environment.get("verified") is True
            and module_proven
            and all(environment.get(k) for k in ("runtime_build", "hardware", "driver"))
            and row.get("effective_config_verified") is True
            and bool(workload.get("signature")) and bool(workload.get("method")))


def historical_mtp_draft(reference_row, rows):
    """Suggest one draft for a head-to-head trial using paired agent benchmarks."""
    config = reference_row.get("config") or {}
    if config.get("backend") != "llama.cpp" or not config.get("managed"):
        return None
    environment = reference_row.get("environment") or {}
    groups = defaultdict(lambda: defaultdict(list))
    for row in rows:
        if (row.get("model_id") != reference_row.get("model_id") or not _eligible(row)
                or row.get("artifact") != reference_row.get("artifact")):
            continue
        if any((row.get("environment") or {}).get(k) != environment.get(k)
               for k in ("backend", "runtime_build", "hardware", "driver", "projector_digest")):
            continue
        if any((row.get(section) or {}).get(k) != (reference_row.get(section) or {}).get(k)
               for section in ("config", "effective_config")
               for k in _CONFIG_KEYS if k not in ("mtp", "draft")):
            continue
        observed = row["effective_config"]
        draft = observed.get("draft") if observed.get("mtp") else 0
        speed = row["summary"].get("median_tokens_per_second")
        if draft in (0, 1, 2, 4) and type(speed) in (float, int) and isfinite(speed) and speed > 0:
            groups[row["workload"]["signature"]][draft].append(speed)
    # A relative gain is meaningful only within one workload containing its own control.
    gains = defaultdict(list)
    for variants in groups.values():
        if not variants.get(0):
            continue
        baseline = median(variants[0])
        for draft, rates in variants.items():
            if draft:
                gains[draft].append(median(rates) / baseline)
    candidates = {draft: median(samples) for draft, samples in gains.items() if median(samples) > 1}
    return max(candidates, key=candidates.get, default=None)


def current_window_candidate(job, rows):
    """Re-evaluate an older preliminary OpenCode result without changing its evidence."""
    from .adaptive import _choose, _same_environment, _settings, _winner_eligible
    from .adaptive_workload import OPENCODE_METHOD

    if (job.get("selection_policy") != "opencode_interactive_v2"
            or job.get("status") != "completed" or job.get("winner_long_context_verified")
            or (job.get("plan") or {}).get("window_policy") or job.get("window_policy")):
        return None
    by_id = {row["id"]: row for row in rows}
    old = by_id.get(job.get("winner_result_id"))
    if not old or not _eligible(old, OPENCODE_METHOD):
        return None
    candidates, repeats = [], []
    for step in job.get("completed_steps") or []:
        row = by_id.get(step.get("result_id"))
        if (not row or not _eligible(row, OPENCODE_METHOD) or not _winner_eligible(row)
                or row.get("adaptive_goal") != "opencode" or row.get("model_id") != old.get("model_id")
                or row.get("artifact") != old.get("artifact") or row.get("workload") != old.get("workload")
                or not _same_environment(row.get("environment") or {}, old.get("environment") or {})):
            continue
        if step.get("stage") == "confirmation":
            repeats.append(row)
        else:
            candidates.append(row)
    confirmations = {row["id"]: repeat for row in candidates for repeat in repeats
                     if row["id"] != repeat["id"] and _settings(row["config"]) == _settings(repeat["config"])}
    chosen = _choose(candidates, "opencode", confirmations)
    if (chosen and chosen["id"] != old["id"] and _settings(chosen["config"]) != _settings(old["config"])
            and chosen["effective_config"]["context"] >= old["effective_config"]["context"]):
        return chosen
    return None


def saved_goal_profiles(rows, jobs, config, environment):
    """Keep the most recent measured winner per task for this installation."""
    from .adaptive import matching_tool_context
    from .adaptive_workload import DOCUMENT_METHOD, METHOD as adaptive_method, OPENCODE_METHOD
    if not environment or not environment.get("verified"):
        return []
    by_id = {row.get("id"): row for row in rows}
    profiles = {}
    titles = {"chat": "Для чата", "opencode": "Для OpenCode", "documents": "Для документов"}
    for job in sorted(jobs, key=lambda j: str(j.get("updated_at") or j.get("created_at") or ""), reverse=True):
        goal = job.get("goal") or (job.get("plan") or {}).get("goal")
        row = by_id.get(job.get("winner_result_id"))
        if goal not in titles or goal in profiles or not row:
            continue
        method = DOCUMENT_METHOD if goal == "documents" else f"{adaptive_method}:{goal}"
        if goal == "opencode" and job.get("selection_policy") == "opencode_interactive_v2":
            method = OPENCODE_METHOD
        if (row.get("model_id") != config.get("model_id") or not _eligible(row, method)
                or (row.get("goal_evidence") or {}).get("validated") is not True):
            continue
        if any((row.get("environment") or {}).get(k) != environment.get(k)
               for k in ("backend", "runtime_build", "hardware", "driver", "projector_digest")):
            continue
        if bool(config.get("mmproj")) != bool((row.get("config") or {}).get("mmproj")):
            continue
        candidate = current_window_candidate(job, rows) if goal == "opencode" else None
        reason = job.get("winner_reason") or job.get("reason") or "Выбран по итогам подбора."
        if candidate:
            row = candidate
            reason = "Профиль выбран по сохранённым замерам с учётом размера окна и практически значимой разницы во времени. Полезный объём истории ещё предстоит подтвердить."
        card = _card(goal, reason, row, config)
        if goal == "opencode":
            # A reused winner can originate in a different study from the decision.
            if (method == OPENCODE_METHOD and not candidate and job.get("status") != "running"
                    and (job.get("plan") or {}).get("mode") == "adaptive" and job.get("id")):
                card["decision_job_id"] = job["id"]
            card["first_tool_seconds"] = (row.get("goal_evidence") or {}).get("first_tool_seconds")
            proof_id = job.get("winner_long_context_result_id")
            sources = [by_id[proof_id]] if proof_id in by_id else []
            if not proof_id and method != OPENCODE_METHOD:
                sources = rows
            proof = matching_tool_context(row, sources, legacy=method != OPENCODE_METHOD)
            if proof:
                card["tested_input"] = proof["long_context"]["accepted_tokens"]
        card["title"] = titles[goal]
        card["partial"] = bool(candidate or job.get("partial"))
        profiles[goal] = card
    return list(profiles.values())


def recommendations(results: list[dict], current_config: dict | None = None,
                    target_context: int = 65536,
                    current_environment: dict | None = None) -> list[dict]:
    """Return three evidence-backed cards; unknowns produce unavailable cards."""
    from .experiment import compose_evidence
    results = compose_evidence(results)
    if current_config is not None and (not current_environment or
                                       current_environment.get("verified") is not True):
        reason = "Среда текущего запуска ещё не проверена; сохранённые замеры доступны в истории."
        return [_card(key, reason) for key in _TITLES]
    if current_config and current_config.get("mmproj"):
        try:
            stat = Path(current_config["mmproj"]).resolve(strict=True).stat()
            same = (current_environment.get("projector_verified") is True
                    and bool(current_environment.get("projector_digest"))
                    and current_environment.get("projector_size_bytes") == stat.st_size
                    and current_environment.get("projector_mtime_ns") == str(stat.st_mtime_ns))
        except OSError:
            same = False
        if not same:
            reason = "Модуль изображений изменился. Обновите библиотеку, чтобы сверить результаты."
            return [_card(key, reason) for key in _TITLES]
    eligible = [row for row in results if _eligible(row)]
    if current_config:
        current_id = current_config.get("model_id")
        if current_id:
            eligible = [row for row in eligible if row.get("model_id") == current_id]
        eligible = [row for row in eligible if all(
            (row.get("environment") or {}).get(key) == current_environment.get(key)
            for key in ("backend", "runtime_build", "hardware", "driver", "projector_digest"))]
    groups = defaultdict(list)
    for row in eligible:
        artifact = row["artifact"]
        env = row["environment"]
        workload = row["workload"]
        projector = artifact.get("projector") or {}
        key = (row.get("model_id"), artifact["digest"], projector.get("digest"),
               env.get("backend"), env["runtime_build"],
               env["hardware"], env["driver"], workload["signature"])
        groups[key].append(row)
    if not groups:
        reason = "Нет сопоставимых агентских сценариев. Выполните новый тест; прежние замеры сохранены в истории."
        relevant = [r for r in results if not current_config or r.get("model_id") == current_config.get("model_id")]
        if relevant and all(not (r.get("artifact") or {}).get("identity_verified")
                            or not (r.get("artifact") or {}).get("digest") for r in relevant):
            reason = "Замеры выполнены до проверки файла модели. Они сохранены; для режимов нужен новый тест после проверки."
        return [_card(key, reason) for key in _TITLES]
    # Prefer the group containing an exact current configuration, then the
    # largest evidence set. Never compare speeds across different groups.
    def group_priority(rows):
        exact = any(_card("speed", "", row, current_config)["exact_current"] for row in rows)
        newest = max(str(row.get("created_at", "")) for row in rows)
        return (exact, len(rows), newest)
    rows = max(groups.values(), key=group_priority)
    by_config = defaultdict(list)
    for row in rows:
        cfg = row.get("config") or row["effective_config"]
        by_config[tuple(str(cfg.get(k)) for k in _CONFIG_KEYS)].append(row)
    def decode(row):
        value = (row.get("summary") or {}).get("median_tokens_per_second")
        return value if type(value) in (float, int) and isfinite(value) and value > 0 else 0
    representatives = []
    for repeats in by_config.values():
        typical = median(decode(r) for r in repeats)
        representatives.append(min(repeats, key=lambda r: abs(decode(r) - typical)))
    measured = [row for row in representatives if decode(row)]
    best_rate = max((decode(r) for r in measured), default=0)
    # Within three percent, prefer the larger proven input and the quicker overall response.
    peers = [r for r in measured if decode(r) >= best_rate * .97]
    def tested_input(row):
        long = row.get("long_context") or {}
        return (long.get("accepted_tokens") or 0) if long.get("validated") else 0
    chosen = max(peers, key=lambda r: (tested_input(r), -scenario_seconds(r)), default=None)
    reason = ("Единственная измеренная конфигурация." if len(measured) == 1 else
              "У лидеров с разницей до 3% учитываем проверенную длину ввода и время сценария."
              if len(peers) > 1 else "Самая высокая измеренная скорость генерации.")
    cards = [_card("speed", reason if chosen else "Скорость генерации не измерена.", chosen, current_config)]
    cards[0]["comparable_count"] = len(measured)
    long_proven = [r for r in rows if (r.get("long_context") or {}).get("validated") is True
                   and isinstance((r.get("long_context") or {}).get("accepted_tokens"), int)]
    if long_proven:
        longest = max(long_proven, key=lambda r: (tested_input(r), -scenario_seconds(r)))
        cards.append(_card("context", "Контекст подтверждён длинным входом без усечения.",
                           longest, current_config))
    else:
        cards.append(_card("context", _missing_long_context_reason(rows)))
    target_rows = [r for r in rows if isinstance((r.get("effective_config") or {}).get("context"), int)
                   and r["effective_config"]["context"] >= target_context
                   and (r.get("long_context") or {}).get("validated") is True]
    duration_ceiling = min(map(scenario_seconds, rows)) * 1.2
    balanced = [r for r in target_rows if scenario_seconds(r) <= duration_ceiling
                and isinstance((r.get("memory") or {}).get("vram_bytes"), (int, float))]
    if balanced:
        choice = min(balanced, key=lambda r: (r["memory"]["vram_bytes"],
                                               scenario_seconds(r)))
        cards.append(_card("balanced", f"Контекст ≥{target_context}, проверенная память и время сценария не более чем на 20% хуже лучшего.",
                           choice, current_config))
    else:
        reason = (_missing_long_context_reason(rows) if not long_proven else
                  "Нет проверки целевого контекста, памяти и времени сценария в пределах 20% от лучшего.")
        cards.append(_card("balanced", reason))
    return cards
