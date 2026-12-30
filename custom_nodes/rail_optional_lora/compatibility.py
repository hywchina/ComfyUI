"""Local, fail-closed LoRA inspection. No tensor allocation or network access."""
import hashlib
import json
import math
import re
import struct
from functools import lru_cache
from pathlib import Path, PurePosixPath

KNOWN_BASES = json.loads(Path(__file__).with_name("known_bases.json").read_text())
PAIR_SUFFIXES = ((".lora_A.weight", ".lora_B.weight"),
                 (".lora_down.weight", ".lora_up.weight"),
                 (".lora_A.default.weight", ".lora_B.default.weight"))
DTYPE_BITS = {"F64": 64, "F32": 32, "F16": 16, "BF16": 16, "I64": 64, "I32": 32,
              "I16": 16, "I8": 8, "U64": 64, "U32": 32, "U16": 16, "U8": 8,
              "BOOL": 8, "F8_E4M3": 8, "F8_E5M2": 8, "F8_E8M0": 8}


def safe_relative(name):
    if not isinstance(name, str) or not name or "\\" in name or ":" in name or name.startswith("/"):
        raise ValueError("LoRA/model path must be relative")
    if any(p in ("", ".", "..") or p.startswith(".") for p in name.split("/")):
        raise ValueError("Unsafe LoRA/model path")
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise ValueError("Unsafe LoRA/model path")
    return str(PurePosixPath(name))


@lru_cache(maxsize=128)
def _inspect(path, size, mtime, ctime):
    with open(path, "rb") as stream:
        prefix = stream.read(8)
        if len(prefix) != 8:
            raise ValueError("Incomplete safetensors header")
        length = struct.unpack("<Q", prefix)[0]
        if not 2 <= length <= 16 * 1024 * 1024 or length + 8 >= size:
            raise ValueError("Invalid safetensors header")
        header = json.loads(stream.read(length))
        stream.seek(0)
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if not isinstance(header, dict):
        raise ValueError("Invalid safetensors metadata")
    metadata = header.get("__metadata__", {})
    if not isinstance(metadata, dict) or not all(isinstance(v, str) for v in metadata.values()):
        raise ValueError("Invalid safetensors model declarations")
    tensors = {k: v for k, v in header.items() if k != "__metadata__"}
    end = 0
    for tensor in sorted(tensors.values(), key=lambda v: tuple(v["data_offsets"])):
        start, next_offset = tensor["data_offsets"]
        if type(start) is not int or type(next_offset) is not int or start != end or next_offset < start or next_offset > size - 8 - length:
            raise ValueError("Invalid safetensors tensor offsets")
        if not all(type(n) is int and n >= 0 for n in tensor["shape"]):
            raise ValueError("Invalid safetensors tensor shape")
        bits = DTYPE_BITS.get(tensor.get("dtype"))
        if not bits or math.prod(tensor["shape"]) * bits != (next_offset - start) * 8:
            raise ValueError("Unsupported tensor dtype or inconsistent tensor size")
        end = next_offset
    if not tensors or end != size - 8 - length:
        raise ValueError("Incomplete safetensors tensors")
    return digest, header


def inspect_file(path):
    path = Path(path).resolve(strict=True)
    st = path.stat()
    result = _inspect(str(path), st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    after = path.stat()
    if (st.st_size, st.st_mtime_ns, st.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        raise ValueError("Model changed during compatibility inspection")
    return result


def normalize_family(value):
    return re.sub(r"[^a-z0-9]+", "_", str(value).lower()).strip("_")


def base_family(sha, header):
    # Hashes identify the verified shipped variants; filenames never establish compatibility.
    family = KNOWN_BASES.get(sha)
    if family:
        return family
    metadata = header.get("__metadata__", {})
    declared = normalize_family(metadata.get("rail.base_model", ""))
    return declared if declared in set(KNOWN_BASES.values()) else "unknown"


def lora_pairs(header):
    pairs = []
    used = set()
    for key, tensor in header.items():
        for down, up in PAIR_SUFFIXES:
            if not key.endswith(down):
                continue
            stem = key[:-len(down)]
            other = header.get(stem + up)
            a, b = tensor["shape"], other["shape"] if other else []
            if len(a) != 2 or len(b) != 2 or a[0] <= 0 or a[0] != b[1]:
                raise ValueError("Incomplete or unsupported LoRA matrix pair")
            pairs.append((stem, (b[0], a[1])))
            used.update((key, stem + up))
    if not pairs:
        raise ValueError("No supported LoRA matrices")
    alphas = {stem + ".alpha" for stem, _ in pairs}
    for key in header:
        if key in alphas and header[key].get("shape") not in ([], [1]):
            raise ValueError("Invalid LoRA alpha tensor")
        if key != "__metadata__" and key not in used and key not in alphas:
            raise ValueError("LoRA contains unsupported or unpaired tensors")
    return pairs


def compatible(base_sha, base_header, lora_header):
    family = base_family(base_sha, base_header)
    metadata = lora_header.get("__metadata__", {})
    declared = normalize_family(metadata.get("rail.base_model") or metadata.get("ss_base_model_version") or metadata.get("modelspec.architecture", ""))
    expected_sha = metadata.get("rail.base_sha256")
    if family == "unknown" or not declared or declared != family:
        raise ValueError("Unknown or mismatched base model variant")
    if expected_sha and expected_sha != base_sha:
        raise ValueError("LoRA requires a different base model version")
    for stem, shape in lora_pairs(lora_header):
        if not any(tuple(base_header.get(key, {}).get("shape", [])) == shape for key in base_weight_keys(stem)):
            raise ValueError("LoRA target layer or matrix dimensions do not match base model")
    return family


def base_weight_keys(stem):
    candidates = [stem + ".weight"]
    for prefix in ("diffusion_model.", "unet.", "base_model.model.", "text_encoders."):
        if stem.startswith(prefix):
            candidates.append(stem[len(prefix):] + ".weight")
    return candidates + ["model.diffusion_model." + key for key in candidates]
