"""Secrets at rest encrypted with Windows DPAPI (current user only). Never logged, never printed."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
from pathlib import Path

from . import config

STORE = config.DATA_DIR / "secrets.dpapi"


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _call(fn, data: bytes) -> bytes:
    buf = ctypes.create_string_buffer(data, len(data))
    inp = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out = _Blob()
    if not fn(ctypes.byref(inp), None, None, None, None, 0x1, ctypes.byref(out)):  # CRYPTPROTECT_UI_FORBIDDEN
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def _protect(data: bytes) -> bytes:
    return _call(ctypes.windll.crypt32.CryptProtectData, data)


def _unprotect(data: bytes) -> bytes:
    return _call(ctypes.windll.crypt32.CryptUnprotectData, data)


def load() -> dict:
    if not STORE.exists():
        return {}
    return json.loads(_unprotect(STORE.read_bytes()).decode("utf-8"))


def save(data: dict) -> None:
    tmp = STORE.with_suffix(".tmp")
    tmp.write_bytes(_protect(json.dumps(data).encode("utf-8")))
    tmp.replace(STORE)


def get(key: str, default=None):
    return load().get(key, default)


def put(key: str, value) -> None:
    data = load()
    data[key] = value
    save(data)
