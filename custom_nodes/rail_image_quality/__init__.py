import torch


class RailSeamlessTile:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"image": ("IMAGE",), "enabled": ("BOOLEAN", {"default": False})}}

    RETURN_TYPES = ("IMAGE",)
    FUNCTION = "tile"
    CATEGORY = "Rail/Image"

    def tile(self, image, enabled=False):
        if not enabled:
            return (image,)
        if image.ndim != 4 or min(image.shape[1:3]) < 16:
            raise ValueError("平铺纹样需要至少16×16的图片")
        # Blend only the edge strips. Keep the central design unchanged and make
        # opposite borders identical; this does not invent periodic motifs.
        result = image
        for axis in (2, 1):
            length = image.shape[axis]
            x = torch.arange(length, device=image.device, dtype=torch.float32)
            distance = torch.minimum(x, length - 1 - x)
            t = (distance / max(2, round(length * 0.08))).clamp(0, 1)
            weight = (0.5 * (1 - t * t * (3 - 2 * t))).to(image.dtype)
            shape = [1] * image.ndim
            shape[axis] = length
            weight = weight.reshape(shape)
            result = result * (1 - weight) + result.flip(axis) * weight
        return (result,)


NODE_CLASS_MAPPINGS = {"RailSeamlessTile": RailSeamlessTile}
NODE_DISPLAY_NAME_MAPPINGS = {"RailSeamlessTile": "Rail 平铺边缘衔接"}
