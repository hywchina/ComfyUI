import asyncio
import json
from pathlib import Path

from aiohttp import web
import comfy.lora
import comfy.lora_convert
import comfy.sd
import comfy.utils
import folder_paths
import nodes
from server import PromptServer

from .compatibility import PAIR_SUFFIXES, base_family, base_weight_keys, compatible, inspect_file, lora_pairs, safe_relative


def model_path(category, name):
    safe_relative(name)
    if category == "hypir":
        cls = nodes.NODE_CLASS_MAPPINGS["HYPIRAdvancedRestoration"]
        root = cls.create_enhancer.__globals__["get_base_model_path"](name)
        return Path(root) / "unet" / "diffusion_pytorch_model.safetensors"
    if category not in ("diffusion_models", "checkpoints", "text_encoders", "loras"):
        raise ValueError("Unsupported model category")
    path = folder_paths.get_full_path(category, name)
    if not path:
        raise ValueError("Model file is unavailable")
    resolved = Path(path).resolve(strict=True)
    if not any(resolved.is_relative_to(Path(root).resolve()) for root in folder_paths.get_folder_paths(category)):
        raise ValueError("Model path escapes registered directories")
    return resolved


def catalog(targets):
    if not isinstance(targets, list) or len(targets) > 32:
        raise ValueError("Invalid model branches")
    loras = []
    rejected_files = 0
    for name in folder_paths.get_filename_list("loras"):
        if not name.lower().endswith(".safetensors"):
            rejected_files += 1
            continue
        try:
            sha, header = inspect_file(model_path("loras", name))
            loras.append((name, sha, header))
        except (ValueError, OSError, KeyError, TypeError):
            rejected_files += 1
    result = []
    for target in targets:
        sha, header = inspect_file(model_path(target["category"], target["base"]))
        options = []
        for name, lora_sha, lora_header in loras:
            try:
                compatible(sha, header, lora_header)
                options.append({"name": name, "sha256": lora_sha})
            except (ValueError, KeyError, TypeError):
                continue
        result.append({"id": target["id"], "label": target["label"], "base": target["base"],
                       "baseFingerprint": sha, "family": base_family(sha, header), "options": options,
                       "rejected": rejected_files + len(loras) - len(options),
                       **({"reason": "没有已确认适配此基础模型版本的 LoRA；原工作流仍可直接使用。"} if not options else {})})
    return {"targets": result}


@PromptServer.instance.routes.post("/rail/lora/options")
async def lora_options(request):
    try:
        data = await request.json()
        return web.json_response(await asyncio.to_thread(catalog, data["targets"]))
    except (ValueError, OSError, KeyError, TypeError):
        return web.json_response({"error": "LoRA/model compatibility inspection failed"}, status=400)


def checked_weights(settings):
    value = json.loads(settings)
    strength = value["strength"]
    if not isinstance(strength, (float, int)) or not 0.05 <= strength <= 2:
        raise ValueError("Invalid LoRA strength")
    base_sha, base_header = inspect_file(model_path(value["category"], value["base"]))
    path = model_path("loras", value["name"])
    sha, header = inspect_file(path)
    if sha != value["sha256"] or base_sha != value["baseFingerprint"]:
        raise ValueError("LoRA/base model changed since task submission")
    compatible(base_sha, base_header, header)
    weights = comfy.utils.load_torch_file(str(path), safe_load=True)
    # Recheck after reading weights so a replaced file cannot pass a cached catalog check.
    if inspect_file(path)[0] != sha:
        raise ValueError("LoRA changed while loading")
    return value, header, weights


def patch(settings, model=None, clip=None):
    value, header, weights = checked_weights(settings)
    key_map = {}
    if model is not None:
        comfy.lora.model_lora_keys_unet(model.model, key_map)
    if clip is not None:
        comfy.lora.model_lora_keys_clip(clip.cond_stage_model, key_map)
        # Text generators wrap the original encoder. Resolve only unique, shape-matched suffixes.
        state = clip.cond_stage_model.state_dict()
        for stem, shape in lora_pairs(header):
            if stem in key_map:
                continue
            matches = {key for key, tensor in state.items()
                       if tuple(tensor.shape) == shape and
                       any(key == candidate or key.endswith("." + candidate) for candidate in base_weight_keys(stem))}
            if len(matches) == 1:
                key_map[stem] = matches.pop()
    converted = comfy.lora_convert.convert_lora(weights)
    loaded = comfy.lora.load_lora(converted, key_map, log_missing=False)
    if len(loaded) != len(lora_pairs(header)):
        raise ValueError("LoRA is not fully supported by this model loader")
    if model is not None:
        clone = model.clone()
        if len(clone.add_patches(loaded, value["strength"])) != len(loaded):
            raise ValueError("LoRA model target layers rejected")
        return clone
    clone = clip.clone()
    if len(clone.add_patches(loaded, value["strength"])) != len(loaded):
        raise ValueError("LoRA text target layers rejected")
    return clone


