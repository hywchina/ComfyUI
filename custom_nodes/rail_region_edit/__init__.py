import base64
import io

import numpy as np
from PIL import Image, ImageOps
import torch
import torch.nn.functional as F

import node_helpers

from .regions import build_regions


def image_tensor(value):
    if not isinstance(value, str) or not value:
        raise ValueError("缺少区域编辑原图")
    data = base64.b64decode(value.split(",", 1)[-1], validate=True)
    with Image.open(io.BytesIO(data)) as image:
        if image.width * image.height > 32_000_000:
            raise ValueError("区域编辑图片不能超过3200万像素")
        return torch.from_numpy(
            np.asarray(
                ImageOps.exif_transpose(image).convert("RGB"), dtype=np.float32
            ).copy()
            / 255.0
        ).unsqueeze(0)


class RailRegionInputs:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "image_base64": ("STRING", {"default": ""}),
                "brush_data": ("STRING", {"default": "", "multiline": True}),
                "prompt": ("STRING", {"default": "", "multiline": True}),
                "region_prompts": ("STRING", {"default": "{}", "multiline": True}),
                "reference_base64": ("STRING", {"default": ""}),
            }
        }

    RETURN_TYPES = ("IMAGE", "MASK", "STRING")
    RETURN_NAMES = ("original", "region_masks", "region_prompts")
    OUTPUT_IS_LIST = (False, True, True)
    FUNCTION = "prepare"
    CATEGORY = "image/region editing"

    def prepare(
        self, image_base64, brush_data, prompt, region_prompts, reference_base64=""
    ):
        original = image_tensor(image_base64)
        regions = build_regions(
            original.shape[2], original.shape[1], brush_data, prompt, region_prompts
        )
        masks = [
            torch.from_numpy(
                np.asarray(mask, dtype=np.float32).copy() / 255.0
            ).unsqueeze(0)
            for _, mask, _ in regions
        ]
        prefix = (
            "参考图1为待编辑局部原图，参考图2为辅助设计参考；仅提取参考图2中与当前修改要求相关的造型或材质。\n"
            if reference_base64
            else ""
        )
        return original, masks, [prefix + text for _, _, text in regions]


class RailRegionReference:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "conditioning": ("CONDITIONING",),
                "vae": ("VAE",),
                "image_base64": ("STRING", {"default": ""}),
            }
        }

    RETURN_TYPES = ("CONDITIONING",)
    FUNCTION = "apply"
    CATEGORY = "image/region editing"

    def apply(self, conditioning, vae, image_base64):
        if not image_base64:
            return (conditioning,)
        image = image_tensor(image_base64)
        # Bound reference tokens independently of the original canvas size.
        scale = min(1.0, 768 / max(image.shape[1:3]))
        height, width = (max(16, round(x * scale / 16) * 16) for x in image.shape[1:3])
        image = F.interpolate(
            image.movedim(-1, 1),
            size=(height, width),
            mode="bilinear",
            align_corners=False,
        ).movedim(1, -1)
        latent = vae.encode(image)
        return (
            node_helpers.conditioning_set_values(
                conditioning, {"reference_latents": [latent]}, append=True
            ),
        )


class RailRegionComposite:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "original": ("IMAGE",),
                "edited_regions": ("IMAGE",),
                "masks": ("MASK",),
                "margin": ("INT", {"default": 12, "min": 0, "max": 32}),
            }
        }

    INPUT_IS_LIST = True
    RETURN_TYPES = ("IMAGE",)
    FUNCTION = "compose"
    CATEGORY = "image/region editing"

    def compose(self, original, edited_regions, masks, margin):
        if len(original) != 1 or len(margin) != 1 or len(edited_regions) != len(masks):
            raise ValueError("区域编辑输出与遮罩数量不一致")
        result = original[0].clone()
        padding = margin[0]
        for image, mask in zip(edited_regions, masks):
            if image.shape != result.shape or mask.shape != result.shape[:3]:
                raise ValueError("区域回贴尺寸与原图不一致")
            mask = mask.to(device=result.device, dtype=result.dtype)
            alpha = F.max_pool2d(
                mask.unsqueeze(1), padding * 2 + 1, stride=1, padding=padding
            ).movedim(1, -1)
            result = result * (1 - alpha) + image.to(result) * alpha
        return (result,)


NODE_CLASS_MAPPINGS = {
    "RailRegionInputs": RailRegionInputs,
    "RailRegionReference": RailRegionReference,
    "RailRegionComposite": RailRegionComposite,
}
