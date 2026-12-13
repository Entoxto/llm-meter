"""Direct comparisons for a saved OpenCode decision. Never re-rank the archive."""
from __future__ import annotations

from .adaptive import (_allocation_failure, _decode_advantage, _kv_downgrade_reason, _kv_is_downgrade,
                       _observed_window, _opencode_time_tied, _same_environment, _same_mtp_pair,
                       _settings, _winner_eligible)
from .agent import scenario_seconds
from .moe_cache import expert_cache_mib, with_expert_cache_mib


def _number(value):
    return f"{value:.2f}".rstrip("0").rstrip(".").replace(".", ",")


def _seconds(row):
    return _number(scenario_seconds(row)) + " с"


def _window(row):
    size = _observed_window(row)
    return f"{size // 1024}K" if size % 1024 == 0 else f"{size:,}".replace(",", " ")


def _same_except(a, b, *keys):
    for field in ("config", "effective_config"):
        left, right = _settings(a[field]), _settings(b[field])
        for key in keys:
            left.pop(key, None)
            right.pop(key, None)
        if left != right:
            return False
    return True


def _verified(row):
    if not _winner_eligible(row) or not _observed_window(row):
        return False
    cfg = _settings(row.get("config") or {})
    actual = _settings(row.get("effective_config") or {})
    args = cfg.get("extra_args") or []
    return (isinstance(args, (list, tuple)) and all(isinstance(arg, str) for arg in args)
            and type(cfg.get("context")) is int and type(actual.get("context")) is int
            and actual["context"] == _observed_window(row)
            and cfg == {**actual, "context": cfg["context"]})


def _evidence(job, rows):
    """Only completed steps and their identified repeats belong to the decision."""
    by_id = {r["id"]: r for r in rows}
    winner = by_id.get(job.get("winner_result_id"), {})
    artifact = winner.get("artifact") or {}
    if (not _verified(winner) or winner.get("adaptive_goal") != "opencode"
            or not artifact.get("identity_verified") or not artifact.get("digest")
            or not (winner.get("workload") or {}).get("signature")):
        return None

    def same_source(row):
        return (row.get("adaptive_goal") == "opencode" and row.get("model_id") == winner.get("model_id")
                and row.get("artifact") == artifact
                and _same_environment(row.get("environment") or {}, winner.get("environment") or {}))

    def comparable(row):
        return same_source(row) and row.get("workload") == winner["workload"] and _verified(row)

    measured, repeats, errors = {}, [], []
    for step in job.get("completed_steps") or []:
        row = by_id.get(step.get("result_id"), {})
        if comparable(row):
            if step.get("stage") != "confirmation":
                measured[row["id"]] = row
            elif not step.get("reused"):
                repeats.append(row)
        elif (row.get("status") == "error" and same_source(row) and row.get("config")
              and step.get("stage") not in {"confirmation", "long_input"}):
            errors.append(row)
    if winner["id"] not in measured:
        return None

    # Older jobs recorded fresh repeats as steps, but did not link archived repeats.
    links = job.get("confirmation_result_ids")
    confirmed = {}
    for key, row in measured.items():
        if links is not None:
            repeat = by_id.get(links.get(key), {})
            if repeat.get("id") != key and comparable(repeat) and _same_except(row, repeat):
                confirmed[key] = repeat
        else:
            for repeat in reversed(repeats):
                if repeat["id"] != key and _same_except(row, repeat):
                    confirmed[key] = repeat
                    break
    return winner, [r for key, r in measured.items() if key != winner["id"]], confirmed, errors


def _mtp_other(winner, others):
    cfg = winner["config"]
    if cfg.get("managed") is not True or type(cfg.get("mtp")) is not bool:
        return None
    return min((r for r in others if r["config"].get("mtp") is (not cfg["mtp"])
                and _same_mtp_pair(winner, r) and _same_except(winner, r, "mtp", "draft")),
               key=scenario_seconds, default=None)


def _mtp_control_pair(winner, other, confirmed):
    def metrics(row):
        rate = (row.get("summary") or {}).get("median_tokens_per_second", row.get("decode_tps"))
        return {"seconds": scenario_seconds(row), "decode_tps": rate, "runs": len(row.get("runs") or []) or None}

    pair = []
    for row in sorted((winner, other), key=lambda r: r["config"]["mtp"]):
        sample = {"mtp": row["config"]["mtp"], "draft": row["config"].get("draft"), **metrics(row)}
        if row["id"] in confirmed:
            sample["confirmation"] = metrics(confirmed[row["id"]])
        pair.append(sample)
    return pair


