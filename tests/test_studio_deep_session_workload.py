import re
import threading
import unittest

from engine import Cancelled
from model_studio.benchmarks.deep_session import measure_deep_session, resolve_deep_depth


class DeepSessionRuntime:
    backend = "llama.cpp"
    stream_timeout = 37
    thinking_end = 248069
    generated = (210, thinking_end, 211, 212)

    def __init__(self):
        self.calls = []
        self.closed = []
        self.request_count = 0
        self.cancel_at = None
        self.chunks = ("draft", "", "visible", " text")
        self.control_token = True
        self.failures = {}
        self.retention_response = "all"
        self.fact_cached_tokens = None

    def request(self, path, payload, timeout):
        self.request_count += 1
        if path == "/apply-template":
            messages = "\n".join(f"{message['role']}: {message.get('content') or ''}"
                                 for message in payload["messages"])
            return {"prompt": messages + "\n<|im_start|>assistant\n<think>"}
        if path == "/tokenize":
            if self.control_token and payload["content"] == "</think>" and payload.get("parse_special"):
                return {"tokens": [self.thinking_end]}
            return {"tokens": list(payload["content"].encode())}
        raise AssertionError(path)

    def planted_codes(self):
        history = bytes(self.calls[2]["prompt"]).decode()
        return list(re.finditer(r"\b[0-9a-f]{10}\b", history))

    def recall_chunks(self):
        codes = [match.group() for match in self.planted_codes()]
        concealed = " ".join(codes)
        if self.retention_response == "none":
            return (concealed, "", " ", "\n")
        if self.retention_response == "reasoning_only":
            return (concealed, " ", "unfinished", "")
        labelled = [f"{label}: {code}" for label, code in zip(("ALPHA", "BETA", "GAMMA"), codes)]
        if self.retention_response == "partial":
            wrong = "0" * 10 if codes[1] != "0" * 10 else "f" * 10
            labelled[1] = f"BETA: {wrong}"
        elif self.retention_response == "incorrect":
            labelled = ["No individual codes were found."]
        elif self.retention_response == "swapped":
            labelled = list(reversed(codes))
        elif self.retention_response == "early":
            labelled = labelled[:1]
        elif self.retention_response == "ambiguous":
            wrong = "0" * 10 if codes[0] != "0" * 10 else "f" * 10
            labelled[0] += f" or {wrong}"
        return (concealed, "", "\n".join(labelled), "")

    def stream(self, path, payload, stop, sse):
        if path != "/completion" or not sse:
            raise AssertionError(path)
        index = len(self.calls)
        self.calls.append(payload)
        accepted = len(payload["prompt"])
        cached = 512 if index else 0
        if index in (1, 3, 4):
            cached = len(self.calls[index - 1]["prompt"])
        if index == 4 and self.fact_cached_tokens is not None:
            cached = self.fact_cached_tokens
        chunks = self.recall_chunks() if index == 4 else self.chunks
        ids = self.generated
        if index == 4 and self.retention_response == "reasoning_only":
            ids = (210, 213, 211, 212)
        timing = {"prompt_n": accepted - cached, "cache_n": cached, "prompt_ms": 600,
                  "predicted_n": len(self.generated), "predicted_ms": 250, "predicted_per_second": 16}
        final = {"stop": True, "stop_type": "eos", "truncated": False,
                 "tokens_evaluated": accepted, "timings": timing}
        failure = self.failures.get(index)
        try:
            if self.cancel_at == index:
                stop.set()
            for i, (token, content) in enumerate(zip(ids, chunks), 1):
                yield {"content": content, "tokens": [token]}, i / 10
            if failure == "truncated":
                final["truncated"] = True
            elif failure == "missing_cache":
                timing.pop("cache_n")
            elif failure == "insufficient_cache":
                required = len(self.calls[2 if index in (3, 4) else 0]["prompt"])
                timing.update(cache_n=required - 1, prompt_n=accepted - required + 1)
            elif failure == "inconsistent_totals":
                timing["prompt_n"] += 1
            elif failure in ("missing_output_id", "optional_eos"):
                timing["predicted_n"] += 1
                final["stop_type"] = "eos" if failure == "optional_eos" else "limit"
            if failure != "missing_final":
                yield final, .9
        finally:
            self.closed.append(index)


