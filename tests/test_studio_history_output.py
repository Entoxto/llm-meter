import re
import threading
import unittest

from model_studio.benchmarks.adaptive_workload import measure_tool_context


class HistoryRuntime:
    backend = "llama.cpp"
    stream_timeout = 300
    thinking_end_id = 248069

    def __init__(self, chunks):
        self.chunks = chunks
        self.boundary_tokenization = None
        self.completion_request = None

    def request(self, path, payload, timeout):
        if path == "/apply-template":
            messages = "\n".join(message["content"] for message in payload["messages"])
            return {"prompt": messages + "\n<|im_start|>assistant\n<think>"}
        if path != "/tokenize":
            raise AssertionError(path)
        if payload["content"] == "</think>":
            self.boundary_tokenization = payload
            return {"tokens": [self.thinking_end_id]}
        return {"tokens": list(payload["content"].encode())}

    def stream(self, path, payload, stop, sse):
        if path != "/completion" or not sse:
            raise AssertionError(path)
        self.completion_request = payload
        prompt = bytes(payload["prompt"]).decode()
        codes = re.findall(r"Official audit record. \w+ code: (\w+)", prompt)
        for elapsed, chunk in enumerate(self.chunks, 1):
            content = chunk.get("content", "").replace("CODES", " ".join(codes))
            yield {**chunk, "content": content}, elapsed / 10
        length = len(payload["prompt"])
        yield {"stop": True, "truncated": False, "tokens_evaluated": length,
               "timings": {"prompt_n": length, "predicted_n": 20, "predicted_ms": 200,
                           "prompt_ms": 10}}, 1


class HistoryOutputTests(unittest.TestCase):
    def measure(self, chunks):
        runtime = HistoryRuntime(chunks)
        result = measure_tool_context(runtime, "fixture", 32768, threading.Event())
        self.assertTrue(runtime.boundary_tokenization["parse_special"])
        self.assertFalse(runtime.boundary_tokenization["add_special"])
        self.assertTrue(runtime.completion_request["return_tokens"])
        self.assertTrue(result["long_context"]["input_verified"])
        return result["long_context"]

    def test_control_token_with_empty_text_opens_visible_answer(self):
        proof = self.measure([{"content": "Hidden notes: CODES"},
                              {"tokens": [HistoryRuntime.thinking_end_id], "content": ""},
                              {"content": "CODES"}])
        self.assertTrue(proof["validated"])
        self.assertEqual(proof["facts_found"], 3)
        self.assertAlmostEqual(proof["first_useful_seconds"], .3)
        self.assertEqual(proof["answer_parser_version"], 2)
        self.assertTrue(proof["reasoning_ended"])
        self.assertTrue(proof["final_answer_seen"])

    def test_split_literal_end_tag_is_still_supported(self):
        proof = self.measure([{"content": "Hidden notes: CODES</th"},
                              {"content": "ink>\n"}, {"content": "CODES"}])
        self.assertTrue(proof["validated"])
        self.assertAlmostEqual(proof["first_useful_seconds"], .3)

    def test_codes_in_unclosed_reasoning_are_not_counted(self):
        proof = self.measure([{"content": "Hidden notes: CODES"}])
        self.assertFalse(proof["validated"])
        self.assertEqual(proof["facts_found"], 0)
        self.assertIsNone(proof["first_useful_seconds"])
        self.assertFalse(proof["reasoning_ended"])
        self.assertFalse(proof["final_answer_seen"])

    def test_end_of_reasoning_without_visible_answer_has_its_own_diagnostic(self):
        proof = self.measure([{"content": "Hidden notes: CODES"},
                              {"tokens": [HistoryRuntime.thinking_end_id]}])
        self.assertFalse(proof["validated"])
        self.assertTrue(proof["reasoning_ended"])
        self.assertFalse(proof["final_answer_seen"])
        self.assertIsNone(proof["first_useful_seconds"])
        self.assertIn("финальный ответ", proof["reason"])
