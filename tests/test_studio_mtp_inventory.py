"""Static MTP evidence must come from the GGUF directory, not its name."""

from pathlib import Path
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from inventory import gguf_metadata, scan_gguf
from model_studio.catalog import Catalog
from model_studio.storage import Store


def _string(value):
    raw = value.encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw


def _gguf(path, *, architecture="qwen35", head=True, omit=None, heads=1):
    metadata = [("general.architecture", 8, architecture),
                (f"{architecture}.block_count", 4, 2),
                (f"{architecture}.nextn_predict_layers", 4, heads)]
    names = []
    if head:
        suffixes = ["attn_output", "attn_q_norm", "attn_k_norm", "attn_q", "attn_k", "attn_v",
                    "nextn.eh_proj", "nextn.enorm", "nextn.hnorm"]
        if architecture == "qwen4exp":
            suffixes += ["nextn.hc_head_norm", "nextn.hc_head_down", "nextn.hc_head_up",
                         "hc_attn_norm", "hc_attn_up", "hc_attn_down_inject",
                         "hc_ffn_norm", "hc_ffn_up", "hc_ffn_down_inject",
                         "indexer.q_norm", "indexer.k_norm", "indexer.q_proj", "indexer.k_proj",
                         "ffn_gate_inp", "ffn_gate_exps", "ffn_up_exps", "ffn_down_exps",
                         "ffn_gate_inp_shexp", "ffn_gate_shexp", "ffn_up_shexp", "ffn_down_shexp"]
        else:
            suffixes += ["attn_norm", "post_attention_norm", "ffn_gate", "ffn_down", "ffn_up"]
        names = [f"blk.1.{suffix}.weight" for suffix in suffixes if f"{suffix}.weight" != omit]
    data = b"GGUF" + struct.pack("<IQQ", 3, len(names), len(metadata))
    for key, kind, value in metadata:
        data += _string(key) + struct.pack("<I", kind)
        data += _string(value) if kind == 8 else struct.pack("<I", value)
    for name in names:
        data += _string(name) + struct.pack("<IQIQ", 1, 1, 0, 0)
    path.write_bytes(data)


class MtpInventoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_supported_qwen35_head_is_persisted_as_model_evidence(self):
        path = self.root / "ordinary-name.gguf"
        _gguf(path)
        metadata = gguf_metadata(path)
        self.assertEqual(metadata["mtp_model_status"], "supported")
        self.assertEqual(metadata["mtp_model_evidence"]["head_block"], 1)
        self.assertTrue(metadata["mtp_model_evidence"]["required_tensors_present"])
        store = Store(self.root / "studio.db")
        row = Catalog(store).scan({"model_dirs": [str(self.root)]})[0]
        self.assertEqual(row["mtp_model_status"], "supported")
        self.assertEqual(store.models()[0]["mtp_model_evidence"], metadata["mtp_model_evidence"])

    def test_metadata_without_head_and_missing_required_tensor_are_unsupported(self):
        for suffix, options in (("metadata", {"head": False}),
                                ("incomplete", {"omit": "nextn.eh_proj.weight"})):
            with self.subTest(suffix=suffix):
                path = self.root / f"MTP-{suffix}.gguf"
                _gguf(path, **options)
                result = gguf_metadata(path)
                self.assertEqual(result["mtp_model_status"], "unsupported")
                self.assertFalse(result["mtp_model_evidence"]["required_tensors_present"])

    def test_qwen4_requires_its_single_complete_mtp_block(self):
        path = self.root / "irrelevant-name.gguf"
        for options, status in (
            ({}, "supported"),
            ({"omit": "nextn.hc_head_up.weight"}, "unsupported"),
            ({"omit": "ffn_down_exps.weight"}, "unsupported"),
            ({"heads": 0}, "unsupported"),
            ({"heads": 2}, "unsupported"),
        ):
            with self.subTest(options=options):
                _gguf(path, architecture="qwen4exp", **options)
                metadata = gguf_metadata(path)
                self.assertEqual(metadata["mtp_model_status"], status)
                self.assertEqual(metadata["mtp_model_evidence"]["required_tensors_present"],
                                 status == "supported")

    def test_unknown_architecture_does_not_inherit_qwen35_tensor_rule(self):
        path = self.root / "other.gguf"
        _gguf(path, architecture="other")
        self.assertEqual(gguf_metadata(path)["mtp_model_status"], "unknown")

    def test_malformed_directory_stays_unknown_in_scan(self):
        path = self.root / "broken.gguf"
        _gguf(path)
        path.write_bytes(path.read_bytes()[:-8])
        row = scan_gguf([str(self.root)])[0][0]
        self.assertEqual(row.get("mtp_model_status", "unknown"), "unknown")
        self.assertIn("error", row)
