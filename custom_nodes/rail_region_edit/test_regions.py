import importlib.util
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "region_mask_protocol", Path(__file__).with_name("regions.py")
)
regions = importlib.util.module_from_spec(spec)
spec.loader.exec_module(regions)


class RegionMaskTests(unittest.TestCase):
    def test_box_means_its_whole_interior_and_tag_labels_frame(self):
        strokes = (
            "brush:box:4:1:255,0,0:10,10;80,80|brush:square:4:1:255,0,0:2:20,20;30,30"
        )
        result = regions.build_regions(
            100, 100, strokes, "保留结构", {"number_2": "改成蓝色"}
        )
        self.assertEqual(len(result), 1)
        key, mask, text = result[0]
        self.assertEqual(key, "number_2")
        self.assertEqual(mask.getpixel((50, 50)), 255)
        self.assertEqual(mask.getpixel((0, 0)), 0)
        self.assertIn("改成蓝色", text)

    def test_different_regions_receive_their_own_instruction(self):
        result = regions.build_regions(
            100,
            100,
            "brush:square:4:1:255,0,0:1:0,0;30,30|brush:box:4:1:0,255,0:50,50;90,90",
            "保留光照",
            {"number_1": "蓝座椅", "color_green": "橙扶手"},
        )
        self.assertEqual([r[0] for r in result], ["number_1", "color_green"])
        self.assertIn("蓝座椅", result[0][2])
        self.assertNotIn("橙扶手", result[0][2])
        self.assertIn("橙扶手", result[1][2])

    def test_latest_paint_owns_overlap_and_eraser_removes_all_masks(self):
        result = regions.build_regions(
            100,
            100,
            "brush:square:4:1:255,0,0:0,0;70,70|brush:square:4:1:0,255,0:40,40;90,90|erase:square:4:1:255,0,0:50,50;60,60",
            "改色",
            {},
        )
        self.assertEqual(result[0][1].getpixel((45, 45)), 0)
        self.assertEqual(result[1][1].getpixel((45, 45)), 255)
        self.assertEqual(result[1][1].getpixel((55, 55)), 0)

    def test_common_prompt_fallback_and_empty_erased_mask_rejected(self):
        value = "brush:square:4:1:255,0,0:5,5;20,20"
        self.assertIn(
            "共同要求", regions.build_regions(30, 30, value, "共同要求", {})[0][2]
        )
        with self.assertRaisesRegex(ValueError, "有效编辑范围"):
            regions.build_regions(
                30, 30, value + "|erase:square:4:1:255,0,0:0,0;30,30", "要求", {}
            )

    def test_rejects_invalid_inputs_and_conflicting_old_badges(self):
        valid = "brush:box:4:1:255,0,0:0,0;90,90"
        for value in [
            "brush:square:4:1:255,0,0:7:0,0;10,10",
            "brush:box:4:1:255,0,0:nan,0;10,10",
            "invalid",
        ]:
            with self.assertRaises(ValueError):
                regions.build_regions(100, 100, value, "要求", {})
        for value in [{"__proto__": "x"}, {"number_1": 1}, {"number_1": "x" * 2001}]:
            with self.assertRaises(ValueError):
                regions.build_regions(100, 100, valid, "要求", value)
        with self.assertRaisesRegex(ValueError, "多个编号"):
            regions.build_regions(
                100,
                100,
                valid
                + "|brush:square:4:1:255,0,0:1:10,10;20,20|brush:square:4:1:255,0,0:2:30,30;40,40",
                "要求",
                {},
            )


if __name__ == "__main__":
    unittest.main()
