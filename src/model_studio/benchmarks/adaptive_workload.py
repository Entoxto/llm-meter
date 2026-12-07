"""Versioned task fixtures and observed metrics for adaptive tuning."""
from __future__ import annotations

import hashlib
from contextlib import contextmanager
import json
import re
import statistics
import threading
import time

from engine import Cancelled, Telemetry, gpu_summary, seconds, without_generation_timeout

METHOD = "studio-adaptive-v1"
DOCUMENT_METHOD = "studio-adaptive-v2:documents"
OPENCODE_METHOD = "studio-adaptive-v2:opencode"
LONG_TOOL_METHOD = "studio-adaptive-long-v2:opencode"
LEGACY_LONG_TOOL_METHOD = "studio-adaptive-long-v1:opencode"
FIRST_USEFUL_SECONDS = 30
TURN_SECONDS = 75
PRACTICAL_INPUTS = (4096, 8192, 16384)
LONG_PROTOCOL = "llama.cpp/apply-template+tokenize+completion"
MAX_OUTPUT = 512
READ_TOOL = {"type": "function", "function": {
    "name": "read_file", "description": "Read a file relative to the project root",
    "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
                   "required": ["path"], "additionalProperties": False}}}
ROUTE = "src/settings.py"
CHAT_FACTS = {
    "gateway port": "4317", "health path": "/healthz", "maximum retries": "3",
    "request timeout": "1800 ms", "cache ttl": "90 seconds", "worker count": "12",
    "payload format": "json", "queue name": "events_primary",
    "logging level": "warning", "region": "eu-central-2", "metrics port": "9218",
    "maximum payload": "256 kib",
}
CHAT_PROMPT = (
    "Summarize this deployment for the on-call engineer. Write exactly one line "
    "per setting using the same label, then a colon and its value. Use the "
    "order shown, with no prose before or after.\n"
    + "\n".join(f"{key}: {value}" for key, value in CHAT_FACTS.items())
)
CODE_PROMPT = (f"Use read_file to inspect {ROUTE}. Then answer with just the value "
               "of EXPORT_FORMAT. Do not guess its value.\n"
               "The following repository files are already available from earlier inspection.\n"
               + "\n".join(f"Path: src/{name}_{index}.py\n"
                           f"def resolve_{name}(request, registry):\n"
                           "    key = request.headers.get('x-project-id')\n"
                           "    entry = registry.lookup(key, active_only=True)\n"
                           f"    return entry.options.get('{name}', {index + 2})\n"
                           for index, name in enumerate(("router", "timeout", "codec", "retry",
                               "stream", "cache", "lookup", "worker", "export", "upload",
                               "backoff", "healthcheck", "telemetry", "storage", "auth"))))


def _inventory_text():
    return "".join(
        f"Storage report, section {index + 10}. Rack {index * 7 + 43} has "
        f"{index % 9 + 12} containers. Ticket {index * 13 + 154} lists "
        f"{index % 3 + 2} repairs. The listed reference {index * 21 + 82:X} "
        "is an inventory reference, not an official audit code.\n"
        for index in range(120)
    )


class InteractiveTimeout(TimeoutError):
    """A single interactive request exceeded its allowance."""


class _ResponseDeadline:
    def __init__(self, parent):
        self.parent = parent
        self.began = time.perf_counter()
        self.visible = False

    def _limit(self):
        return TURN_SECONDS if self.visible else FIRST_USEFUL_SECONDS

    def expired(self):
        return time.perf_counter() - self.began >= self._limit()

    def is_set(self):
        return self.parent.is_set() or self.expired()

    def note_visible(self, elapsed):
        if not self.visible and elapsed > FIRST_USEFUL_SECONDS:
            raise self.failure()
        self.visible = True

    def failure(self):
        if self.visible:
            return InteractiveTimeout(f"Ответ не завершился за {TURN_SECONDS} с")
        return InteractiveTimeout(f"Первый полезный ответ не появился за {FIRST_USEFUL_SECONDS} с")


