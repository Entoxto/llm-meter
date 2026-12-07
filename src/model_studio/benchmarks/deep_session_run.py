"""Run and archive a dedicated long-session timing check for one saved launch configuration."""
from __future__ import annotations

from copy import deepcopy
from math import isfinite
import sqlite3
import threading
from uuid import NAMESPACE_URL, uuid5

from model_studio.configuration import LaunchConfig, effective_context_matches
from .adaptive import _same_environment
from .adaptive_workload import DOCUMENT_METHOD, METHOD as ADAPTIVE_METHOD, OPENCODE_METHOD
from .agent import METHOD as AGENT_METHOD
from .deep_session import DEEP_SESSION_METHOD, LEGACY_DEEP_SESSION_METHOD, measure_deep_session, resolve_deep_depth
from .recommendations import _eligible
from .research import _artifact, environment_snapshot, restore_session, verify_benchmark_model


_BASE_DEPTH = 4096
_POSITIONS = ("start", "middle", "end")
_DEEP_SESSION_METHODS = (DEEP_SESSION_METHOD, LEGACY_DEEP_SESSION_METHOD)
_NUMERIC_FIELDS = ("prompt_s", "decode_tps", "first_token_s", "first_visible_s", "wall_s")
_WINNER_METHODS = {AGENT_METHOD, DOCUMENT_METHOD, OPENCODE_METHOD,
                   f"{ADAPTIVE_METHOD}:chat", f"{ADAPTIVE_METHOD}:opencode"}


def _winner_config(winner):
    method = (winner.get("workload") or {}).get("method")
    if (method not in _WINNER_METHODS or not _eligible(winner, method)
            or not winner.get("id") or not winner.get("model_id")):
        raise ValueError("Для проверки нужна сохранённая конфигурация с подтверждённым замером.")
    config = LaunchConfig.from_dict(winner["config"])
    effective = winner.get("effective_config") or {}
    actual = effective.get("context")
    controlled = {key: value for key, value in config.to_dict().items() if key != "context"}
    if (config.backend != "llama.cpp" or not config.managed or config.model_id != winner["model_id"]
            or not effective_context_matches(config, actual)
            or any(effective.get(key) != value for key, value in controlled.items())):
        raise ValueError("Длинную сессию можно проверить на подтверждённой конфигурации управляемого llama.cpp.")
    resolve_deep_depth(actual)
    return config


def deep_session_supported(winner):
    try:
        _winner_config(winner)
    except (AttributeError, KeyError, TypeError, ValueError):
        return False
    return True


def _validated_measurements(measured, actual):
    base, depth = measured.get("base_depth"), measured.get("deep_depth")
    if (measured.get("method") not in _DEEP_SESSION_METHODS or base != _BASE_DEPTH
            or depth != resolve_deep_depth(actual)):
        raise ValueError("Результат не соответствует методике проверки длинной сессии.")
    rows = measured.get("measurements")
    expected = [(f"{mode}-{size}", size, mode == "warm")
                for size in (base, depth) for mode in ("cold", "warm")]
    if not isinstance(rows, list) or len(rows) != len(expected):
        raise ValueError("Не получены все четыре замера длинной сессии.")
    clean = []
    for row, (tag, size, warm) in zip(rows, expected):
        if not isinstance(row, dict) or row.get("tag") != tag:
            raise ValueError("В результате отсутствует ожидаемый замер длинной сессии.")
        counts = tuple(row.get(key) for key in ("input", "processed", "cached", "generated"))
        if any(type(value) is not int or value < 0 for value in counts):
            raise ValueError("Runtime не подтвердил счётчики длинной сессии.")
        total, processed, cached, generated = counts
        if ((not warm and total != size) or (warm and (total <= size or cached < size)) or not generated
                or total != processed + cached or total + generated > actual):
            raise ValueError("Runtime не подтвердил полный вход и генерацию для длинной сессии.")
        for field in _NUMERIC_FIELDS:
            value = row.get(field)
            if value is None and field == "first_visible_s":
                continue
            if (type(value) not in (int, float) or not isfinite(value) or value < 0
                    or (field in ("decode_tps", "wall_s") and value == 0)):
                raise ValueError("Runtime вернул некорректное время длинной сессии.")
        clean.append({key: row.get(key) for key in
                      ("tag", "input", "processed", "cached", "generated", *_NUMERIC_FIELDS)})
    return clean


