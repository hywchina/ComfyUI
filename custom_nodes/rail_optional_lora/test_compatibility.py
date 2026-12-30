import importlib.util
import json
import tempfile
import struct
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("rail_lora_compatibility", Path(__file__).with_name("compatibility.py"))
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)


class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.sha = "f" * 64
        self.base = {"__metadata__": {"rail.base_model": "flux2_klein_9b"}, "double_blocks.0.img_attn.proj.weight": {"shape": [4096, 4096]}}
        self.lora = {"__metadata__": {"ss_base_model_version": "flux2_klein_9b"},
                     "diffusion_model.double_blocks.0.img_attn.proj.lora_A.weight": {"shape": [16, 4096]},
                     "diffusion_model.double_blocks.0.img_attn.proj.lora_B.weight": {"shape": [4096, 16]}}

    def test_valid_architecture_and_dimensions(self):
        self.assertEqual(c.compatible(self.sha, self.base, self.lora), "flux2_klein_9b")

    def test_unknown_or_wrong_variant_is_not_guessed_from_name(self):
        for family in ("", "flux2_klein_4b", "flux2_klein_base_9b", "qwen_image_edit_2511"):
            self.lora["__metadata__"]["ss_base_model_version"] = family
            with self.assertRaises(ValueError):
                c.compatible(self.sha, self.base, self.lora)
        self.base["__metadata__"]["rail.base_model"] = "unregistered_architecture"
        self.lora["__metadata__"]["ss_base_model_version"] = "unregistered_architecture"
        with self.assertRaises(ValueError):
            c.compatible(self.sha, self.base, self.lora)

    def test_version_shape_unknown_layers_and_partial_pairs_rejected(self):
        self.lora["__metadata__"]["rail.base_sha256"] = "e" * 64
        with self.assertRaises(ValueError):
            c.compatible(self.sha, self.base, self.lora)
        del self.lora["__metadata__"]["rail.base_sha256"]
        self.base["double_blocks.0.img_attn.proj.weight"]["shape"] = [3072, 3072]
        with self.assertRaises(ValueError):
            c.compatible(self.sha, self.base, self.lora)
        del self.lora["diffusion_model.double_blocks.0.img_attn.proj.lora_B.weight"]
        with self.assertRaises(ValueError):
            c.lora_pairs(self.lora)

    def test_traversal_absolute_and_hidden_paths_rejected(self):
        for name in ("../x.safetensors", "/tmp/x", "a//x", "a/./x", "a\\x", ".hidden/x", "a\nx"):
            with self.assertRaises(ValueError):
                c.safe_relative(name)
        self.assertEqual(c.safe_relative("rail/样式.safetensors"), "rail/样式.safetensors")

    def test_hash_detects_replaced_tensor_data_with_same_header(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "x.safetensors"
            header = json.dumps({"x": {"shape": [1], "dtype": "F32", "data_offsets": [0, 4]}}).encode()
            path.write_bytes(struct.pack("<Q", len(header)) + header + b"1234")
            first = c.inspect_file(path)[0]
            path.write_bytes(struct.pack("<Q", len(header)) + header + b"5678")
            self.assertNotEqual(c.inspect_file(path)[0], first)

    def test_corrupt_tensor_size_is_not_offered_as_compatible(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "x.safetensors"
            header = json.dumps({"x": {"shape": [2], "dtype": "F32", "data_offsets": [0, 4]}}).encode()
            path.write_bytes(struct.pack("<Q", len(header)) + header + b"1234")
            with self.assertRaises(ValueError):
                c.inspect_file(path)


if __name__ == "__main__":
    unittest.main()