def _mtp_time_assessment(pair):
    if len(pair) != 2:
        return ""
    off, on = pair
    measured_tied = _opencode_time_tied(off["seconds"], on["seconds"])
    off_repeat, on_repeat = off.get("confirmation"), on.get("confirmation")
    if not off_repeat or not on_repeat:
        return "tied" if measured_tied else "unconfirmed"
    repeated_tied = _opencode_time_tied(off_repeat["seconds"], on_repeat["seconds"])
    if measured_tied and repeated_tied:
        return "tied"
    if measured_tied or repeated_tied:
        return "unconfirmed"
    off_faster = off["seconds"] < on["seconds"]
    if off_faster != (off_repeat["seconds"] < on_repeat["seconds"]):
        return "unconfirmed"
    return "off_faster" if off_faster else "on_faster"


def _item(key, label, headline, detail=""):
    return {"key": key, "label": label, "headline": headline, "detail": detail}


def _window_item(winner, others, errors):
    size = _observed_window(winner)
    windows = [r for r in others if _observed_window(r) != size and _same_except(winner, r, "context")]
    larger = min((r for r in windows if _observed_window(r) > size), key=scenario_seconds, default=None)
    smaller = min((r for r in windows if _observed_window(r) < size), key=scenario_seconds, default=None)
    other = larger or smaller
    title = "Нет замера другого окна с теми же настройками"
    facts = []
    if other:
        a, b = scenario_seconds(winner), scenario_seconds(other)
        if _opencode_time_tied(a, b):
            title = ("Больше места для истории при близком времени задачи" if smaller and not larger
                     else f"Время задачи близко к результату на {_window(other)}")
        elif a < b:
            title = f"На {_number(b - a)} с быстрее, чем при {_window(other)}"
            if _observed_window(other) == size * 2:
                title += ". Окно вдвое меньше"
        else:
            title = f"На {_number(a - b)} с дольше, чем при {_window(other)}"
        facts.append(f"{_window(winner)} — {_seconds(winner)}, {_window(other)} — {_seconds(other)}.")
    timeout = min((r for r in errors if r.get("adaptive_interactive_timeout")
                   and (_observed_window(r) or 0) > size
                   and _settings(r["config"]) == {**_settings(winner["config"]), "context": _observed_window(r)}),
                  key=_observed_window, default=None)
    if timeout:
        error = str(timeout.get("error") or "")
        if error.startswith(("Первый полезный ответ не появился за ", "Ответ не завершился за ")):
            facts.append(f"При {_window(timeout)} {error.lower()}.")
        else:
            facts.append(f"При {_window(timeout)} истекло время ожидания.")
    return _item("window", "Окно " + _window(winner), title, " ".join(facts))


def _mtp_item(winner, other, confirmed, assessment):
    cfg = winner["config"]
    label = f"MTP {cfg.get('draft')}" if cfg["mtp"] else "MTP выкл."
    if not other:
        return _item("mtp", label, "На этом окне нет пары замеров с MTP и без него")
    off, on = sorted((winner, other), key=lambda r: r["config"]["mtp"])
    draft = on["config"].get("draft")
    benefit = _decode_advantage(off, on, confirmed)
    if benefit:
        title = f"С MTP {draft} генерация быстрее в обоих замерах"
    elif assessment == "off_faster":
        title = "Оба раза задача завершилась быстрее без MTP"
    elif assessment == "on_faster":
        title = f"Оба раза задача завершилась быстрее с MTP {draft}"
    elif assessment == "tied":
        title = f"MTP {draft} не дал подтверждённого ускорения"
    else:
        title = "Для уверенного вывода об ускорении не хватает согласованных замеров"

    both_repeated = all(r["id"] in confirmed for r in (off, on))

    def results(row):
        repeat = confirmed.get(row["id"])
        if benefit:
            def rate(r):
                return _number(r["summary"]["median_tokens_per_second"])
            return f"{rate(row)} и {rate(repeat)} ток/с"
        return _seconds(row) + (f" и {_seconds(repeat)}" if both_repeated else "")
    return _item("mtp", label, title, f"Без MTP — {results(off)}. С MTP {draft} — {results(on)}.")