def _validated_fact_check(fact, deep, actual):
    if not isinstance(fact, dict) or type(fact.get("depth")) is not int or fact["depth"] != deep:
        raise ValueError("Нет результата проверки фактов на заявленной глубине.")
    positions = fact.get("positions")
    found = fact.get("found")
    visible = fact.get("visible_answer")
    if (type(fact.get("required")) is not int or fact["required"] != len(_POSITIONS)
            or not isinstance(positions, dict) or positions.keys() != set(_POSITIONS)
            or any(type(value) is not bool for value in positions.values())
            or type(found) is not int or found != sum(positions.values())
            or type(visible) is not bool or (not visible and found != 0)):
        raise ValueError("Результат проверки фактов не соответствует контрольным позициям.")
    counts = tuple(fact.get(key) for key in ("input", "processed", "cached"))
    if any(type(value) is not int or value < 0 for value in counts):
        raise ValueError("Runtime не подтвердил счётчики входа проверки фактов.")
    total, processed, cached = counts
    wall = fact.get("wall_s")
    if (not deep < total < actual or cached < deep or total != processed + cached
            or type(wall) not in (int, float) or not isfinite(wall) or wall <= 0):
        raise ValueError("Runtime не подтвердил обработку полной истории из того же кэша.")
    return {"depth": deep, "required": len(_POSITIONS), "found": found,
            "positions": {key: positions[key] for key in _POSITIONS}, "visible_answer": visible,
            "input": total, "processed": processed, "cached": cached, "wall_s": wall}


def build_deep_session_result(winner, measured, *, created_at=None):
    """Build the same immutable history entry for a live or previously recorded measurement."""
    _winner_config(winner)
    actual = winner["effective_config"]["context"]
    measurements = _validated_measurements(measured, actual)
    method = measured["method"]
    measurement_id = str(uuid5(NAMESPACE_URL, f"model-studio/{method}/{winner['id']}"))
    proof = {"winner_result_id": winner["id"], "base_depth": measured["base_depth"],
             "deep_depth": measured["deep_depth"], "measurements": measurements}
    if method == DEEP_SESSION_METHOD:
        proof["fact_check"] = _validated_fact_check(measured.get("fact_check"), measured["deep_depth"], actual)
    payload = {
        "id": measurement_id, "status": "completed", "model_id": winner["model_id"],
        "config": deepcopy(winner["config"]), "effective_config": deepcopy(winner["effective_config"]),
        "effective_config_verified": True,
        "context_evidence": deepcopy(winner.get("context_evidence") or {}),
        "artifact": deepcopy(winner["artifact"]), "environment": deepcopy(winner["environment"]),
        "workload": {"method": method},
        "comparison_eligible": False,
        "deep_session": proof,
    }
    if created_at is not None:
        payload["created_at"] = created_at
    return payload


def deep_session_view(row, *, winner_id=None):
    if not row:
        return {}
    proof = deepcopy(row.get("deep_session") or {})
    origin = proof.get("winner_result_id")
    method = (row.get("workload") or {}).get("method")
    projected = None
    if method == DEEP_SESSION_METHOD:
        try:
            actual = (row.get("effective_config") or {})["context"]
            projected = _validated_fact_check(proof.get("fact_check"), resolve_deep_depth(actual), actual)
        except (KeyError, TypeError, ValueError):
            pass
    proof.pop("fact_check", None)
    if projected is not None:
        proof["fact_check"] = projected
    return {**proof, "winner_result_id": winner_id or origin, "source_winner_result_id": origin,
            "method": method, "has_fact_check": projected is not None,
            "needs_fact_check": method == LEGACY_DEEP_SESSION_METHOD,
            "result_id": row["id"], "created_at": row.get("created_at")}


def compatible_deep_sessions(winner, rows, *, current_only=False):
    """Yield evidence bound to this exact verified configuration, including archived timings."""
    if not deep_session_supported(winner):
        return
    actual = winner["effective_config"]["context"]
    for row in rows:
        proof = row.get("deep_session") or {}
        method = (row.get("workload") or {}).get("method")
        if (method not in _DEEP_SESSION_METHODS or (current_only and method != DEEP_SESSION_METHOD)
                or row.get("status") != "completed" or not proof.get("winner_result_id")
                or row.get("model_id") != winner["model_id"] or row.get("config") != winner["config"]
                or row.get("effective_config") != winner["effective_config"]
                or row.get("artifact") != winner["artifact"]
                or not _same_environment(row.get("environment") or {}, winner["environment"])):
            continue
        try:
            _validated_measurements({**proof, "method": method}, actual)
            if method == DEEP_SESSION_METHOD:
                _validated_fact_check(proof.get("fact_check"), proof["deep_depth"], actual)
        except (TypeError, ValueError):
            continue
        yield row


def _preferred_session(compatible):
    legacy = None
    for row in compatible:
        if row["workload"]["method"] == DEEP_SESSION_METHOD:
            return row
        if legacy is None:
            legacy = row
    return legacy