class RailModelLora:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"model": ("MODEL",), "settings": ("STRING",)}}

    RETURN_TYPES = ("MODEL",)
    FUNCTION = "apply"
    CATEGORY = "Rail/LoRA"

    def apply(self, model, settings):
        return (patch(settings, model=model),)


class RailClipLora:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"clip": ("CLIP",), "settings": ("STRING",)}}

    RETURN_TYPES = ("CLIP",)
    FUNCTION = "apply"
    CATEGORY = "Rail/LoRA"

    def apply(self, clip, settings):
        return (patch(settings, clip=clip),)


class RailContextLora:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"context": ("RUN_CONTEXT",), "settings": ("STRING",)}}

    RETURN_TYPES = ("RUN_CONTEXT", "MODEL")
    FUNCTION = "apply"
    CATEGORY = "Rail/LoRA"

    def apply(self, context, settings):
        model = patch(settings, model=context["model"])
        return ({**context, "model": model}, model)


class RailHYPIRLora:
    @classmethod
    def INPUT_TYPES(cls):
        fields = nodes.NODE_CLASS_MAPPINGS["HYPIRAdvancedRestoration"].INPUT_TYPES()
        return {**fields, "required": {**fields["required"], "rail_lora": ("STRING",)}}

    RETURN_TYPES = ("IMAGE", "STRING")
    FUNCTION = "apply"
    CATEGORY = "Rail/LoRA"

    def apply(self, rail_lora, **kwargs):
        value, header, weights = checked_weights(rail_lora)
        original = nodes.NODE_CLASS_MAPPINGS["HYPIRAdvancedRestoration"]()
        create = original.create_enhancer

        def create_with_lora(*args, **kw):
            enhancer = create(*args, **kw)
            apply_hypir_adapter(enhancer.G, value["strength"], header, weights)
            return enhancer

        original.create_enhancer = create_with_lora
        return original.restore_image_advanced(**kwargs)


def apply_hypir_adapter(generator, strength, header, weights):
    # PEFT is only needed for the optional HYPIR backend, not ordinary ComfyUI loaders.
    from peft import LoraConfig, set_peft_model_state_dict

    state, ranks, alphas = {}, {}, {}
    modules = set(dict(generator.named_modules()))
    for stem, _ in lora_pairs(header):
        down, up = next((a, b) for a, b in PAIR_SUFFIXES if stem + a in header)
        matches = {key[:-len(".weight")] for key in base_weight_keys(stem)
                   if key[:-len(".weight")] in modules}
        if len(matches) != 1:
            raise ValueError("HYPIR LoRA target module is ambiguous or unavailable")
        module = matches.pop()
        rank = header[stem + down]["shape"][0]
        ranks[module] = rank
        alphas[module] = float(weights[stem + ".alpha"].item()) if stem + ".alpha" in weights else rank
        state[module + ".lora_A.weight"] = weights[stem + down]
        state[module + ".lora_B.weight"] = weights[stem + up]
    generator.add_adapter(LoraConfig(r=1, lora_alpha=1, rank_pattern=ranks,
                                    alpha_pattern=alphas, target_modules=list(ranks)), adapter_name="rail_optional")
    loaded = set_peft_model_state_dict(generator, state, adapter_name="rail_optional")
    if loaded.unexpected_keys or any(".rail_optional." in key for key in loaded.missing_keys):
        raise ValueError("HYPIR LoRA weights rejected")
    generator.set_adapters(["default", "rail_optional"], [1.0, strength])


NODE_CLASS_MAPPINGS = {cls.__name__: cls for cls in (RailModelLora, RailClipLora, RailContextLora, RailHYPIRLora)}
