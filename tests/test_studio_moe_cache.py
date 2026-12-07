from dataclasses import replace
import unittest

from model_studio.benchmarks.moe_cache import (expert_cache_mib, expert_cache_observed,
                                               expert_cache_variant, with_expert_cache_mib)
from model_studio.configuration import LaunchConfig


class ExpertCacheTests(unittest.TestCase):
    def setUp(self):
        self.args = ("-fa", "on", "--moe-cache-mib", "4096", "--jinja")
        self.config = LaunchConfig("model.gguf", executable="server.exe", extra_args=self.args)
        mib = 1024 ** 2
        self.gpu = {"name": "GPU", "total_bytes": 16 * 1024 * mib, "used_bytes": 13 * 1024 * mib}
        self.cache = {"device": "CUDA0", "capacity_mib": 4095.0, "host_experts_mib": 13312.0}

    def test_growth_uses_real_headroom_and_changes_only_the_existing_value(self):
        result = expert_cache_variant(self.config, telemetry={"gpus": [self.gpu]}, observed=[self.cache])
        self.assertEqual(result, replace(self.config, extra_args=("-fa", "on", "--moe-cache-mib", "5120", "--jinja")))
        self.assertEqual(expert_cache_mib(self.config.extra_args), 4096)
        self.assertEqual(with_expert_cache_mib(("--moe-cache-mib=4096", "--jinja"), 2048),
                         ("--moe-cache-mib=2048", "--jinja"))

    def test_growth_requires_identified_gpu_counters_and_cache(self):
        for gpus, observed in (([], [self.cache]), ([self.gpu, self.gpu], [self.cache]),
                               ([self.gpu], None), ([self.gpu], [{**self.cache, "device": "Vulkan0"}]),
                               ([{**self.gpu, "used_bytes": self.gpu["total_bytes"] * .9}], [self.cache]),
                               ([self.gpu], [{**self.cache, "host_experts_mib": 4300}])):
            with self.subTest(gpus=gpus, observed=observed):
                self.assertIsNone(expert_cache_variant(self.config, telemetry={"gpus": gpus}, observed=observed))

    def test_lower_cache_recovery_requires_an_existing_unambiguous_flag(self):
        self.assertEqual(expert_cache_variant(self.config, allocation_failed=True),
                         replace(self.config, extra_args=("-fa", "on", "--moe-cache-mib", "2048", "--jinja")))
        for args in ((), ("--moe-cache-mib", "0"), ("--moe-cache-mib",),
                     ("--moe-cache-mib", "4096", "--moe-cache-mib=8192")):
            with self.subTest(args=args):
                self.assertIsNone(expert_cache_variant(replace(self.config, extra_args=args), allocation_failed=True))
        self.assertIsNone(expert_cache_variant(replace(self.config, gpu_layers=0), allocation_failed=True))

    def test_evidence_uses_runtime_capacity_and_real_change(self):
        args = with_expert_cache_mib(self.args, 5120)
        self.assertTrue(expert_cache_observed(self.args, [self.cache]))
        self.assertFalse(expert_cache_observed(args, [self.cache]))
        self.assertFalse(expert_cache_observed(self.args, [self.cache], [self.cache]))
        self.assertTrue(expert_cache_observed(args, [{**self.cache, "capacity_mib": 5119}], [self.cache]))