class DeepSessionWorkloadTests(unittest.TestCase):
    def test_depth_reserves_one_sixteenth_and_caps_long_inputs(self):
        self.assertEqual(resolve_deep_depth(8739), 8192)
        self.assertEqual(resolve_deep_depth(32768), 30720)
        self.assertEqual(resolve_deep_depth(131072), 120 * 1024)
        self.assertEqual(resolve_deep_depth(1048576), 120 * 1024)
        with self.assertRaises(ValueError):
            resolve_deep_depth(8738)

    def test_cold_and_warm_requests_use_runtime_tokens_and_prove_cache_reuse(self):
        client = DeepSessionRuntime()
        progress = []
        result = measure_deep_session(client, "fixture", 16384, threading.Event(), progress.append)
        self.assertEqual(result["method"], "studio-deep-session-v2")
        self.assertEqual((result["base_depth"], result["deep_depth"]), (4096, 15360))
        self.assertGreaterEqual(len(progress), 5)
        rows = result["measurements"]
        self.assertEqual([row["tag"] for row in rows], ["cold-4096", "warm-4096", "cold-15360", "warm-15360"])
        samples = client.calls[:4]
        self.assertEqual([len(call["prompt"]) for call in samples[::2]], [4096, 15360])
        self.assertEqual({call["id_slot"] for call in client.calls}, {0})
        self.assertTrue(all(call["cache_prompt"] and call["return_tokens"] for call in client.calls))
        self.assertEqual([call["n_predict"] for call in samples], [96, 192, 96, 192])
        self.assertEqual(rows[2]["cached"], 512)
        for cold, warm in zip(samples[::2], samples[1::2]):
            continuation = len(cold["prompt"]) + len(client.generated)
            self.assertEqual(warm["prompt"][:continuation], cold["prompt"] + list(client.generated))
            self.assertGreater(len(warm["prompt"]), continuation)
        for row, depth in zip(rows[1::2], (4096, 15360)):
            self.assertGreaterEqual(row["cached"], depth)
            self.assertEqual(row["input"], row["processed"] + row["cached"])
            self.assertEqual(row["generated"], len(client.generated))
            self.assertAlmostEqual(row["first_token_s"], .1)
            self.assertAlmostEqual(row["first_visible_s"], .3)
            self.assertEqual(row["decode_tps"], 16)
            self.assertAlmostEqual(row["prompt_s"], .6)
        self.assertEqual(client.closed, [0, 1, 2, 3, 4])
        self.assertEqual(client.stream_timeout, 37)

    def test_fact_request_reuses_full_warm_prefix_and_keeps_fresh_codes_out_of_the_question(self):
        first = DeepSessionRuntime()
        other = DeepSessionRuntime()
        result = measure_deep_session(first, "fixture", 32768, threading.Event())
        measure_deep_session(other, "fixture", 32768, threading.Event())
        depth = result["deep_depth"]
        matches = first.planted_codes()
        self.assertEqual(len(matches), 3)
        codes = [match.group() for match in matches]
        self.assertEqual(len(set(codes)), 3)
        self.assertNotEqual(codes, [match.group() for match in other.planted_codes()])
        for code in codes:
            self.assertNotIn(code.encode(), bytes(first.calls[0]["prompt"]))
        self.assertLess(matches[0].start(), depth * .1)
        self.assertLess(abs(matches[1].start() - depth / 2), depth * .1)
        self.assertGreater(matches[2].start(), depth * .9)

        request = first.calls[4]
        prefix = first.calls[3]["prompt"] + list(first.generated)
        self.assertEqual(request["prompt"][:len(prefix)], prefix)
        question = bytes(request["prompt"][len(prefix):]).decode()
        self.assertIn("tool output", question.casefold())
        for label in ("ALPHA", "BETA", "GAMMA"):
            self.assertIn(label, question)
        self.assertFalse(any(code in question for code in codes))
        self.assertEqual(request["n_predict"], 512)
        self.assertLessEqual(len(request["prompt"]) + request["n_predict"], 32768)

        fact = result["fact_check"]
        self.assertEqual(fact["depth"], depth)
        self.assertEqual(fact["required"], 3)
        self.assertEqual(fact["found"], 3)
        self.assertEqual(fact["positions"], {"start": True, "middle": True, "end": True})
        self.assertIs(fact["visible_answer"], True)
        self.assertGreaterEqual(fact["cached"], depth)
        self.assertEqual(fact["input"], fact["processed"] + fact["cached"])

    def test_fact_check_scores_positions_in_visible_output_only(self):
        cases = (("none", False, (False, False, False)), ("reasoning_only", False, (False, False, False)),
                 ("incorrect", True, (False, False, False)),
                 ("partial", True, (True, False, True)), ("swapped", True, (False, True, False)),
                 ("early", True, (True, False, False)), ("ambiguous", True, (False, True, True)))
        for response, visible, positions in cases:
            with self.subTest(response=response):
                client = DeepSessionRuntime()
                client.retention_response = response
                fact = measure_deep_session(client, "fixture", 16384, threading.Event())["fact_check"]
                self.assertIs(fact["visible_answer"], visible)
                self.assertEqual(fact["found"], sum(positions))
                self.assertEqual(fact["positions"], dict(zip(("start", "middle", "end"), positions)))

    def test_fact_check_caps_generation_at_remaining_window_space(self):
        client = DeepSessionRuntime()
        context = 10000
        client.fact_cached_tokens = resolve_deep_depth(context)
        result = measure_deep_session(client, "fixture", context, threading.Event())
        request = client.calls[4]
        self.assertGreater(request["n_predict"], 0)
        self.assertLess(request["n_predict"], 512)
        self.assertLessEqual(len(request["prompt"]) + request["n_predict"], context)
        self.assertEqual(result["fact_check"]["cached"], result["deep_depth"])

    def test_missing_visible_text_does_not_forge_a_first_visible_time(self):
        client = DeepSessionRuntime()
        client.chunks = ("draft", "", " ", "\n")
        result = measure_deep_session(client, "fixture", 16384, threading.Event())
        self.assertTrue(all(row["first_token_s"] is not None for row in result["measurements"]))
        self.assertTrue(all(row["first_visible_s"] is None for row in result["measurements"]))

    def test_split_reasoning_boundary_is_detected_without_a_control_token(self):
        client = DeepSessionRuntime()
        client.control_token = False
        client.chunks = ("draft</thi", "nk>", "", "visible")
        result = measure_deep_session(client, "fixture", 16384, threading.Event())
        for row in result["measurements"]:
            self.assertAlmostEqual(row["first_visible_s"], .4)

    def test_continued_turn_allows_one_unstreamed_eos_but_rejects_missing_content_ids(self):
        for index in (0, 3):
            with self.subTest(index=index):
                client = DeepSessionRuntime()
                client.failures[index] = "optional_eos"
                result = measure_deep_session(client, "fixture", 16384, threading.Event())
                self.assertEqual(result["measurements"][index]["generated"], len(client.generated) + 1)
                start = len(client.calls[index]["prompt"])
                self.assertEqual(client.calls[index + 1]["prompt"][start:start + len(client.generated)],
                                 list(client.generated))

                client = DeepSessionRuntime()
                client.failures[index] = "missing_output_id"
                with self.assertRaises((RuntimeError, ValueError)):
                    measure_deep_session(client, "fixture", 16384, threading.Event())
                self.assertEqual(client.closed, list(range(index + 1)))

    def test_truncation_or_a_missing_final_event_rejects_the_workload(self):
        for index, failure in ((0, "truncated"), (0, "missing_final"), (4, "truncated"), (4, "missing_final")):
            with self.subTest(index=index, failure=failure):
                client = DeepSessionRuntime()
                client.failures[index] = failure
                with self.assertRaises((RuntimeError, ValueError)):
                    measure_deep_session(client, "fixture", 16384, threading.Event())
                self.assertEqual(client.closed, list(range(index + 1)))
                self.assertEqual(client.stream_timeout, 37)

    def test_warm_cache_requires_consistent_runtime_counters_and_depth(self):
        for index, failure in ((1, "missing_cache"), (1, "inconsistent_totals"), (3, "insufficient_cache"),
                               (4, "missing_cache"), (4, "insufficient_cache"), (4, "inconsistent_totals")):
            with self.subTest(index=index, failure=failure):
                client = DeepSessionRuntime()
                client.failures[index] = failure
                with self.assertRaises((RuntimeError, ValueError)):
                    measure_deep_session(client, "fixture", 16384, threading.Event())
                self.assertEqual(client.closed, list(range(index + 1)))

    def test_cancel_during_stream_does_not_run_later_probes(self):
        for request_index in (0, 4):
            with self.subTest(request_index=request_index):
                client = DeepSessionRuntime()
                client.cancel_at = request_index
                stop = threading.Event()
                with self.assertRaises((Cancelled, InterruptedError)):
                    measure_deep_session(client, "fixture", 16384, stop)
                self.assertTrue(stop.is_set())
                self.assertEqual(client.closed, list(range(request_index + 1)))
                self.assertEqual(client.stream_timeout, 37)

    def test_already_cancelled_workload_does_not_contact_runtime(self):
        client = DeepSessionRuntime()
        stop = threading.Event()
        stop.set()
        with self.assertRaises((Cancelled, InterruptedError)):
            measure_deep_session(client, "fixture", 16384, stop)
        self.assertEqual(client.request_count, 0)
        self.assertFalse(client.calls)
