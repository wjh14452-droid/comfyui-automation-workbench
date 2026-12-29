"""R52 private ComfyUI nodes. No model weights, prompt text or pickle in the sample cache."""
import gc
import hashlib
import os
from pathlib import Path
import re
import tempfile

from safetensors import safe_open
from safetensors.torch import save_file


def _digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _target(folder, ticket):
    root = Path(os.environ["MANJU_V2_BUNDLE_ROOT"]).resolve(strict=True)
    if not re.fullmatch(r"[0-9a-f]{16}", folder) or not re.fullmatch(r"[0-9a-f]{64}-[0-9a-f]{16}", ticket):
        raise ValueError("Invalid H3 sample identity")
    target = root / folder
    if target.resolve(strict=True) != target or not target.is_dir():
        raise ValueError("Invalid H3 sample directory")
    return target


def _check_streams(video, audio):
    if (video.ndim != 5 or video.shape[1] != 24 or audio.ndim != 4 or tuple(audio.shape[1:3]) != (32, 2)
            or video.shape[0] != audio.shape[0] or not video.numel() or not audio.numel()
            or not video.is_floating_point() or not audio.is_floating_point()):
        raise ValueError("Invalid H3 video/audio sample pair")


class R52SaveH3Sample:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"samples": ("LATENT",), "folder": ("STRING",), "ticket": ("STRING",)}}

    RETURN_TYPES = ()
    OUTPUT_NODE = True
    FUNCTION = "run"
    CATEGORY = "R52/H3"

    def run(self, samples, folder, ticket):
        directory = _target(folder, ticket)
        if any(directory.glob(ticket + "-*.safetensors")):
            raise FileExistsError("H3 sample already committed")
        video, audio = samples["samples"].unbind()
        _check_streams(video, audio)
        data = {k: t.detach().cpu().contiguous() for k, t in (("video", video), ("audio", audio))}
        meta = {"r52_av": ticket}
        if "sample_rate" in samples:
            meta["sample_rate"] = str(int(samples["sample_rate"]))
        fd, tmp = tempfile.mkstemp(prefix=".r52-av-", suffix=".tmp", dir=directory)
        os.close(fd)
        tmp = Path(tmp)
        try:
            save_file(data, str(tmp), metadata=meta)
            digest = _digest(tmp)
            tmp.replace(directory / (ticket + "-" + digest + ".safetensors"))
        finally:
            tmp.unlink(missing_ok=True)
        # No decoder in this graph. Only release models after both streams are durable.
        del data
        from comfy import model_management as mm
        mm.unload_all_models()
        gc.collect()
        mm.soft_empty_cache()
        return {}


class R52LoadH3Sample:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"folder": ("STRING",), "ticket": ("STRING",), "sha256": ("STRING",)}}

    RETURN_TYPES = ("LATENT",)
    FUNCTION = "run"
    CATEGORY = "R52/H3"

    def run(self, folder, ticket, sha256):
        directory = _target(folder, ticket)
        if not re.fullmatch(r"[0-9a-f]{64}", sha256):
            raise ValueError("Invalid H3 sample checksum")
        path = directory / (ticket + "-" + sha256 + ".safetensors")
        if path.resolve(strict=True) != path or _digest(path) != sha256:
            raise ValueError("H3 sample content changed")
        with safe_open(str(path), framework="pt", device="cpu") as f:
            meta = f.metadata() or {}
            if meta.get("r52_av") != ticket or set(f.keys()) != {"video", "audio"}:
                raise ValueError("H3 sample identity or stream mismatch")
            video, audio = f.get_tensor("video"), f.get_tensor("audio")
            _check_streams(video, audio)
            # Decouple from the file mapping so Windows can remove the cache after delivery.
            from comfy.nested_tensor import NestedTensor
            value = {"samples": NestedTensor((video.clone(), audio.clone()))}
            if "sample_rate" in meta:
                value["sample_rate"] = int(meta["sample_rate"])
        return (value,)


NODE_CLASS_MAPPINGS = {"R52SaveH3Sample": R52SaveH3Sample, "R52LoadH3Sample": R52LoadH3Sample}
