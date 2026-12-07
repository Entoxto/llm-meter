"""Compare decode on the same cached follow-up at two occupied context depths."""
from __future__ import annotations

from contextlib import closing
import math
import re
import secrets

from engine import Cancelled, without_generation_timeout
from .adaptive_workload import READ_TOOL


LEGACY_DEEP_SESSION_METHOD = "studio-deep-session-v1"
DEEP_SESSION_METHOD = "studio-deep-session-v2"
BASE_DEPTH = 4096
MAX_DEPTH = 120 * 1024
_MATERIAL_MARKER = "SYNTHETICFILELINEANCHOR"
_ANSWER_MARKER = "SYNTHETICPREVIOUSANSWER"
_FOLLOWUP = ("Write a 200-word checklist for maintaining a Python repository. "
             "Start with the first concrete action.")
_FACT_LABELS = ("ALPHA", "BETA", "GAMMA")
_POSITIONS = ("start", "middle", "end")
_RECALL = ("Look back at the original tool output from audit.log. "
           "Give the official audit codes for ALPHA, BETA and GAMMA. "
           "Use one line per record: label, then its code. Use ? for an unknown code.")


def _found_positions(answer, codes):
    """Score each labelled answer independently. Ambiguous values do not earn credit."""
    split = re.split(r"\b(ALPHA|BETA|GAMMA)\b", answer.upper())
    code_pattern = r"\b[0-9A-F]{10}\b"
    values = {label: [] for label in _FACT_LABELS}
    for label, fragment in zip(split[1::2], split[2::2]):
        values[label].extend(re.findall(code_pattern, fragment))
    if len(split) == 1:
        ordered = re.findall(code_pattern, split[0])
        if len(ordered) == len(codes):
            values = {label: [value] for label, value in zip(_FACT_LABELS, ordered)}
    return {position: values[label] == [code.upper()] for position, label, code in zip(_POSITIONS, _FACT_LABELS, codes)}