@contextmanager
def _response_deadline(stop, enabled):
    guard = _ResponseDeadline(stop) if enabled else None
    try:
        yield guard
    except (Cancelled, InterruptedError) as exc:
        if guard and guard.expired() and not stop.is_set():
            raise guard.failure() from exc
        raise


def _chat(client, model, messages, stop, tools=None, *, reuse_prefix=False):
    """Use native streaming tool calls, preserving usage and time to visible output."""
    ollama = client.backend == "ollama"
    options = {"temperature": 0, "seed": 42}
    request = {"model": model, "messages": messages, "stream": True}
    if tools:
        request["tools"] = tools
    if ollama:
        request.update(truncate=False, keep_alive=client.keep_alive,
                       options={**options, "num_ctx": client.context, "num_predict": MAX_OUTPUT})
        if client.reasoning != "auto":
            request["think"] = client.reasoning == "on"
    else:
        request.update(**options, max_tokens=MAX_OUTPUT, cache_prompt=reuse_prefix,
                       stream_options={"include_usage": True})
    path = "/api/chat" if ollama else "/v1/chat/completions"
    began = time.perf_counter()
    first = None
    content, reasoning, calls = [], [], {}
    done, timing, usage, finish = False, {}, {}, None
    with _response_deadline(stop, bool(tools)) as guard:
        stream = client.stream(path, request, guard or stop, **({} if ollama else {"sse": True}))
        try:
            for part, elapsed in stream:
                if guard and guard.expired():
                    raise guard.failure()
                if part.get("error"):
                    raise RuntimeError(str(part["error"]))
                if ollama:
                    deltas = [part.get("message") or {}]
                    if part.get("done") is True:
                        done, timing, finish = True, part, part.get("done_reason")
                else:
                    if part.get("_stream_done"):
                        done = True
                        break
                    choices = part.get("choices") or []
                    deltas = [choice.get("delta") or {} for choice in choices]
                    for choice in choices:
                        finish = choice.get("finish_reason") or finish
                    usage = part.get("usage") or usage
                    timing = part.get("timings") or timing
                for delta in deltas:
                    thought = delta.get("thinking") or delta.get("reasoning_content") or delta.get("reasoning")
                    if isinstance(thought, str):
                        reasoning.append(thought)
                    if delta.get("content"):
                        content.append(delta["content"])
                        if first is None and (reuse_prefix or not tools) and delta["content"].strip():
                            if guard:
                                guard.note_visible(elapsed)
                            first = elapsed
                    for index, call in enumerate(delta.get("tool_calls") or []):
                        function = call.get("function") or {}
                        if first is None and (function.get("name") or function.get("arguments")):
                            if guard:
                                guard.note_visible(elapsed)
                            first = elapsed
                        target = calls.setdefault(call.get("index", index), {
                            "id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                        target["id"] += call.get("id") or ""
                        target["function"]["name"] += function.get("name") or ""
                        args = function.get("arguments", "")
                        target["function"]["arguments"] += json.dumps(args) if isinstance(args, dict) else args
                if ollama and done:
                    break
        finally:
            stream.close()
    if stop.is_set():
        raise InterruptedError("Замер остановлен")
    if not done:
        raise RuntimeError("Поток оборвался до итогового события runtime")
    if ollama:
        output = timing.get("eval_count")
        prompt = timing.get("prompt_eval_count")
        prefill = seconds(timing.get("prompt_eval_duration"), 1e9)
        decode = seconds(timing.get("eval_duration"), 1e9)
    else:
        output = usage.get("completion_tokens", timing.get("predicted_n"))
        prompt = usage.get("prompt_tokens")
        prefill = seconds(timing.get("prompt_ms"), 1000)
        decode = seconds(timing.get("predicted_ms"), 1000)
    return "".join(content), list(calls.values()), "".join(reasoning), {
        "tokens": output, "output_tokens": output, "prompt_tokens": prompt,
        "prompt_seconds": prefill, "generation_seconds": decode,
        "ttft_seconds": first, "wall_seconds": time.perf_counter() - began,
        "draft_n": timing.get("draft_n"), "draft_n_accepted": timing.get("draft_n_accepted"),
        "prompt_processed_tokens": timing.get("prompt_n"),
        "prompt_cached_tokens": (timing.get("prompt_eval_cached_count") if ollama else
                                 timing.get("cache_n", (usage.get("prompt_tokens_details") or {}).get("cached_tokens"))),
        "finish_reason": finish,
    }


def _interactive(client, model, goal, stop, index):
    messages = [{"role": "user", "content": CHAT_PROMPT if goal == "chat" else CODE_PROMPT}]
    text, calls, reasoning, turn = _chat(client, model, messages, stop, [READ_TOOL] if goal == "opencode" else None)
    if goal == "chat":
        expected = [f"{key}: {value}" for key, value in CHAT_FACTS.items()]
        lines = [line.strip(" -`*").casefold() for line in text.splitlines() if ":" in line]
        passed = not calls and expected == lines
        return [turn], {"validated": passed, "answer_verified": passed,
                        "facts_required": len(expected), "facts_found": sum(line in lines for line in expected),
                        "reason": "Проверка 12 полей сводки настроек" if passed
                        else "Сводка не сохранила все 12 полей в заданном порядке"}
    args = calls[0]["function"] if len(calls) == 1 else {}
    try:
        valid_call = (args.get("name") == "read_file"
                      and json.loads(args.get("arguments", "")) == {"path": ROUTE}
                      and (client.backend == "ollama" or bool(calls[0]["id"])))
    except (TypeError, ValueError):
        valid_call = False
    if not valid_call:
        return [turn], {"validated": False, "tool_call_verified": False,
                        "reason": "Не получен корректный вызов read_file с ожидаемым путём"}
    token = hashlib.sha256(f"{METHOD}:{index}".encode()).hexdigest()[:10]
    tool_result = {"role": "tool", "content": f'EXPORT_FORMAT = "{token}"'}
    if client.backend == "ollama":
        args["arguments"] = json.loads(args["arguments"])
        calls[0].pop("id")
        calls[0].pop("type")
        tool_result["tool_name"] = "read_file"
    else:
        tool_result["tool_call_id"] = calls[0]["id"]
    assistant = {"role": "assistant", "content": text, "tool_calls": calls}
    if reasoning:
        assistant["thinking" if client.backend == "ollama" else "reasoning_content"] = reasoning
    messages.extend([assistant, tool_result])
    text, calls, _, followup = _chat(client, model, messages, stop, [READ_TOOL], reuse_prefix=True)
    passed = not calls and re.fullmatch(r"[\s\W]*" + token + r"[\s\W]*", text) is not None
    cold, warm = turn["ttft_seconds"], followup["ttft_seconds"]
    responsive = cold is not None and warm is not None and max(cold, warm) <= FIRST_USEFUL_SECONDS
    return [turn, followup], {"validated": passed and responsive, "tool_call_verified": True,
                             "first_tool_seconds": cold, "first_tool_completed_seconds": turn["wall_seconds"],
                             "cached_followup_seconds": warm,
                             "followup_cached_tokens": followup["prompt_cached_tokens"],
                             "interactive_verified": responsive,
                             "answer_verified": passed,
                             "reason": "Проверены вызов read_file и ответ на основе результата инструмента" if passed
                             else "Ответ не извлёк значение из результата read_file"}


def _document(client, model, context, stop, index, *, tool_history=False, input_tokens=None):
    if client.backend != "llama.cpp":
        raise RuntimeError("Для доказательства полного входа нужен токенизатор llama.cpp")
    namespace = LONG_TOOL_METHOD if tool_history else DOCUMENT_METHOD
    codes = [hashlib.sha256(f"{namespace}:{index}:{label}".encode()).hexdigest()[:10]
             for label in ("ALPHA", "BETA", "GAMMA")]
    records = [f"\nOfficial audit record. {label} code: {code}.\n"
               for label, code in zip(("ALPHA", "BETA", "GAMMA"), codes)]
    query = ("Copy the official ALPHA, BETA and GAMMA codes, in that order. "
             "Output only the three codes separated by spaces.")
    prepare_until = time.perf_counter() + 15 if tool_history else None

    def prepare_timeout():
        if prepare_until is None:
            return 15
        remaining = prepare_until - time.perf_counter()
        if remaining <= 0:
            raise InteractiveTimeout("Подготовка тестовой истории заняла больше 15 с")
        return remaining

    def tokenize(text, *, add_special=False, parse_special=False):
        if stop.is_set():
            raise InterruptedError("Проверка длинного входа остановлена")
        ids = client.request("/tokenize", {"model": model, "content": text,
                             "add_special": add_special, "parse_special": parse_special,
                             "with_pieces": False}, timeout=prepare_timeout()).get("tokens")
        if not isinstance(ids, list) or not ids or any(type(t) is not int for t in ids):
            raise RuntimeError("Runtime не вернул токены длинного входа")
        return ids

    filler = _inventory_text()
    if tool_history:
        filler = "\n".join(f"src/modules/service_{i}.py: inspect() resolves request {i * 3}; "
                           f"test_service_{i}: status=passed, digest_ref={i * 31 + 79:X}"
                           for i in range(220)) + "\n"

    def rendered(characters):
        if stop.is_set():
            raise InterruptedError("Проверка длинного входа остановлена")
        padding = (filler * (characters // len(filler) + 1))[:characters]
        middle = len(padding) // 2
        material = records[0] + padding[:middle] + records[1] + padding[middle:] + records[2]
        request = {"model": model}
        if tool_history:
            request["tools"] = [READ_TOOL]
            request["messages"] = [
                {"role": "user", "content": "Inspect the repository audit log."},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "call_audit", "type": "function",
                     "function": {"name": "read_file", "arguments": '{"path":"audit.log"}'}}]},
                {"role": "tool", "tool_call_id": "call_audit", "content": material},
                {"role": "user", "content": query},
            ]
        else:
            request["messages"] = [{"role": "user", "content": material + "\n" + query}]
        prompt = client.request("/apply-template", request, timeout=prepare_timeout()).get("prompt")
        if not isinstance(prompt, str) or any(record.strip() not in prompt for record in records):
            raise RuntimeError("Шаблон чата не вернул полный запрос с проверочными метками")
        return (tokenize(prompt, add_special=True, parse_special=True),
                prompt.rfind("<think>") > prompt.rfind("</think>"))

    target = context - MAX_OUTPUT - 32
    if input_tokens is not None:
        target = min(target, input_tokens)
    empty = len(rendered(0)[0])
    if target - empty < 256:
        raise ValueError("Недостаточно места для проверки длинного входа")
    density = len(tokenize(filler)) / len(filler)
    size = int((target - empty) / density)
    for _ in range(5):
        prompt, in_reasoning = rendered(size)
        if int(target * .97) <= len(prompt) <= target:
            break
        size = max(1, int(size * (target - empty) / max(1, len(prompt) - empty) * .99))
    else:
        raise RuntimeError("Не удалось подобрать размер длинного входа под шаблон чата")
    # Native completion can omit control tokens from text while exposing their IDs.
    closing_ids = tokenize("</think>", parse_special=True) if in_reasoning else []
    closing_token = closing_ids[0] if len(closing_ids) == 1 else None
    started = time.perf_counter()
    with _response_deadline(stop, tool_history) as guard:
        stream = client.stream("/completion", {"model": model, "prompt": prompt,
                               "temperature": 0, "seed": 42, "cache_prompt": False,
                               "n_predict": MAX_OUTPUT, "return_tokens": True, "stream": True}, guard or stop, sse=True)
        answer, first, final = [], None, None
        reasoning_tail = ""
        try:
            for part, elapsed in stream:
                if guard and guard.expired():
                    raise guard.failure()
                if part.get("error"):
                    raise RuntimeError(str(part["error"]))
                piece = part.get("content") or ""
                if in_reasoning:
                    pending = reasoning_tail + piece
                    _, separator, piece = pending.partition("</think>")
                    hidden_close = closing_token is not None and part.get("tokens") == [closing_token]
                    in_reasoning = not (separator or hidden_close)
                    reasoning_tail = pending[-7:] if in_reasoning else ""
                if piece:
                    answer.append(piece)
                    if first is None and piece.strip():
                        if guard:
                            guard.note_visible(elapsed)
                        first = elapsed
                if part.get("stop") is True:
                    final = part
                    break
        finally:
            stream.close()
    if stop.is_set():
        raise InterruptedError("Проверка документа остановлена")
    if final is None:
        raise RuntimeError("Поток документа оборвался до итоговых счётчиков")
    timing = final.get("timings") or {}
    processed, accepted, count = timing.get("prompt_n"), final.get("tokens_evaluated"), timing.get("predicted_n")
    output = re.sub(r"<think>.*?</think>", "", "".join(answer), flags=re.DOTALL).strip()
    found_codes = re.findall(r"\b[0-9a-f]{10}\b", output.casefold())
    extraction_ok = found_codes == codes
    full = (final.get("truncated") is False and accepted == len(prompt)
            and processed == len(prompt) and type(count) is int and count > 0
            and accepted + count <= context)
    if not full:
        reason = "Проверка полного входа не пройдена"
    elif extraction_ok:
        reason = "Все три факта извлечены из начала, середины и конца документа"
    elif in_reasoning:
        reason = "Поток завершился до подтверждённого окончания рассуждений"
    elif not output:
        reason = "Модель не выдала видимый финальный ответ"
    else:
        reason = "Модель не извлекла все три факта в заданном формате"
    proof = {"validated": full and extraction_ok, "usefulness_verified": full and extraction_ok,
             "extraction_verified": extraction_ok, "input_verified": full,
             "requested_context": context, "requested_input_tokens": target, "tokenized_input": len(prompt),
             "first_useful_seconds": first,
             "first_useful_limit_seconds": FIRST_USEFUL_SECONDS if tool_history else None,
             "answer_parser_version": 2,
             "reasoning_ended": not in_reasoning if closing_ids else None,
             "final_answer_seen": bool(output),
             "prompt_protocol": LONG_PROTOCOL,
             "reported_prompt_tokens": accepted, "accepted_tokens": accepted if full else None,
             "output_tokens": count, "facts_required": len(codes),
             "facts_found": sum(code in found_codes for code in codes),
             "reason": reason}
    return [{"tokens": count, "output_tokens": count, "prompt_tokens": accepted,
             "prompt_processed_tokens": processed, "prompt_cached_tokens": timing.get("cache_n"),
             "prompt_seconds": seconds(timing.get("prompt_ms"), 1000),
             "generation_seconds": seconds(timing.get("predicted_ms"), 1000),
             "ttft_seconds": first, "wall_seconds": time.perf_counter() - started,
             "draft_n": timing.get("draft_n"), "draft_n_accepted": timing.get("draft_n_accepted")}], proof


@contextmanager
def _gpu_during_workload(client):
    samples = []
    telemetry = Telemetry(client)
    if not getattr(client, "local", False) or not telemetry.smi:
        yield samples
        return
    done = threading.Event()

    def sample_until_done():
        while not done.is_set():
            sample = {"gpus": [], "errors": []}
            telemetry.sample_devices(sample)
            samples.append(sample)
            done.wait(1)

    worker = threading.Thread(target=sample_until_done, daemon=True)
    worker.start()
    try:
        yield samples
    finally:
        done.set()
        worker.join()


def measure(client, model, goal, context, runs, stop):
    """Return real per-turn counters and goal proof in the standard result structure."""
    measured, proofs = [], []
    with without_generation_timeout(client), _gpu_during_workload(client) as samples:
        for index in range(runs):
            if stop.is_set():
                raise InterruptedError("Замер остановлен")
            turns, proof = (_document(client, model, context, stop, index) if goal == "documents"
                            else _interactive(client, model, goal, stop, index))
            proofs.append(proof)
            row = {"index": index + 1, "turns": turns, "ttft_seconds": turns[0]["ttft_seconds"]}
            for key in ("tokens", "generation_seconds", "prompt_seconds", "wall_seconds", "draft_n",
                        "draft_n_accepted", "prompt_tokens", "prompt_processed_tokens", "prompt_cached_tokens"):
                values = [turn.get(key) for turn in turns]
                row[key] = sum(values) if all(type(value) in (int, float) for value in values) else None
            row["output_tokens"] = row["tokens"]
            row["scenario_seconds"] = row["wall_seconds"]
            if row["tokens"] and row["generation_seconds"]:
                row["tokens_per_second"] = row["tokens"] / row["generation_seconds"]
            measured.append(row)
    summary = {"median_scenario_seconds": statistics.median(row["wall_seconds"] for row in measured)}
    for field in ("prompt_seconds", "generation_seconds"):
        values = [row[field] for row in measured]
        if all(value is not None for value in values):
            summary["total_prefill_seconds" if field == "prompt_seconds" else "total_decode_seconds"] = sum(values)
    decode_rates = [row["tokens_per_second"] for row in measured if "tokens_per_second" in row]
    if decode_rates:
        summary["median_tokens_per_second"] = statistics.median(decode_rates)
        summary["median_decode_tps"] = summary["median_tokens_per_second"]
    ttfts = [row["ttft_seconds"] for row in measured if row["ttft_seconds"] is not None]
    if ttfts:
        summary["median_ttft_seconds"] = statistics.median(ttfts)
    prompt_sizes = [turn["prompt_tokens"] for row in measured for turn in row["turns"]
                    if type(turn.get("prompt_tokens")) is int and turn["prompt_tokens"] > 0]
    evidence = {**proofs[-1], "method": METHOD, "validated": all(p["validated"] for p in proofs),
                "checks": proofs, "max_reported_input_tokens": max(prompt_sizes, default=None)}
    if goal == "documents":
        for key in ("input_verified", "extraction_verified", "usefulness_verified"):
            evidence[key] = all(p[key] for p in proofs)
    return {"status": "completed", "runs": measured, "method": DOCUMENT_METHOD if goal == "documents" else OPENCODE_METHOD if goal == "opencode" else f"{METHOD}:{goal}",
            "requested_runs": runs, "requested_tokens_per_run": 1,
            "options": {"temperature": 0, "seed": 42, "max_output_tokens": MAX_OUTPUT},
            "runtime_model_id": model, "summary": summary, "goal_evidence": evidence,
            "measured_gpu_summary": gpu_summary(samples)}


def measure_tool_context(client, model, context, stop, *, input_tokens=PRACTICAL_INPUTS[0]):
    """Check retention of a long tool result, independently of tool-call timing."""
    with without_generation_timeout(client), _gpu_during_workload(client) as samples:
        turns, proof = _document(client, model, context, stop, input_tokens, tool_history=True, input_tokens=input_tokens)
    turn = turns[0]
    if turn["tokens"] and turn["generation_seconds"]:
        turn["tokens_per_second"] = turn["tokens"] / turn["generation_seconds"]
    return {"status": "completed", "runs": turns, "method": LONG_TOOL_METHOD,
            "requested_runs": 1, "requested_tokens_per_run": 1, "runtime_model_id": model,
            "long_context": proof, "summary": {"median_scenario_seconds": turn["wall_seconds"]},
            "measured_gpu_summary": gpu_summary(samples)}