def _kv_item(winner, others, confirmed, errors):
    names = {"f16": "F16", "q8_0": "Q8", "q4_0": "Q4"}
    def name(row):
        return names.get(row["config"].get("kv_type"))
    label = "Кэш KV " + name(winner)
    other = min((r for r in others if name(r) and name(r) != name(winner)
                 and _same_except(winner, r, "kv_type")), key=scenario_seconds, default=None)
    if not other:
        for error in errors:
            if (name(error) and name(error) != name(winner) and _allocation_failure(error)
                    and _settings(error["config"]) == {**_settings(winner["config"]), "kv_type": error["config"]["kv_type"]}):
                return _item("kv", label, f"Для {name(error)} не хватило памяти на этом окне",
                             "Скорость сравнить не удалось.")
        return _item("kv", label, "На этом окне нет сравнения с другим форматом кэша")
    small, large = (winner, other) if _kv_is_downgrade(winner, other) else (other, winner)
    reason = _kv_downgrade_reason(small, large, confirmed)
    timing = f"{name(winner)} — {_seconds(winner)}, {name(other)} — {_seconds(other)}."
    if reason == "placement":
        title = f"С {name(small)} улучшилось размещение модели в памяти"
        compact, precise = (r["adaptive_residency"] for r in (small, large))
        low, high = precise.get("gpu_percent"), compact.get("gpu_percent")
        if type(low) in (float, int) and type(high) in (float, int) and low < 95 and high - low >= 5:
            title = f"С {name(small)} доля модели на GPU выросла с {_number(low)} до {_number(high)}%"
        elif precise.get("ram_estimate_bytes") and compact.get("ram_estimate_bytes") is not None:
            delta = precise["ram_estimate_bytes"] - compact["ram_estimate_bytes"]
            title = f"С {name(small)} оценка расхода ОЗУ ниже на {_number(delta / 1024**3)} ГиБ"
    elif reason == "confirmed_speed":
        title = f"С {name(small)} задача заметно быстрее в обоих замерах"
        timing += f" Повтор — {_seconds(confirmed[winner['id']])} и {_seconds(confirmed[other['id']])}."
    elif reason == "large_measured_gain":
        title = f"С {name(small)} задача заняла как минимум вдвое меньше времени"
    else:
        title = f"Сжатие до {name(small)} не дало достаточного выигрыша"
    return _item("kv", label, title, timing)


def _expert_item(winner, others, amount):
    def size(row):
        return expert_cache_mib(row["config"].get("extra_args") or [])
    def matches(row):
        args = row["config"].get("extra_args") or []
        return (size(row) is not None and size(row) != amount and _same_except(winner, row, "extra_args")
                and with_expert_cache_mib(args, amount) == tuple(winner["config"]["extra_args"]))
    other = min(filter(matches, others), key=scenario_seconds, default=None)
    label = "Кэш экспертов"
    current = f"{_number(amount / 1024)} ГиБ"
    if not other:
        return _item("experts", label, f"{current} · На этом окне нет сравнения с другим размером")
    alt = f"{_number(size(other) / 1024)} ГиБ"
    return _item("experts", label, f"{current} — {_seconds(winner)}, {alt} — {_seconds(other)}")


def decision_view(job, rows):
    """Explain only the saved winner, with no inference about unmeasured variants."""
    if job.get("selection_policy") != "opencode_interactive_v2" or job.get("status") == "running":
        return {}
    evidence = _evidence(job, rows)
    if not evidence:
        return {}
    winner, others, confirmed, errors = evidence
    items = [_window_item(winner, others, errors)]
    cfg = winner["config"]
    other = _mtp_other(winner, others)
    pair = _mtp_control_pair(winner, other, confirmed) if other else []
    assessment = _mtp_time_assessment(pair)
    if cfg.get("managed"):
        if type(cfg.get("mtp")) is bool:
            items.append(_mtp_item(winner, other, confirmed, assessment))
        if cfg.get("kv_type") in {"f16", "q8_0", "q4_0"}:
            items.append(_kv_item(winner, others, confirmed, errors))
        amount = expert_cache_mib(cfg.get("extra_args") or [])
        if amount is not None:
            items.append(_expert_item(winner, others, amount))
    return {"decision_items": items, "mtp_control_pair": pair, "mtp_time_assessment": assessment}