def find_deep_session(winner, rows, *, current_only=False):
    """Prefer a current exact result; keep compatible older timings available for viewing."""
    return _preferred_session(compatible_deep_sessions(winner, rows, current_only=current_only))


def deep_session_summary(winner, rows):
    """Project the best documented retrieval depth independently of the most recent attempt."""
    compatible = list(compatible_deep_sessions(winner, rows))
    depths = []
    for row in compatible:
        if row["workload"]["method"] == DEEP_SESSION_METHOD:
            facts = row["deep_session"]["fact_check"]
            if facts["visible_answer"] and facts["found"] == facts["required"]:
                depths.append(facts["depth"])
    return {"deep_session": deep_session_view(_preferred_session(compatible), winner_id=winner["id"]),
            "deep_session_history_ids": [row["id"] for row in compatible],
            "deep_verified_input": max(depths, default=0)}


def prepare_deep_session(session, store, winner_id, cancel=None):
    winner = store.result(winner_id)
    if not winner:
        raise ValueError("Сохранённый замер больше не найден.")
    config = verify_benchmark_model(store, _winner_config(winner), cancel)
    if _artifact(store, config) != winner["artifact"] or not _same_environment(
            environment_snapshot(config, getattr(session, "client", None)), winner["environment"]):
        raise ValueError("Файл модели, проектор или среда изменились. Сначала обновите базовый замер.")
    return winner, config, find_deep_session(winner, store.results(config.model_id), current_only=True)


def run_deep_session(session, store, winner_id, cancel=None, progress=None):
    """Run within the exclusive research lease, preserving the original session on every exit."""
    if cancel is not None and cancel.is_set():
        return {"result": None, "reused": False, "restore_error": None}
    winner, config, cached = prepare_deep_session(session, store, winner_id, cancel)
    if cached:
        return {"result": cached, "reused": True, "restore_error": None}

    notify = progress or (lambda _: None)
    finished = threading.Event()
    result = restore_error = failure = None
    reused = False
    with session.research_operation() as lease:
        cached = find_deep_session(winner, store.results(config.model_id), current_only=True)
        if cached:
            return {"result": cached, "reused": True, "restore_error": None}
        initial = lease.snapshot
        touched = False

        def watch():
            while not finished.is_set():
                if cancel is not None and cancel.is_set():
                    session.cancel()
                    return
                finished.wait(.05)

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        try:
            if not (lease.cancel_event.is_set() or (cancel is not None and cancel.is_set())):
                notify("Подготавливаем сохранённую конфигурацию…")
                touched = True
                started = lease.start(config, readiness_timeout=120)
                if started.get("status") != "ready":
                    raise RuntimeError(started.get("error") or "Модель не запустилась.")
                client = lease.client
                if config.mmproj and getattr(client, "projector_identity", None) != winner["artifact"].get("projector"):
                    raise ValueError("Runtime загрузил другой модуль изображений.")
                actual = client.resident(lease.model_id).get("context_length")
                if actual != winner["effective_config"]["context"]:
                    raise ValueError("Runtime выделил другое окно. Измерение не сопоставимо с сохранённой конфигурацией.")
                measured = measure_deep_session(client.client, lease.model_id, actual, lease.cancel_event, notify)
                if not lease.cancel_event.is_set() and not (cancel is not None and cancel.is_set()):
                    if measured.get("method") != DEEP_SESSION_METHOD:
                        raise ValueError("Новый замер не содержит проверки фактов актуальной методики.")
                    if client.resident(lease.model_id).get("context_length") != actual:
                        raise ValueError("Размер окна изменился во время проверки длинной сессии.")
                    if not _same_environment(environment_snapshot(config, client), winner["environment"]):
                        raise ValueError("Среда изменилась во время проверки длинной сессии.")
                    row = build_deep_session_result(winner, measured)
                    try:
                        result = store.save_result(row)
                    except sqlite3.IntegrityError:
                        result = find_deep_session(winner, [store.result(row["id"]) or {}], current_only=True)
                        if result is None:
                            raise
                        reused = True
        except Exception as exc:
            if not (lease.cancel_event.is_set() or (cancel is not None and cancel.is_set())):
                failure = exc
        finally:
            finished.set()
            watcher.join(timeout=1)
            if touched:
                notify("Восстанавливаем исходную сессию…")
                restore_error = restore_session(lease, initial)
    if failure:
        if restore_error:
            raise RuntimeError(f"{failure}. Ошибка восстановления сессии: {restore_error}") from failure
        raise failure
    return {"result": result, "reused": reused, "restore_error": restore_error}
