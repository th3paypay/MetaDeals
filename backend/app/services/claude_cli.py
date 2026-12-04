"""Claude via the official Claude Code CLI (`claude -p`) on Alex's own subscription.

Auth: CLAUDE_CODE_OAUTH_TOKEN from `claude setup-token`, read from a 0600 secrets file and passed only to the
child process. Any ANTHROPIC_API_KEY / base URL is stripped from the child's environment so the subscription is
always what's used. Only used when the local model is unsure or the card is valuable (see pipeline.py).
"""

import asyncio
import base64
import json
import logging
import os
import shutil
import tempfile
import time
from pathlib import Path

from ..config import get_settings

log = logging.getLogger(__name__)
_image_mode: str | None = None  # "stream" (inline image block) or "read" (Read tool on a temp file); learned at runtime


class ClaudeCliError(Exception):
    pass


def _token() -> str | None:
    p = Path(get_settings().claude_cli_token_file)
    try:
        t = p.read_text().strip()
    except OSError:
        return None
    return t or None


def available() -> bool:
    return bool(shutil.which("claude") and _token())


def status() -> dict:
    tok = _token()
    return {"cli_installed": bool(shutil.which("claude")), "token": "present" if tok else "missing",
            "model": get_settings().claude_cli_model, "image_mode": _image_mode}


def _env() -> dict:
    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "TZ")}
    keep["CLAUDE_CODE_OAUTH_TOKEN"] = _token() or ""
    keep["DISABLE_AUTOUPDATER"] = "1"
    keep["DISABLE_TELEMETRY"] = "1"
    return keep


async def _exec(args: list[str], stdin: bytes | None, timeout: float, cwd: str) -> list[dict]:
    proc = await asyncio.create_subprocess_exec(
        "claude", *args, cwd=cwd, env=_env(),
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(stdin), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        raise ClaudeCliError(f"claude -p timed out after {timeout:.0f}s")
    events = []
    for line in out.decode(errors="replace").splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                events.append(json.loads(line))
            except ValueError:
                pass
    if not events:
        raise ClaudeCliError(f"claude -p exit {proc.returncode}: {err.decode(errors='replace')[-300:]}")
    return events


async def run(prompt: str, *, image: bytes | None = None, images: list[bytes] | None = None, schema: dict | None = None,
              model: str | None = None,
              system: str | None = None, mcp_tools: list[str] | None = None, effort: str | None = None,
              tools: list[str] | None = None,
              timeout: float = 150) -> dict:
    """One headless Claude Code turn. Returns {"structured", "text", "model", "usage", "cost_usd", "secs", "image_mode"}.
    images: several photos in one turn (sent inline; the Read-tool fallback only gets the first)."""
    global _image_mode
    pics = list(images or []) or ([image] if image else [])
    image = pics[0] if pics else None
    if not available():
        raise ClaudeCliError("Claude CLI not set up: run `claude setup-token` and save the token (see README)")
    s = get_settings()
    base = ["-p", "--output-format", "stream-json", "--verbose", "--no-session-persistence",
            "--model", model or s.claude_cli_model, "--permission-mode", "default"]
    if effort:
        base += ["--effort", effort]
    if schema:
        base += ["--json-schema", json.dumps(schema)]
    if system:
        base += ["--system-prompt", system]
    if mcp_tools:
        cfg = {"mcpServers": {"cardscout": {"type": "http", "url": s.mcp_internal_url}}}
        base += ["--mcp-config", json.dumps(cfg), "--strict-mcp-config", "--allowedTools", ",".join(mcp_tools)]
    else:
        base += ["--strict-mcp-config"]
    # built-in tools (e.g. WebSearch, WebFetch) for questions that need fresh facts; none by default
    allow = ",".join(tools or [])
    tool_args = ["--tools", allow] + (["--allowedTools", allow] if allow else [])

    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="cs-claude-") as cwd:
        modes = [_image_mode] if _image_mode else ["stream", "read"]
        last_err: Exception | None = None
        for mode in (modes if image else [None]):
            try:
                if mode == "stream":
                    msg = {"type": "user", "message": {"role": "user", "content": [
                        *({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                       "data": base64.standard_b64encode(p).decode()}} for p in pics),
                        {"type": "text", "text": prompt}]}}
                    args = base + ["--input-format", "stream-json"] + tool_args
                    events = await _exec(args, (json.dumps(msg) + "\n").encode(), timeout, cwd)
                elif mode == "read":
                    path = Path(cwd) / "card.jpg"
                    path.write_bytes(image)
                    read = ",".join(["Read", *(tools or [])])
                    args = base + ["--tools", read, "--allowedTools", read, "--add-dir", cwd]
                    events = await _exec(args + ["--", f"First read the image file {path}. {prompt}"], None, timeout, cwd)
                else:
                    args = base + ([] if mcp_tools else tool_args)
                    # "--" ends the option list: --tools/--allowedTools take lists and would swallow the prompt
                    events = await _exec(args + ["--", prompt], None, timeout, cwd)
                result = next((e for e in reversed(events) if e.get("type") == "result"), None)
                if not result or result.get("is_error"):
                    raise ClaudeCliError(f"claude -p error: {str((result or {}).get('result') or (result or {}).get('subtype'))[:300]}")
                structured = result.get("structured_output")
                if schema and structured is None:
                    raise ClaudeCliError("claude -p returned no structured_output")
                if mode:
                    _image_mode = mode
                init = next((e for e in events if e.get("type") == "system"), {})
                return {"structured": structured, "text": result.get("result"), "model": init.get("model"),
                        "usage": result.get("usage"), "cost_usd": result.get("total_cost_usd"),
                        "secs": round(time.time() - t0, 2), "image_mode": mode}
            except ClaudeCliError as e:
                last_err = e
                log.warning("claude -p (%s) failed: %s", mode, e)
        raise last_err or ClaudeCliError("claude -p failed")
