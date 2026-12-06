"""MCP stdio server exposing the logged-in Claude Code CLI (`claude -p`) as tools.

Why a CLI bridge: the only sanctioned way to drive a Claude subscription from
another program is the official Claude Code CLI. This server never reads,
copies or forwards Claude's OAuth credentials; it only spawns `claude`.

Stdlib only. Protocol: newline-delimited JSON-RPC 2.0 over stdin/stdout.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

SERVER_NAME = "claude-cli-bridge"
SERVER_VERSION = "1.0.0"
SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_TIMEOUT_S = 900
MAX_RESULT_CHARS = 60_000

# Variables that would silently switch `claude` from subscription auth to
# pay-per-token API billing or a third-party endpoint.
STRIPPED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
                "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX")

READ_ONLY_TOOLS = "Read,Grep,Glob,WebSearch,WebFetch"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "ask_claude",
        "description": (
            "Delegate a task to Claude (Anthropic) through the user's Claude subscription "
            "via the local Claude Code CLI. Use for hard reasoning, code review, tricky "
            "debugging, or final quality checks. Each call consumes the user's limited "
            "subscription quota: batch questions into one call, send self-contained "
            "prompts with file paths, and do not use it for trivial work. "
            "mode='read' (default) lets Claude read/search files only; mode='edit' lets it "
            "edit files inside cwd (no shell). Returns Claude's final answer plus a "
            "session_id usable with resume_session_id for follow-ups."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "Complete, self-contained task for Claude."},
                "cwd": {"type": "string", "description": "Absolute working directory Claude may read (and edit in mode='edit')."},
                "mode": {"type": "string", "enum": ["read", "edit"], "default": "read"},
                "model": {"type": "string", "description": "Optional Claude model alias, e.g. 'sonnet', 'opus', 'haiku'."},
                "resume_session_id": {"type": "string", "description": "Continue a previous ask_claude conversation."},
                "timeout_s": {"type": "integer", "minimum": 30, "maximum": 3600, "default": DEFAULT_TIMEOUT_S},
            },
            "required": ["prompt"],
            "additionalProperties": False,
        },
    },
    {
        "name": "claude_status",
        "description": "Check whether the Claude Code CLI is installed and logged in to the subscription. Cheap; call before a long plan that depends on Claude.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
]


def find_claude() -> str | None:
    override = os.environ.get("CLAUDE_CLI_PATH")
    if override and Path(override).is_file():
        return override
    found = shutil.which("claude")
    if found:
        return found
    fallback = Path.home() / ".local" / "bin" / ("claude.exe" if os.name == "nt" else "claude")
    return str(fallback) if fallback.is_file() else None


def child_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in STRIPPED_ENV}
    # The harness scrubs *KEY*/*TOKEN* names but the CLI still needs a home dir to find its login.
    env.setdefault("USERPROFILE", str(Path.home()))
    env.setdefault("HOME", str(Path.home()))
    return env


def run(cmd: list[str], stdin: str | None, cwd: str | None, timeout_s: int) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd, input=stdin, cwd=cwd, env=child_env(), capture_output=True,
        text=True, encoding="utf-8", errors="replace", timeout=timeout_s,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def claude_status() -> str:
    exe = find_claude()
    if not exe:
        return "Claude Code CLI not found. Install it and run `claude` once to log in."
    proc = run([exe, "auth", "status"], None, None, 60)
    try:
        info = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return f"Could not parse `claude auth status` (exit {proc.returncode}): {proc.stdout[:500]} {proc.stderr[:500]}"
    safe = {k: info.get(k) for k in ("loggedIn", "authMethod", "apiProvider", "subscriptionType") if k in info}
    hint = "" if info.get("loggedIn") else " -> user must run `claude` in a terminal and /login with the Claude subscription."
    return json.dumps(safe) + hint


def ask_claude(args: dict[str, Any]) -> tuple[str, bool]:
    exe = find_claude()
    if not exe:
        return "Claude Code CLI not found.", True
    prompt = str(args.get("prompt", "")).strip()
    if not prompt:
        return "prompt is required", True
    cwd = args.get("cwd") or None
    if cwd and not Path(cwd).is_dir():
        return f"cwd does not exist: {cwd}", True
    mode = args.get("mode", "read")
    timeout_s = int(args.get("timeout_s") or DEFAULT_TIMEOUT_S)

    cmd = [exe, "-p", "--output-format", "json"]
    if mode == "edit":
        cmd += ["--permission-mode", "acceptEdits", "--allowedTools", READ_ONLY_TOOLS + ",Edit,Write"]
    else:
        cmd += ["--allowedTools", READ_ONLY_TOOLS]
    if args.get("model"):
        cmd += ["--model", str(args["model"])]
    if args.get("resume_session_id"):
        cmd += ["--resume", str(args["resume_session_id"])]

    try:
        proc = run(cmd, prompt, cwd, timeout_s)
    except subprocess.TimeoutExpired:
        return f"Claude timed out after {timeout_s}s.", True

    try:
        out = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return f"Claude CLI failed (exit {proc.returncode}): {(proc.stdout + proc.stderr)[:2000]}", True

    result = str(out.get("result") or "")
    is_error = bool(out.get("is_error")) or proc.returncode != 0
    if is_error and "authenticate" in result.lower():
        result += "\n[bridge] Claude CLI is logged out. Ask the user to run `claude` in a terminal and /login."
    if len(result) > MAX_RESULT_CHARS:
        result = result[:MAX_RESULT_CHARS] + "\n[bridge] truncated"
    meta = {
        "session_id": out.get("session_id"),
        "num_turns": out.get("num_turns"),
        "duration_s": round((out.get("duration_ms") or 0) / 1000, 1),
    }
    return f"{result}\n\n[claude meta] {json.dumps(meta)}", is_error


def reply(msg_id: Any, result: Any = None, error: dict[str, Any] | None = None) -> None:
    payload: dict[str, Any] = {"jsonrpc": "2.0", "id": msg_id}
    if error is not None:
        payload["error"] = error
    else:
        payload["result"] = result
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle(msg: dict[str, Any]) -> None:
    method = msg.get("method")
    msg_id = msg.get("id")
    if msg_id is None:
        return  # notification (initialized, cancelled, ...)
    params = msg.get("params") or {}

    if method == "initialize":
        requested = params.get("protocolVersion")
        version = requested if requested in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
        reply(msg_id, {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": (
                "ask_claude spends the user's Claude subscription quota (rolling usage limits). "
                "Use it for high-value reasoning/review, not routine work free models can do."
            ),
        })
    elif method == "ping":
        reply(msg_id, {})
    elif method == "tools/list":
        reply(msg_id, {"tools": TOOLS})
    elif method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "ask_claude":
            text, is_error = ask_claude(args)
        elif name == "claude_status":
            text, is_error = claude_status(), False
        else:
            reply(msg_id, error={"code": -32602, "message": f"unknown tool {name}"})
            return
        reply(msg_id, {"content": [{"type": "text", "text": text}], "isError": is_error})
    else:
        reply(msg_id, error={"code": -32601, "message": f"method not found: {method}"})


def main() -> None:
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    for line in sys.stdin:
        line = line.strip().lstrip("﻿")
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            reply(None, error={"code": -32700, "message": "parse error"})
            continue
        try:
            handle(msg)
        except Exception as exc:  # keep the server alive; surface the failure to the caller
            reply(msg.get("id"), error={"code": -32603, "message": f"{type(exc).__name__}: {exc}"})


if __name__ == "__main__":
    main()
