"""CPU contract tests; run from the ComfyUI runtime with PYTHONPATH=."""

import base64
import importlib.util
import io
from pathlib import Path
import sys
import unittest

from PIL import Image
import torch

spec = importlib.util.spec_from_file_location(
    "rail_region_edit",
    Path(__file__).with_name("__init__.py"),
    submodule_search_locations=[str(Path(__file__).parent)],
)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)


def data_url(size=(128, 96)):
    stream = io.BytesIO()
    Image.new("RGB", size, "white").save(stream, format="PNG")
    return "data:image/png;base64," + base64.b64encode(stream.getvalue()).decode()


class NodeTests(unittest.TestCase):
    def test_lists_keep_original_clean_and_region_requirements_separate(self):
        source, masks, prompts = module.RailRegionInputs().prepare(
            data_url(),
            "brush:box:8:1:255,0,0:10,10;40,40|brush:square:8:1:0,255,0:2:60,30;90,60",
            "保留光照",
            '{"color_red":"蓝色座椅","number_2":"木质扶手"}',
        )
        self.assertEqual(tuple(source.shape), (1, 96, 128, 3))
        self.assertTrue(torch.all(source == 1))
        self.assertEqual(len(masks), 2)
        self.assertTrue(torch.all(masks[0][:, 15:35, 15:35] == 1))
        self.assertIn("蓝色座椅", prompts[0])
        self.assertNotIn("木质扶手", prompts[0])
        self.assertIn("木质扶手", prompts[1])

    def test_composite_keeps_outside_exact_and_refuses_misaligned_lists(self):
        original = torch.rand(1, 96, 128, 3)
        mask = torch.zeros(1, 96, 128)
        mask[:, 20:30, 30:40] = 1
        before = original.clone()
        result = module.RailRegionComposite().compose(
            [original], [torch.zeros_like(original)], [mask], [12]
        )[0]
        self.assertTrue(torch.equal(result[:, :8], original[:, :8]))
        self.assertTrue(torch.equal(original, before))
        self.assertEqual(result[:, 24, 34].sum().item(), 0)
        with self.assertRaisesRegex(ValueError, "数量不一致"):
            module.RailRegionComposite().compose([original], [], [mask], [12])
        with self.assertRaisesRegex(ValueError, "尺寸"):
            module.RailRegionComposite().compose(
                [original], [torch.zeros(1, 32, 32, 3)], [mask], [12]
            )

    def test_reference_is_optional_and_bounded(self):
        conditioning = [[torch.ones(1), {"reference_latents": ["crop"]}]]

        class VAE:
            def encode(self, image):
                self.shape = image.shape
                return "object"

        vae = VAE()
        self.assertIs(
            module.RailRegionReference().apply(conditioning, vae, "")[0], conditioning
        )
        result = module.RailRegionReference().apply(
            conditioning, vae, data_url((1600, 800))
        )[0]
        self.assertEqual(tuple(vae.shape), (1, 384, 768, 3))
        self.assertEqual(result[0][1]["reference_latents"], ["crop", "object"])
        self.assertEqual(conditioning[0][1]["reference_latents"], ["crop"])


if __name__ == "__main__":
    unittest.main()
