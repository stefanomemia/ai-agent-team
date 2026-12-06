"""Paths and tunables for the video agent. Everything lives under the project folder except model caches."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEAM_ROOT = ROOT.parent  # agent-team (DeepSeek Harness integration)
OUTPUT_DIR = ROOT / "output"
MODELS_DIR = ROOT / "models"
DATA_DIR = ROOT / "data"  # accounts, publish ledger, encrypted secrets
BACKGROUNDS_DIR = ROOT / "backgrounds"  # gameplay clips you recorded yourself (e.g. Minecraft parkour)
BACKGROUND_EXTS = (".mp4", ".mkv", ".mov", ".webm")
for _d in (OUTPUT_DIR, MODELS_DIR, DATA_DIR, BACKGROUNDS_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# Hugging Face cache inside the project so models are easy to find and delete.
os.environ.setdefault("HF_HOME", str(MODELS_DIR / "hf"))
# Once download_models.py has run, never touch the network for models (faster start, no hub rate limits).
if (MODELS_DIR / "hf" / "hub").exists():
    os.environ.setdefault("HF_HUB_OFFLINE", "1")

# --- video format (TikTok vertical) ---
WIDTH, HEIGHT, FPS = 1080, 1920, 30
GEN_WIDTH, GEN_HEIGHT = 576, 1024  # SD1.5-class native-ish size that fits 4 GB VRAM

# --- image model: commercial use allowed (CreativeML OpenRAIL-M / OpenRAIL++) ---
IMAGE_MODEL = "Lykon/dreamshaper-8"
LCM_LORA = "latent-consistency/lcm-lora-sdv1-5"
IMAGE_STEPS = 6
IMAGE_GUIDANCE = 1.5
NEGATIVE_PROMPT = "text, watermark, logo, signature, lowres, blurry, deformed, extra fingers, nsfw"

# --- voice: Kokoro v1.0 (Apache-2.0) via kokoro-onnx ---
KOKORO_MODEL = MODELS_DIR / "kokoro-v1.0.onnx"
KOKORO_VOICES = MODELS_DIR / "voices-v1.0.bin"
KOKORO_URLS = {
    KOKORO_MODEL: "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx",
    KOKORO_VOICES: "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin",
}
LANGUAGES = {
    # label: (kokoro lang, default voice, whisper lang)
    "English": ("en-us", "af_heart", "en"),
    "Italiano": ("it", "if_sara", "it"),
}
VOICES = {
    "English": ["af_heart", "af_bella", "am_michael", "am_fenrir", "bf_emma", "bm_george"],
    "Italiano": ["if_sara", "im_nicola"],
}

# --- captions ---
WHISPER_MODEL = "small"
WORDS_PER_CAPTION = 3

# --- script LLM through DeepSeek Harness (free Gemini route configured in ~/.dsh) ---
SCRIPT_PROVIDER = "google"
SCRIPT_MODEL = "gemini-flash-lite-latest"
HARNESS_NODE = Path(os.environ["LOCALAPPDATA"]) / "Programs/DeepSeek Harness/resources/runtime/node/node.exe"
# Outside AppData on purpose: the Microsoft Store Python virtualizes AppData\Local for itself and its children.
HARNESS_BIN = Path.home() / ".agent-team/dsh-runtime/dsh/node_modules/@deepseek-ai/dsh/lib/bin.js"

# --- publishing guard rails ---
MAX_POSTS_PER_ACCOUNT_PER_DAY = 3
MIN_HOURS_BETWEEN_POSTS = 2.0
