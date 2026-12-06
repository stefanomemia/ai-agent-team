"""Local text-to-image on a 4 GB GPU: DreamShaper 8 (SD1.5, OpenRAIL-M) + LCM-LoRA, 6 steps."""
from __future__ import annotations

import gc
from pathlib import Path

from . import config

_pipe = None


def _load():
    global _pipe
    if _pipe is not None:
        return _pipe
    import torch
    from diffusers import LCMScheduler, StableDiffusionPipeline

    cuda = torch.cuda.is_available()
    pipe = StableDiffusionPipeline.from_pretrained(
        config.IMAGE_MODEL, dtype=torch.float16 if cuda else torch.float32, variant="fp16",
        safety_checker=None, requires_safety_checker=False,
    )
    pipe.scheduler = LCMScheduler.from_config(pipe.scheduler.config)
    pipe.load_lora_weights(config.LCM_LORA, weight_name="pytorch_lora_weights.safetensors")  # explicit: offline mode
    pipe.fuse_lora()
    if cuda:
        pipe.to("cuda")
        # No attention slicing: measured 23.7s -> 8.5s per 576x1024 image on the 4 GB RTX 3050, peak 2.8 GB.
        # VAE tiling stays on so the decode never spikes past 4 GB.
        pipe.vae.enable_tiling()
    pipe.set_progress_bar_config(disable=True)
    _pipe = pipe
    return pipe


def unload() -> None:
    """Free VRAM before Whisper/ffmpeg steps."""
    global _pipe
    _pipe = None
    gc.collect()
    try:
        import torch
        torch.cuda.empty_cache()
    except Exception:
        pass


STYLE_SUFFIX = ", vertical composition, cinematic lighting, highly detailed, sharp focus, vibrant colors"


def generate(prompts: list[str], out_dir: Path, seed: int = 0) -> list[Path]:
    import torch

    pipe = _load()
    paths = []
    for i, prompt in enumerate(prompts):
        gen = torch.Generator(device=pipe.device).manual_seed(seed * 1000 + i)
        image = pipe(
            prompt + STYLE_SUFFIX, negative_prompt=config.NEGATIVE_PROMPT,
            width=config.GEN_WIDTH, height=config.GEN_HEIGHT,
            num_inference_steps=config.IMAGE_STEPS, guidance_scale=config.IMAGE_GUIDANCE, generator=gen,
        ).images[0]
        path = out_dir / f"scene_{i:02d}.png"
        image.save(path)
        paths.append(path)
    return paths
