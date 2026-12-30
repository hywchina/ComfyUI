"""Run with the ComfyUI Python environment; uses tiny CPU models and real loaders."""
import importlib.util
import copy
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path


class AdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if importlib.util.find_spec("torch") is None:
            raise unittest.SkipTest("Requires the ComfyUI Python environment")
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        import torch
        import comfy.model_patcher
        import comfy.sd
        import folder_paths
        import server
        from safetensors.torch import save_file

        cls.torch, cls.save_file, cls.comfy = torch, staticmethod(save_file), comfy
        cls.folder_paths = folder_paths
        previous = getattr(server.PromptServer, "instance", None)
        server.PromptServer.instance = types.SimpleNamespace(
            routes=types.SimpleNamespace(post=lambda _: lambda fn: fn))
        path = Path(__file__).with_name("__init__.py")
        spec = importlib.util.spec_from_file_location("rail_lora_adapter_tests", path,
                                                    submodule_search_locations=[str(path.parent)])
        cls.module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = cls.module
        try:
            spec.loader.exec_module(cls.module)
        finally:
            server.PromptServer.instance = previous

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        original = copy.deepcopy(self.folder_paths.folder_names_and_paths)
        self.addCleanup(lambda: self.folder_paths.folder_names_and_paths.update(original))
        for category in ("diffusion_models", "text_encoders", "loras"):
            self.folder_paths.add_model_folder_path(category, self.directory.name)

    def settings(self, category, base_weights, stem):
        torch = self.torch
        base = self.root / "base.safetensors"
        lora = self.root / "adapter.safetensors"
        metadata = {"rail.base_model": "test_native"}
        self.save_file(base_weights, str(base), metadata=metadata)
        self.save_file({stem + ".lora_A.weight": torch.ones(2, 4),
                        stem + ".lora_B.weight": torch.ones(4, 2)}, str(lora), metadata=metadata)
        base_sha = self.module.inspect_file(base)[0]
        known = self.module.compatible.__globals__["KNOWN_BASES"]
        known[base_sha] = "test_native"
        self.addCleanup(lambda: known.pop(base_sha, None))
        return json.dumps({"name": lora.name, "base": base.name, "category": category,
                           "baseFingerprint": base_sha,
                           "sha256": self.module.inspect_file(lora)[0], "strength": 0.7})

    def model(self):
        torch = self.torch
        model = torch.nn.Module()
        model.diffusion_model = torch.nn.Module()
        model.diffusion_model.proj = torch.nn.Linear(4, 4, bias=False)
        model.model_config = types.SimpleNamespace(unet_config={})
        return self.comfy.model_patcher.ModelPatcher(model, torch.device("cpu"), torch.device("cpu"))

    def test_model_and_context_clone_without_mutating_original(self):
        model = self.model()
        settings = self.settings("diffusion_models", model.model.state_dict(), "diffusion_model.proj")
        clone = self.module.RailModelLora().apply(model, settings)[0]
        self.assertEqual(len(clone.patches), 1)
        self.assertEqual(model.patches, {})
        original = model.model.diffusion_model.proj.weight.detach().clone()
        patched = self.module.comfy.lora.calculate_weight(clone.patches["diffusion_model.proj.weight"], original.clone(), "diffusion_model.proj.weight")
        self.assertFalse(self.torch.equal(original, patched))
        context = {"model": model, "positive": "original conditioning"}
        next_context, next_model = self.module.RailContextLora().apply(context, settings)
        self.assertIs(context["model"], model)
        self.assertIs(next_context["model"], next_model)
        self.assertEqual(next_context["positive"], context["positive"])
        self.assertEqual(len(next_model.patches), 1)

    def test_clip_native_mapping_and_changed_file_rejection(self):
        torch = self.torch
        clip = self.comfy.sd.CLIP(no_init=True)
        clip.cond_stage_model = torch.nn.Module()
        clip.cond_stage_model.encoder = torch.nn.Module()
        clip.cond_stage_model.encoder.transformer = torch.nn.Module()
        clip.cond_stage_model.encoder.transformer.proj = torch.nn.Linear(4, 4, bias=False)
        clip.patcher = self.comfy.model_patcher.ModelPatcher(clip.cond_stage_model, torch.device("cpu"), torch.device("cpu"))
        clip.tokenizer = None
        clip.layer_idx = None
        clip.tokenizer_options = {}
        clip.use_clip_schedule = False
        clip.apply_hooks_to_conds = None
        settings = self.settings("text_encoders", {"proj.weight": clip.cond_stage_model.encoder.transformer.proj.weight.detach()}, "text_encoders.proj")
        clone = self.module.RailClipLora().apply(clip, settings)[0]
        self.assertEqual(len(clone.patcher.patches), 1)
        self.assertEqual(clip.patcher.patches, {})
        bad = {**json.loads(settings), "sha256": "0" * 64}
        with self.assertRaisesRegex(ValueError, "changed"):
            self.module.RailClipLora().apply(clip, json.dumps(bad))

    def test_hypir_peft_preserves_existing_adapter_and_changes_forward_output(self):
        from diffusers import UNet2DConditionModel
        from peft import LoraConfig

        torch = self.torch
        torch.manual_seed(42)
        model = UNet2DConditionModel(sample_size=8, in_channels=4, out_channels=4,
                                    layers_per_block=1, block_out_channels=(32,),
                                    down_block_types=("CrossAttnDownBlock2D",),
                                    up_block_types=("CrossAttnUpBlock2D",),
                                    norm_num_groups=8, cross_attention_dim=32, attention_head_dim=8)
        model.add_adapter(LoraConfig(r=2, lora_alpha=2, target_modules=["to_q", "to_k", "to_v"]))
        x, text = torch.randn(1, 4, 8, 8), torch.randn(1, 4, 32)
        before = model(x, 1, encoder_hidden_states=text).sample.detach()
        target = "down_blocks.0.attentions.0.transformer_blocks.0.attn1.to_q"
        stem = "base_model.model." + target
        weights = {stem + ".lora_A.weight": torch.randn(2, 32) * 0.1,
                   stem + ".lora_B.weight": torch.randn(32, 2) * 0.1}
        header = {key: {"shape": list(value.shape)} for key, value in weights.items()}
        self.module.apply_hypir_adapter(model, 0.7, header, weights)
        self.assertEqual(model.active_adapters(), ["default", "rail_optional"])
        self.assertAlmostEqual(model.get_submodule(target).scaling["rail_optional"], 0.7)
        after = model(x, 1, encoder_hidden_states=text).sample.detach()
        self.assertFalse(torch.allclose(before, after, atol=1e-7))


if __name__ == "__main__":
    unittest.main()