def resolve_deep_depth(context):
    """Reserve generation space and cap prefill cost on million-token profiles."""
    depth = min(context * 15 // 16, MAX_DEPTH)
    if depth < BASE_DEPTH * 2:
        raise ValueError("Для сравнения нужно окно, в котором поместится история от 8K токенов.")
    return depth


def _completion(client, model, prompt, tag, output_limit, thinking, close_id, stop, *, min_cached=0, continue_turn=False):
    payload = {"prompt": prompt, "id_slot": 0, "model": model, "n_predict": output_limit,
               "cache_prompt": True, "stream": True, "return_tokens": True, "temperature": 0, "seed": 42}
    generated_ids = []
    first_token = first_visible = final = None
    reasoning_tail = ""
    visible_parts = []
    with closing(client.stream("/completion", payload, stop, sse=True)) as stream:
        for part, elapsed in stream:
            ids = part.get("tokens") or []
            generated_ids.extend(ids)
            piece = part.get("content") or ""
            if first_token is None and (ids or piece):
                first_token = elapsed
            if thinking:
                # The runtime can suppress control-token text while returning its token ID.
                pending = reasoning_tail + piece
                if close_id in ids or "</think>" in pending:
                    thinking = False
                    piece = pending.partition("</think>")[2]
                else:
                    reasoning_tail = pending[-7:]
                    piece = ""
            if first_visible is None and piece.strip():
                first_visible = elapsed
            visible_parts.append(piece)
            if part.get("stop"):
                final = part
                break
    if stop.is_set():
        raise Cancelled()
    if not final or final.get("truncated") is not False or final.get("tokens_evaluated") != len(prompt):
        raise RuntimeError("Сервер не подтвердил обработку полного входа.")
    timing = final.get("timings") or {}
    processed = timing.get("prompt_n")
    cached = timing.get("cache_n")
    if (type(processed) is not int or type(cached) is not int or min(processed, cached) < 0
            or processed + cached != len(prompt)):
        raise RuntimeError("Сервер не подтвердил, сколько токенов обработано и сколько взято из кэша.")
    if cached < min_cached:
        raise RuntimeError(f"Сервер взял из кэша {cached} токенов. Для сравнения требуется {min_cached}.")
    count = timing.get("predicted_n")
    speed = timing.get("predicted_per_second")
    prompt_ms = timing.get("prompt_ms")
    if (type(count) is not int or count < 1 or not generated_ids
            or not isinstance(speed, (int, float)) or not math.isfinite(speed) or speed <= 0
            or not isinstance(prompt_ms, (int, float)) or not math.isfinite(prompt_ms) or prompt_ms < 0):
        raise RuntimeError("Сервер не вернул токены ответа или корректные счётчики времени.")
    if continue_turn and len(generated_ids) != count:
        # A stopping token can be counted without being included in visible SSE events.
        ended = final.get("stop_type") in ("eos", "word") or final.get("stopped_eos") is True
        if not (ended and len(generated_ids) == count - 1):
            raise RuntimeError("Сервер вернул неполную последовательность токенов первого ответа.")
    return {"tag": tag, "input": len(prompt), "processed": processed, "cached": cached,
            "generated": count, "prompt_s": prompt_ms / 1000, "decode_tps": speed,
            "first_token_s": first_token, "first_visible_s": first_visible, "wall_s": elapsed}, generated_ids, "".join(visible_parts)


def measure_deep_session(client, model, config_context, stop, progress=None):
    """Measure decode first, then ask for three records from the same resident deep history."""
    deep = resolve_deep_depth(config_context)

    def request(path, payload):
        if stop.is_set():
            raise Cancelled()
        return client.request(path, payload, timeout=30)

    def token(text, special=False):
        return request("/tokenize", {"content": text, "add_special": False, "parse_special": special})["tokens"]

    def template(messages):
        return request("/apply-template", {"model": model, "messages": messages, "tools": [READ_TOOL]})["prompt"]

    def segments(messages, marker):
        result = template(messages)
        if result.count(marker) != 1:
            raise RuntimeError("Шаблон чата не сохранил контрольную метку подготовки истории.")
        return result.split(marker)

    intro, suffix = segments([
        {"role": "user", "content": "Inspect this project inventory and wait for my next request."},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "call_audit", "type": "function",
         "function": {"name": "read_file", "arguments": '{"path":"audit.log"}'}}]},
        {"role": "tool", "tool_call_id": "call_audit", "content": _MATERIAL_MARKER},
        {"role": "user", "content": "Acknowledge this inventory by replying only READY."},
    ], _MATERIAL_MARKER)
    def followup(question):
        return segments([{"role": "user", "content": "Previous request."},
                         {"role": "assistant", "content": _ANSWER_MARKER},
                         {"role": "user", "content": question}], _ANSWER_MARKER)[1]

    follow = followup(_FOLLOWUP)
    recall = followup(_RECALL)
    recall_ids = token(recall, True)
    before, after, follow_ids = token(intro, True), token(suffix, True), token(follow, True)
    if not follow_ids or len(before) + len(after) >= BASE_DEPTH:
        raise RuntimeError("Шаблон чата не помещается в короткую контрольную историю.")
    close_ids = token("</think>", True)
    close_id = close_ids[0] if len(close_ids) == 1 else None
    inventory = token("".join(f"src/modules/service_{i}.py: status=passed, cases={i % 17 + 1}, ref={i * 31 + 79:X}\n"
                              for i in range(6000)))
    if not inventory:
        raise RuntimeError("Токенизатор вернул пустую инструментальную историю.")
    material = inventory * math.ceil(deep / len(inventory))
    codes = [f"{n:010x}" for n in secrets.SystemRandom().sample(range(1 << 40), 3)]
    markers = [token(f"\nOfficial audit record. {label} code: {value}.\n")
               for label, value in zip(_FACT_LABELS, codes)]
    if not all(markers) or not recall_ids:
        raise RuntimeError("Не удалось подготовить контрольные записи и вопрос о них.")
    rows = []
    with without_generation_timeout(client):
        for depth in (BASE_DEPTH, deep):
            if progress:
                progress(f"Чтение истории · {depth:,} токенов".replace(",", " "))
            room = depth - len(before) - len(after)
            if depth == deep:
                filler = room - sum(map(len, markers))
                if filler < 3:
                    raise ValueError("В истории недостаточно места для трёх разнесённых записей.")
                midpoint = filler // 2
                history = markers[0] + material[:midpoint] + markers[1] + material[midpoint:filler] + markers[2]
            else:
                history = material[:room]
            prompt = before + history + after
            cold, ids, _ = _completion(client, model, prompt, f"cold-{depth}", 96,
                                       suffix.rfind("<think>") > suffix.rfind("</think>"), close_id, stop, continue_turn=True)
            if ids[-1] == follow_ids[0]:
                ids = ids[:-1]
            if progress:
                progress(f"Ответ с историей в кэше · {depth:,} токенов".replace(",", " "))
            follow_prompt = prompt + ids + follow_ids
            if len(follow_prompt) + 192 > config_context:
                raise ValueError("После применения шаблона в окне недостаточно места для контрольного ответа.")
            warm, warm_ids, _ = _completion(client, model, follow_prompt, f"warm-{depth}", 192,
                                            follow.rfind("<think>") > follow.rfind("</think>"), close_id, stop,
                                            min_cached=depth, continue_turn=depth == deep)
            rows.extend([cold, warm])
        if progress:
            progress("Поиск трёх фактов в загруженной истории")
        if warm_ids[-1] == recall_ids[0]:
            warm_ids = warm_ids[:-1]
        recall_prompt = follow_prompt + warm_ids + recall_ids
        budget = min(512, config_context - len(recall_prompt))
        if budget < 64:
            raise ValueError("В контексте не осталось места для ответа о контрольных фактах.")
        measured, _, answer = _completion(client, model, recall_prompt, f"facts-{deep}", budget,
                                          recall.rfind("<think>") > recall.rfind("</think>"), close_id, stop,
                                          min_cached=deep)
    positions = _found_positions(answer, codes)
    facts = {"depth": deep, "required": len(codes), "found": sum(positions.values()), "positions": positions,
             "visible_answer": bool(answer.strip()), **{key: measured[key] for key in ("input", "cached", "processed", "wall_s")}}
    return {"method": DEEP_SESSION_METHOD, "measurements": rows, "base_depth": BASE_DEPTH, "deep_depth": deep, "fact_check": facts}
