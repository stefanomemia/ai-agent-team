"""One-time model download (~3.5 GB): DreamShaper 8 + LCM-LoRA (Hugging Face), Kokoro v1.0 (GitHub release), faster-whisper small."""
from __future__ import annotations

import sys
import urllib.request

from va import config


def main() -> None:
    from huggingface_hub import snapshot_download

    print("image model:", config.IMAGE_MODEL)
    snapshot_download(config.IMAGE_MODEL, allow_patterns=[
        "model_index.json", "scheduler/*", "tokenizer/*", "feature_extractor/*", "text_encoder/config.json",
        "text_encoder/model.fp16.safetensors", "unet/config.json", "unet/diffusion_pytorch_model.fp16.safetensors",
        "vae/config.json", "vae/diffusion_pytorch_model.fp16.safetensors"])
    print("lcm lora:", config.LCM_LORA)
    snapshot_download(config.LCM_LORA, allow_patterns=["*.safetensors", "*.json"])
    for path, url in config.KOKORO_URLS.items():
        if not path.exists():
            print("kokoro:", url)
            tmp = path.with_suffix(".part")
            urllib.request.urlretrieve(url, tmp)
            tmp.replace(path)
    print("whisper:", config.WHISPER_MODEL)
    from faster_whisper import WhisperModel
    WhisperModel(config.WHISPER_MODEL, device="cpu", compute_type="int8", download_root=str(config.MODELS_DIR / "whisper"))
    print("all models ready")


if __name__ == "__main__":
    sys.exit(main())
