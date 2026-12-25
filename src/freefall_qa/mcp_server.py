"""Profile-driven MCP server wrapper around a local Freefall brain process."""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import time
import uuid
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from PIL import Image, ImageChops, ImageStat

from .capture import (
    build_contact_sheet,
    capture_window_pw,
    frame_signature,
    image_stats,
    save_roi_png,
)
from .keys import parse_command
from .ledger import append_finding, read_findings_summary
from .linter import lint_texts
from .profile import TargetProfile
from .upstream import assert_upstream_compat
from .win32 import kill_owned_pids, list_pids_by_name, record_desktop_context, sanitized_child_env

_RESERVED_CRAWL_FLAGS = frozenset(
    {
        "--profile",
        "--game-dir",
        "--ledger-dir",
        "--output-dir",
        "--status-file",
        "--steps",
        "--label",
    }
)
_RESERVED_BRAIN_FLAGS = frozenset({"--serve", "--port"})
_ACT_FAILURE_TOKENS = ("denied", "refused", "blocked", "skipped", "error", "failed", "invalid")
_TARGET_BRIDGE_OPS = frozenset({"observe", "act", "decide", "run_task", "point"})


def sanitized_client_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """Strip secret-bearing environment variables before spawning child client/crawler processes."""
    return sanitized_child_env(env=env)


def _split_cli_args(raw: str) -> list[str]:
    """Split CLI flags while preserving Windows backslashes."""
    text = (raw or "").strip()
    if not text:
        return []
    tokens = shlex.split(text, posix=(os.name != "nt"))
    cleaned: list[str] = []
    for tok in tokens:
        if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ('"', "'"):
            cleaned.append(tok[1:-1])
        else:
            cleaned.append(tok)
    return cleaned


def _check_reserved_flags(tokens: list[str], reserved: frozenset[str], err_code: str) -> str | None:
    for tok in tokens:
        flag = tok.split("=", 1)[0].strip().lower()
        if flag in reserved:
            return f"{err_code}: refusing to override reserved flag {flag}"
    return None


def _read_tail(path: Path, max_chars: int = 2000) -> str:
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-max_chars:]
    except OSError:
        return ""


def _parse_status_age_s(updated_at: object) -> float | None:
    if not isinstance(updated_at, str) or not updated_at.strip():
        return None
    try:
        dt = datetime.strptime(updated_at.strip(), "%Y-%m-%d %H:%M:%S")
        return max(0.0, (datetime.now() - dt).total_seconds())
    except ValueError:
        return None


def _act_response_error(resp: object) -> str | None:
    if isinstance(resp, dict) and resp.get("ok") is False:
        return str(resp.get("error") or "act_failed")
    if isinstance(resp, list):
        for item in resp:
            low = str(item).lower()
            if any(tok in low for tok in _ACT_FAILURE_TOKENS):
                return str(item)[:180]
    return None


def make_stale_checker(grace_s: float, mean_diff_limit: float, dispatch_mod):
    """Build a tolerance-patched Freefall stale() check for animated game frames."""

    def patched_stale(cmd, frame, latest, now):
        if cmd.verb in dispatch_mod.ELEMENT_REF_VERBS or cmd.verb in dispatch_mod.READS_ITS_FRAME:
            return False
        point = dispatch_mod.target(cmd, frame)
        if not point or latest is frame:
            return False
        if (frame.width, frame.height, frame.meta.get("display")) != (
            latest.width,
            latest.height,
            latest.meta.get("display"),
        ):
            return True
        if now - frame.t <= grace_s:
            return False
        if frame.jpeg == latest.jpeg:
            return False
        x, y = point["x"], point["y"]
        u, v = cmd.args.get("x2", x), cmd.args.get("y2", y)
        box = (
            max(0, min(x, u) - 8),
            max(0, min(y, v) - 8),
            min(frame.width, max(x, u) + 9),
            min(frame.height, max(y, v) + 9),
        )
        with Image.open(BytesIO(frame.jpeg)) as im_old, Image.open(BytesIO(latest.jpeg)) as im_new:
            diff = ImageChops.difference(
                im_old.crop(box).convert("RGB"),
                im_new.crop(box).convert("RGB"),
            )
            mean_diff = sum(ImageStat.Stat(diff).mean) / 3.0
        return mean_diff > mean_diff_limit

    return patched_stale


def control_file_for(port: int) -> Path:
    return Path.home() / ".freefall" / f"control-{port}.json"


def is_control_alive(port: int) -> bool:
    path = control_file_for(port)
    if not path.is_file():
        return False
    try:
        endpoint = json.loads(path.read_text(encoding="utf-8"))
        ctrl_port = int(endpoint["port"])
        with socket.create_connection(("127.0.0.1", ctrl_port), timeout=0.5):
            return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def wait_for_control(port: int, proc: subprocess.Popen, timeout_s: float = 10.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"ERR_FFQA_SERVE_EXITED: returncode={proc.returncode}")
        if is_control_alive(port):
            return
        time.sleep(0.15)
    raise RuntimeError(f"ERR_FFQA_SERVE_TIMEOUT: control port not ready for {port}")


class TargetOnlyBridge:
    """Fail-closed Freefall MCP bridge that never falls back to full-desktop local capture."""

    def __init__(
        self,
        port: int,
        *,
        session_active_fn: Callable[[], bool] | None = None,
    ) -> None:
        self.port = int(port)
        self.session_active_fn = session_active_fn

    async def close(self) -> None:
        return None

    async def _open_connection(self, path: Path):
        if sys.platform == "win32":
            endpoint = json.loads(path.read_text(encoding="utf-8"))
            ctrl_port = int(endpoint["port"])
            token = endpoint["token"]
            if not isinstance(token, str):
                raise ValueError("ERR_FFQA_TARGET_SESSION_UNAVAILABLE: invalid control token")
            async with asyncio.timeout(5):
                reader, writer = await asyncio.open_connection("127.0.0.1", ctrl_port, limit=16 << 20)
            return reader, writer, token
        reader, writer = await asyncio.open_unix_connection(str(path), limit=16 << 20)
        return reader, writer, None

    async def call(self, op: str, **args):
        if op in _TARGET_BRIDGE_OPS and self.session_active_fn is not None and not self.session_active_fn():
            raise ValueError(
                "ERR_FFQA_TARGET_SESSION_UNAVAILABLE: launch the target client before calling "
                f"'{op}' (local desktop fallback is disabled)"
            )
        path = control_file_for(self.port)
        if not path.is_file():
            raise ValueError(
                f"ERR_FFQA_TARGET_SESSION_UNAVAILABLE: control endpoint missing for port {self.port}"
            )
        try:
            reader, writer, token = await self._open_connection(path)
        except Exception as exc:
            raise ValueError(
                f"ERR_FFQA_TARGET_SESSION_UNAVAILABLE: cannot reach brain on port {self.port}: {exc}"
            ) from exc
        request = dict(op=op, **args)
        if token is not None:
            request["token"] = token
        try:
            writer.write(json.dumps(request).encode("utf-8") + b"\n")
            await writer.drain()
            raw = await reader.readline()
            if not raw:
                raise ValueError("ERR_FFQA_TARGET_SESSION_UNAVAILABLE: empty brain response")
            response = json.loads(raw)
        finally:
            writer.close()
        if "error" in response:
            raise ValueError(str(response["error"]))
        if "value" in response:
            return response["value"]
        raise ValueError("ERR_FFQA_TARGET_SESSION_UNAVAILABLE: unexpected brain payload")


def start_brain_if_needed(
    profile: TargetProfile,
    scratch_dir: Path,
) -> tuple[subprocess.Popen | None, object | None]:
    """Start a local Freefall brain subprocess unless its control port is already alive."""
    port = int(os.environ.get("FREEFALL_PORT", str(profile.freefall.port)))
    if is_control_alive(port):
        return None, None
    if profile.source_path is None:
        raise ValueError("ERR_FFQA_PROFILE_PATH_REQUIRED: save profile to disk before spawning MCP brain")

    extra_raw = os.environ.get("FREEFALL_EXTRA_ARGS", "").strip()
    extra_args = _split_cli_args(extra_raw) if extra_raw else []
    reserved_err = _check_reserved_flags(extra_args, _RESERVED_BRAIN_FLAGS, "ERR_FFQA_RESERVED_ARG_OVERRIDE")
    if reserved_err:
        raise ValueError(reserved_err)
    cmd = [
        sys.executable,
        "-m",
        "freefall_qa",
        "mcp",
        "--profile",
        str(profile.source_path),
        "--serve",
        "--port",
        str(port),
        *extra_args,
    ]
    scratch_dir.mkdir(parents=True, exist_ok=True)
    stderr_path = scratch_dir / f"{profile.target.tool_prefix}_brain_stderr.log"
    stderr_fh = stderr_path.open("a", encoding="utf-8")
    stderr_fh.write(f"\n--- freefall-qa brain start {time.strftime('%Y-%m-%d %H:%M:%S')} port={port} ---\n")
    stderr_fh.flush()

    env = os.environ.copy()
    if not env.get("FREEFALL_PROVIDER", "").strip():
        env["FREEFALL_PROVIDER"] = profile.freefall.provider
    if not env.get("FREEFALL_DECIDER", "").strip():
        env["FREEFALL_DECIDER"] = profile.freefall.decider
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=stderr_fh,
        env=env,
    )
    try:
        wait_for_control(port, proc, timeout_s=10.0)
    except Exception:
        stop_brain(proc, stderr_fh)
        raise
    return proc, stderr_fh


def stop_brain(proc: subprocess.Popen | None, stderr_fh: object | None) -> None:
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3.0)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except Exception:
                pass
    if stderr_fh is not None:
        try:
            stderr_fh.close()
        except Exception:
            pass


def run_serve(profile: TargetProfile, serve_args: list[str]) -> int:
    """Run `freefall serve` with in-memory session-header and stale-frame patches."""
    assert_upstream_compat()
    from freefall.cli import main as freefall_cli_main
    from freefall.providers.openai_compatible import OpenAICompatibleProvider
    from freefall.server import dispatch as ff_dispatch

    session_id = str(uuid.uuid4())
    orig_headers = OpenAICompatibleProvider.headers

    def patched_headers(self):
        headers = orig_headers(self)
        try:
            host = (urlsplit(self.base_url or "").hostname or "").lower()
        except ValueError:
            host = ""
        if host == "opencode.ai" or host.endswith(".opencode.ai"):
            headers.setdefault("x-opencode-session", session_id)
        return headers

    OpenAICompatibleProvider.headers = patched_headers

    prefix_env = profile.target.tool_prefix.upper()
    grace_s = float(
        os.environ.get(f"FREEFALL_{prefix_env}_STALE_GRACE_S", str(profile.freefall.stale_grace_s))
    )
    mean_diff_limit = float(
        os.environ.get(
            f"FREEFALL_{prefix_env}_STALE_MEAN_DIFF",
            str(profile.freefall.stale_mean_diff),
        )
    )
    ff_dispatch.stale = make_stale_checker(grace_s, mean_diff_limit, ff_dispatch)

    effective_args = list(serve_args)
    if "--provider" not in effective_args and not any(a.startswith("--provider=") for a in effective_args):
        provider = os.environ.get("FREEFALL_PROVIDER", "").strip() or profile.freefall.provider
        effective_args.extend(["--provider", provider])
    if "--decider" not in effective_args and not any(a.startswith("--decider=") for a in effective_args):
        decider = os.environ.get("FREEFALL_DECIDER", "").strip() or profile.freefall.decider
        effective_args.extend(["--decider", decider])

    return int(freefall_cli_main(["serve", *effective_args]) or 0)


def _register_tool(mcp_server, tool_name: str, fn):
    fn.__name__ = tool_name
    fn.__qualname__ = tool_name
    tool_fn = mcp_server.tool
    try:
        sig = inspect.signature(tool_fn)
        supports_name = "name" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
    except (TypeError, ValueError):
        supports_name = False
    if supports_name:
        return tool_fn(name=tool_name)(fn)
    return tool_fn()(fn)


def register_profile_tools(
    mcp_server,
    profile: TargetProfile,
    bridge=None,
    *,
    capture_fn: Callable[[int], tuple[Image.Image, dict]] | None = None,
) -> list[str]:
    """Register the 10 profile-prefixed MCP tools on `mcp_server` and attach cleanup hook."""
    prefix = profile.target.tool_prefix
    exe_name = profile.target.exe_name
    logical_w, logical_h = profile.logical_size
    port = int(os.environ.get("FREEFALL_PORT", str(profile.freefall.port)))
    scratch = profile.resolved_scratch_dir()
    default_game_dir = str(profile.resolved_game_dir() or "")
    default_ledger_dir = str(profile.resolved_ledger_dir())
    client_python = profile.resolved_client_python()
    cap_impl = capture_fn or (lambda hwnd: capture_window_pw(int(hwnd), pw_flag=profile.capture.pw_flag))

    client_status_path = scratch / f"{prefix}_client_status.json"
    crawl_status_path = scratch / f"{prefix}_crawl_status.json"
    crawl_stdout_path = scratch / f"{prefix}_crawl_stdout.log"
    client_cmd_log_path = scratch / f"{prefix}_client_commands.jsonl"
    client_log_path = scratch / f"{prefix}_client.log"
    client_stdout_path = scratch / f"{prefix}_client_stdout.log"
    client_latest_native_path = scratch / f"{prefix}_latest_native.png"
    client_textdraw_path = scratch / f"{prefix}_textdraw_recent.json"
    qa_findings_path = scratch / f"{prefix}_qa_findings.jsonl"
    qa_findings_prev_path = scratch / f"{prefix}_qa_findings_prev.jsonl"

    proc_state: dict = {
        "client_proc": None,
        "client_log_fh": None,
        "crawl_proc": None,
        "crawl_log_fh": None,
    }

    def _close_fh(key: str) -> None:
        fh = proc_state.get(key)
        if fh is not None:
            try:
                fh.close()
            except Exception:
                pass
            proc_state[key] = None

    def _read_status_dict() -> dict | None:
        if not client_status_path.is_file():
            return None
        try:
            return json.loads(client_status_path.read_text(encoding="utf-8"))
        except Exception as exc:
            return {"parse_error": f"{type(exc).__name__}: {exc}"}

    def _session_is_alive() -> bool:
        proc = proc_state.get("client_proc")
        if proc is not None and proc.poll() is None:
            return True
        st = _read_status_dict()
        if isinstance(st, dict) and st.get("state") == "streaming":
            age = _parse_status_age_s(st.get("updated_at"))
            return age is not None and age <= 15.0
        return False

    def _stop_crawl() -> None:
        proc = proc_state.get("crawl_proc")
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=5.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
        _close_fh("crawl_log_fh")

    def _stop_client() -> dict:
        _stop_crawl()
        proc = proc_state.get("client_proc")
        client_killed = False
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=5.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
            client_killed = True
        _close_fh("client_log_fh")

        # Only terminate PIDs explicitly tracked as owned by our launched client session.
        owned: dict[int, int | None] = {}
        st = _read_status_dict()
        if isinstance(st, dict) and isinstance(st.get("owned_pids"), dict):
            for raw_pid, ctime in st["owned_pids"].items():
                try:
                    owned[int(raw_pid)] = None if ctime is None else int(ctime)
                except (TypeError, ValueError):
                    continue
        killed_pids = kill_owned_pids(owned) if owned else []
        remaining_pids = [pid for pid in list_pids_by_name(exe_name) if pid in owned] if (exe_name and owned) else []
        return {
            "client_killed": client_killed,
            "killed_pids": killed_pids,
            "remaining_pids": remaining_pids,
        }

    def _read_td_items() -> list[dict]:
        if not client_textdraw_path.is_file():
            return []
        try:
            data = json.loads(client_textdraw_path.read_text(encoding="utf-8"))
            return list(data.get("items") or [])
        except Exception:
            return []

    def _extract_text(item: dict) -> str:
        return str(item.get("text") or item.get("decoded_text") or item.get("text_cp949") or "")

    def _capture_sync_with_fallback(hwnd: int | None, st: dict | None) -> tuple[Image.Image | None, str]:
        if capture_fn is not None:
            try:
                img, _ = capture_fn(int(hwnd or 0))
                return img, "injected_capture"
            except Exception:
                return None, "capture_error"

        alive = _session_is_alive()
        use_d3d9 = profile.capture.mode == "d3d9" or bool(isinstance(st, dict) and st.get("use_d3d9_capture"))
        if use_d3d9:
            if isinstance(st, dict) and st.get("d3d9_capture_degraded"):
                return None, "d3d9_capture_degraded"
            if alive and client_latest_native_path.is_file():
                try:
                    with Image.open(client_latest_native_path) as opened:
                        return opened.copy(), "d3d9_latest_native"
                except Exception:
                    pass
            return None, "d3d9_native_unavailable"

        if hwnd:
            try:
                img, meta = cap_impl(int(hwnd))
                if float(meta.get("non_black_ratio", 1.0)) > 0.0:
                    return img, "live_capture"
                if alive and client_latest_native_path.is_file():
                    with Image.open(client_latest_native_path) as opened:
                        return opened.copy(), "session_latest_native"
                return img, "live_capture_blank"
            except Exception:
                pass

        if alive and client_latest_native_path.is_file():
            try:
                with Image.open(client_latest_native_path) as opened:
                    return opened.copy(), "session_latest_native"
            except Exception:
                pass
        return None, "no_capture_source_available"

    registered: list[str] = []

    def launch_client(mode: str = "background", game_dir: str = "") -> dict:
        """Launch the configured target client in background mode and stream to Freefall."""
        if mode not in ("dry-run", "background"):
            return {"ok": False, "error": f"invalid mode: {mode}"}
        proc = proc_state.get("client_proc")
        if proc is not None and proc.poll() is None:
            return {"ok": False, "error": "client_already_running", "client_pid": proc.pid}
        existing_pids = list_pids_by_name(exe_name) if exe_name else []
        if existing_pids:
            return {"ok": False, "error": f"target_already_running:{existing_pids}"}
        if profile.source_path is None:
            return {"ok": False, "error": "profile_source_path_missing"}

        for stale in (client_status_path, client_latest_native_path, client_textdraw_path):
            if stale.exists():
                try:
                    stale.unlink()
                except OSError:
                    pass
        if qa_findings_path.exists():
            try:
                os.replace(qa_findings_path, qa_findings_prev_path)
            except OSError:
                pass
        _close_fh("client_log_fh")
        scratch.mkdir(parents=True, exist_ok=True)
        log_fh = client_stdout_path.open("w", encoding="utf-8", errors="replace")
        effective_game_dir = game_dir or default_game_dir
        fps_val = os.environ.get(f"FREEFALL_{prefix.upper()}_FPS", str(profile.freefall.fps)).strip()
        cmd = [
            client_python,
            "-u",
            "-m",
            "freefall_qa",
            "client",
            "--profile",
            str(profile.source_path),
            "--mode",
            mode,
            "--fps",
            fps_val or str(profile.freefall.fps),
            "--ws-url",
            f"ws://127.0.0.1:{port}/v1/session",
            "--snapshot-dir",
            str(scratch),
            "--status-file",
            str(client_status_path),
        ]
        if effective_game_dir:
            cmd.extend(["--game-dir", effective_game_dir])
        proc = subprocess.Popen(
            cmd,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=sanitized_client_env(),
        )
        proc_state["client_proc"] = proc
        proc_state["client_log_fh"] = log_fh

        deadline = time.monotonic() + 28.0
        while time.monotonic() < deadline:
            st = _read_status_dict()
            if st and st.get("state") == "streaming":
                return {"ok": True, "client_pid": proc.pid, "status": st}
            if proc.poll() is not None:
                _close_fh("client_log_fh")
                return {
                    "ok": False,
                    "error": f"client_exited:{proc.returncode}",
                    "status": st,
                    "log_tail": _read_tail(client_stdout_path),
                }
            time.sleep(0.15)
        return {
            "ok": False,
            "error": "client_streaming_timeout",
            "client_pid": proc.pid,
            "status": _read_status_dict(),
            "log_tail": _read_tail(client_stdout_path),
        }

    def client_status() -> dict:
        """Return target client running state, status JSON, recent commands, and log tail."""
        proc = proc_state.get("client_proc")
        running = proc is not None and proc.poll() is None
        recent_cmds: list[dict] = []
        if client_cmd_log_path.is_file():
            try:
                for ln in client_cmd_log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-10:]:
                    try:
                        recent_cmds.append(json.loads(ln))
                    except json.JSONDecodeError:
                        pass
            except OSError:
                pass
        return {
            "running": running,
            "client_pid": None if proc is None else proc.pid,
            "returncode": None if proc is None else proc.poll(),
            "target_pids": list_pids_by_name(exe_name) if exe_name else [],
            "status": _read_status_dict(),
            "recent_commands": recent_cmds,
            "log_tail": _read_tail(client_log_path),
        }

    def stop_client() -> dict:
        """Stop the owned target client and its tracked target process."""
        return _stop_client()

    def save_roi(
        x: int = 0,
        y: int = 0,
        w: int = logical_w,
        h: int = logical_h,
        label: str = "roi",
    ):
        """Capture a 1:1 PNG crop mapped from logical coordinates."""
        from mcp.types import ImageContent, TextContent

        st = _read_status_dict()
        hwnd = st.get("window", {}).get("hwnd") if isinstance(st, dict) and isinstance(st.get("window"), dict) else None
        img, source = _capture_sync_with_fallback(hwnd, st)
        if img is None:
            return [
                TextContent(
                    type="text",
                    text=json.dumps({"ok": False, "error": source}),
                )
            ]

        safe_label = re.sub(r"[^a-zA-Z0-9_-]+", "_", (label or "roi")).strip("_")[:40] or "roi"
        out_path = scratch / f"{prefix}_roi_{safe_label}.png"
        try:
            meta = save_roi_png(img, x, y, w, h, out_path, logical_size=(logical_w, logical_h))
            meta["ok"] = True
            meta["source"] = source
            meta["session_id"] = st.get("session_id") if isinstance(st, dict) else None
            if source in ("d3d9_latest_native", "session_latest_native") and isinstance(st, dict):
                meta["latest_native_seq"] = st.get("latest_native_seq")
                meta["latest_native_at"] = st.get("latest_native_at")
                meta["latest_native_input_gen"] = st.get("latest_native_input_gen")
            buf = BytesIO()
            with Image.open(out_path) as cropped:
                cropped.save(buf, format="PNG")
            b64_png = base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception as exc:
            return [
                TextContent(
                    type="text",
                    text=json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}),
                )
            ]
        return [
            TextContent(type="text", text=json.dumps(meta, ensure_ascii=False)),
            ImageContent(type="image", data=b64_png, mimeType="image/png"),
        ]

    def recent_textdraw(limit: int = 32) -> dict:
        """Return recent decoded text strings captured by the target Frida adapter."""
        lim = max(1, min(64, int(limit)))
        if not client_textdraw_path.is_file():
            return {"ok": False, "error": "textdraw_file_not_ready", "items": []}
        try:
            data = json.loads(client_textdraw_path.read_text(encoding="utf-8"))
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "items": []}
        items = data.get("items") or []
        return {
            "ok": True,
            "session_id": data.get("session_id"),
            "updated_at": data.get("updated_at"),
            "hooks": data.get("hooks"),
            "count": data.get("count", 0),
            "returned": min(len(items), lim),
            "items": items[-lim:],
        }

    def log_finding(
        scene: str,
        category: str = "ok",
        severity: str = "info",
        text_seen: str = "",
        note: str = "",
        roi_path: str = "",
    ) -> dict:
        """Append one structured QA finding to the profile findings JSONL log."""
        items = _read_td_items()
        top5 = [_extract_text(it) for it in items[-5:]]
        return append_finding(
            qa_findings_path,
            scene=scene,
            category=category,
            severity=severity,
            text_seen=text_seen,
            note=note,
            roi_path=roi_path,
            textdraw_top5=top5,
        )

    def watchdog_check(stall_threshold_s: float = 20.0) -> dict:
        """Check client liveness, status freshness, frame-stall timer, Frida counters, and findings."""
        proc = proc_state.get("client_proc")
        running = proc is not None and proc.poll() is None
        target_pids = list_pids_by_name(exe_name) if exe_name else []
        st = _read_status_dict() or {}
        watchdog = st.get("watchdog") if isinstance(st.get("watchdog"), dict) else {}
        frida_st = st.get("frida") if isinstance(st.get("frida"), dict) else {}
        counts = frida_st.get("counts") if isinstance(frida_st.get("counts"), dict) else {}
        findings_count, recent_findings = read_findings_summary(qa_findings_path, tail=3)

        same_frame_s = float(watchdog.get("same_frame_s") or 0.0)
        status_age_s = _parse_status_age_s(st.get("updated_at"))
        degraded = bool(st.get("d3d9_capture_degraded"))
        threshold = max(1.0, float(stall_threshold_s))
        stall_reason = None
        if not target_pids or not running:
            health = "dead"
            stalled = True
            stall_reason = "process_not_running"
        elif status_age_s is not None and status_age_s >= threshold:
            health = "stalled"
            stalled = True
            stall_reason = "status_stale"
        elif degraded:
            health = "degraded"
            stalled = True
            stall_reason = "d3d9_capture_degraded"
        elif same_frame_s >= threshold:
            health = "stalled"
            stalled = True
            stall_reason = "frame_unchanged"
        else:
            health = "ok"
            stalled = False

        return {
            "health": health,
            "stalled": stalled,
            "stall_reason": stall_reason,
            "running": running,
            "client_pid": None if proc is None else proc.pid,
            "target_pids": target_pids,
            "session_id": st.get("session_id"),
            "status_age_s": None if status_age_s is None else round(status_age_s, 2),
            "frame_seq": st.get("frame_seq"),
            "frame_sig": watchdog.get("frame_sig"),
            "same_frame_s": same_frame_s,
            "stall_threshold_s": threshold,
            "last_cmd_age_s": watchdog.get("last_cmd_age_s"),
            "d3d9_capture_degraded": degraded,
            "d3d9_last_error": st.get("d3d9_last_error"),
            "capture_req": frida_st.get("captureReq"),
            "lastDiHr": counts.get("lastDiHr"),
            "diGetDeviceState": counts.get("diGetDeviceState"),
            "diInjected": counts.get("diInjected"),
            "setCursorPosBlocked": counts.get("setCursorPosBlocked"),
            "clipCursorBlocked": counts.get("clipCursorBlocked"),
            "textdraw_count": counts.get("textDraw"),
            "findings_count": findings_count,
            "recent_findings": recent_findings,
        }

    async def burst_capture(
        steps: int = profile.crawler.default_steps,
        advance_cmd: str = profile.crawler.default_advance_cmd,
        roi_x: int = 0,
        roi_y: int = 0,
        roi_w: int = logical_w,
        roi_h: int = logical_h,
        settle_max_ms: int = 1200,
        min_wait_ms: int = 180,
        stop_on_unchanged: bool = True,
        complete_typing: bool = True,
        skip_flash: bool = True,
        label: str = "burst",
        overwrite: bool = False,
    ):
        """Rapidly advance and capture frames into a numbered contact sheet with text linting."""
        from mcp.types import ImageContent, TextContent

        if bridge is None:
            return [
                TextContent(
                    type="text",
                    text=json.dumps({"ok": False, "error": "bridge_unavailable"}),
                )
            ]

        n_steps = max(1, min(16, int(steps)))
        settle_s = max(200, min(5000, int(settle_max_ms))) / 1000.0
        min_wait_s = max(80, min(2000, int(min_wait_ms))) / 1000.0
        safe_label = re.sub(r"[^a-zA-Z0-9_-]+", "_", (label or "burst")).strip("_")[:32] or "burst"
        if overwrite:
            burst_id = f"{time.strftime('%Y%m%dT%H%M%S')}_{uuid.uuid4().hex[:6]}"
            run_tag = safe_label
        else:
            burst_id = ""
            run_tag = ""
            for _ in range(8):
                cand_id = f"{time.strftime('%Y%m%dT%H%M%S')}_{uuid.uuid4().hex[:6]}"
                cand_tag = f"{safe_label}_{cand_id}"
                if not any(scratch.glob(f"{prefix}_burst_{cand_tag}_*.png")):
                    burst_id = cand_id
                    run_tag = cand_tag
                    break
            if not burst_id:
                return [
                    TextContent(
                        type="text",
                        text=json.dumps({"ok": False, "error": "ERR_FFQA_BURST_ID_COLLISION"}),
                    )
                ]

        st = _read_status_dict()
        hwnd = (
            st.get("window", {}).get("hwnd")
            if isinstance(st, dict) and isinstance(st.get("window"), dict)
            else None
        )
        if not hwnd and capture_fn is None and not _session_is_alive():
            return [
                TextContent(
                    type="text",
                    text=json.dumps({"ok": False, "error": "window_hwnd_missing"}),
                )
            ]

        def _read_sync_markers(status_obj: dict | None) -> tuple[int | None, int | None, int | None, bool]:
            if not isinstance(status_obj, dict) or "parse_error" in status_obj:
                return None, None, None, False
            parsed: list[int | None] = []
            status_ok = True
            for key in ("latest_native_seq", "latest_native_input_gen", "input_gen"):
                raw = status_obj.get(key)
                if raw is None:
                    parsed.append(None)
                    continue
                try:
                    parsed.append(int(raw))
                except (TypeError, ValueError):
                    parsed.append(None)
                    status_ok = False
            return parsed[0], parsed[1], parsed[2], status_ok

        async def _capture_step(
            min_seq: int | None = None,
            min_gen: int | None = None,
            wait_budget_s: float = 0.0,
        ) -> tuple[Image.Image, int | None, str, bool | None]:
            st_now = _read_status_dict()
            cur_seq, cur_gen, _, status_ok = _read_sync_markers(st_now)
            use_d3d9_now = profile.capture.mode == "d3d9" or bool(
                isinstance(st_now, dict) and st_now.get("use_d3d9_capture")
            )
            fresh: bool | None = None
            if (
                (min_seq is not None or min_gen is not None)
                and use_d3d9_now
                and capture_fn is None
                and _session_is_alive()
            ):
                # Once baseline markers are established, missing/corrupt markers must never downgrade to seq-only or legacy.
                def _is_fresh(s_val: int | None, g_val: int | None) -> bool:
                    if min_gen is not None:
                        if g_val is None or g_val <= min_gen:
                            return False
                        if min_seq is not None and (s_val is None or s_val <= min_seq):
                            return False
                        return True
                    if min_seq is not None:
                        return s_val is not None and s_val > min_seq
                    return False

                if status_ok and _is_fresh(cur_seq, cur_gen):
                    fresh = True
                elif wait_budget_s > 0.0:
                    seq_deadline = time.monotonic() + wait_budget_s
                    while time.monotonic() < seq_deadline:
                        await asyncio.sleep(0.035)
                        st_now = _read_status_dict()
                        cur_seq, cur_gen, _, status_ok = _read_sync_markers(st_now)
                        if status_ok and _is_fresh(cur_seq, cur_gen):
                            fresh = True
                            break
                    if fresh is None:
                        fresh = False
                else:
                    fresh = False
            hwnd_now = (
                st_now.get("window", {}).get("hwnd")
                if isinstance(st_now, dict) and isinstance(st_now.get("window"), dict)
                else hwnd
            )
            img_s, src_s = await asyncio.to_thread(_capture_sync_with_fallback, hwnd_now, st_now)
            cap_seq = cur_seq if src_s in ("d3d9_latest_native", "session_latest_native") else None
            if img_s is not None and src_s != "live_capture_blank":
                return img_s, cap_seq, src_s, fresh
            obs = await bridge.call("observe")
            jpeg_b64 = obs.get("jpeg") if isinstance(obs, dict) else None
            if jpeg_b64:
                with Image.open(BytesIO(base64.b64decode(jpeg_b64))) as obs_im:
                    return obs_im.convert("RGB"), None, "freefall_observe", None
            if img_s is not None:
                return img_s, cap_seq, src_s, fresh
            raise RuntimeError(src_s)

        t_start = time.monotonic()
        prev_td_t = 0
        pending_min_seq: int | None = None
        pending_min_gen: int | None = None
        verified_step_fresh: bool | None = None
        init_seq, init_gen, init_ig, init_ok = _read_sync_markers(st)
        init_cands = [v for v in (init_gen, init_ig) if v is not None]
        last_good_seq = init_seq if init_ok else None
        last_good_gen = max(init_cands) if (init_ok and init_cands) else None
        paths: list[Path] = []
        records: list[dict] = []
        total_lint_hits = 0
        typing_completes = 0
        flashes_skipped = 0
        stale_captures = 0
        stopped_reason = "completed"
        had_error = False
        adv = (advance_cmd or "").strip()

        def _snapshot_markers() -> tuple[int | None, int | None]:
            nonlocal last_good_seq, last_good_gen
            s_val, g_val, ig_val, ok_val = _read_sync_markers(_read_status_dict())
            gen_candidates = [v for v in (g_val, ig_val) if v is not None]
            eff_gen = max(gen_candidates) if gen_candidates else None
            if ok_val:
                if s_val is not None:
                    last_good_seq = s_val
                if eff_gen is not None:
                    last_good_gen = eff_gen
            return (
                s_val if s_val is not None else last_good_seq,
                eff_gen if eff_gen is not None else last_good_gen,
            )

        for idx in range(1, n_steps + 1):
            try:
                img, cap_seq, cap_src, cap_fresh = await _capture_step(
                    min_seq=pending_min_seq,
                    min_gen=pending_min_gen,
                    wait_budget_s=min(settle_s, 1.0),
                )
            except Exception as exc:
                stopped_reason = f"capture_error:{type(exc).__name__}"
                had_error = True
                break
            if skip_flash:
                for _ in range(2):
                    stats = await asyncio.to_thread(image_stats, img)
                    if float(stats.get("std", 99.0)) >= profile.capture.skip_flash_std:
                        break
                    flashes_skipped += 1
                    await asyncio.sleep(0.28)
                    try:
                        ref_budget = (
                            min(0.25, settle_s)
                            if (pending_min_seq is not None or pending_min_gen is not None)
                            else 0.0
                        )
                        img, cap_seq, cap_src, re_fresh = await _capture_step(
                            min_seq=pending_min_seq,
                            min_gen=pending_min_gen,
                            wait_budget_s=ref_budget,
                        )
                        if cap_src not in ("d3d9_latest_native", "session_latest_native"):
                            cap_fresh = None
                        elif re_fresh is not None:
                            cap_fresh = re_fresh
                    except Exception:
                        break
            if cap_src not in ("d3d9_latest_native", "session_latest_native"):
                cap_fresh = None
            if cap_fresh is True:
                pending_min_seq = None
                pending_min_gen = None
                verified_step_fresh = None
            elif cap_fresh is False:
                stale_captures += 1
                verified_step_fresh = None
            elif cap_fresh is None:
                pending_min_seq = None
                pending_min_gen = None
                if (
                    cap_src in ("d3d9_latest_native", "session_latest_native")
                    and verified_step_fresh is not None
                ):
                    cap_fresh = verified_step_fresh
                verified_step_fresh = None
            if cap_seq is not None:
                last_good_seq = cap_seq
            sig = await asyncio.to_thread(frame_signature, img)
            step_path = scratch / f"{prefix}_burst_{run_tag}_{idx:02d}.png"
            await asyncio.to_thread(
                save_roi_png,
                img,
                roi_x,
                roi_y,
                roi_w,
                roi_h,
                step_path,
                (logical_w, logical_h),
            )
            paths.append(step_path)

            td_items = _read_td_items()
            if idx == 1:
                picked = td_items[-8:]
                if td_items:
                    prev_td_t = max(int(it.get("t") or 0) for it in td_items)
            else:
                picked = [it for it in td_items if int(it.get("t") or 0) > prev_td_t]
                if td_items:
                    prev_td_t = max(prev_td_t, max(int(it.get("t") or 0) for it in td_items))

            new_texts = [_extract_text(it) for it in picked]
            unknown_flags = [bool(it.get("has_unknown_code")) for it in picked]
            lint_flags = lint_texts(new_texts, profile.lint, unknown_flags=unknown_flags)
            total_lint_hits += len(lint_flags)
            records.append(
                {
                    "idx": idx,
                    "t_rel_s": round(time.monotonic() - t_start, 2),
                    "frame_sig": sig,
                    "frame_seq": cap_seq,
                    "capture_source": cap_src,
                    "fresh": cap_fresh,
                    "roi_path": str(step_path),
                    "new_texts": new_texts,
                    "lint_flags": lint_flags,
                }
            )

            if idx < n_steps and adv:
                pre_act_seq, pre_act_gen = _snapshot_markers()
                try:
                    act_resp = await bridge.call("act", lines=[adv])
                except Exception as exc:
                    stopped_reason = f"act_error:{type(exc).__name__}:{exc}"
                    had_error = True
                    break
                act_err = _act_response_error(act_resp)
                if act_err:
                    stopped_reason = f"act_denied:{act_err}"
                    had_error = True
                    break

                try:
                    adv_kind = parse_command(adv).kind
                except Exception:
                    adv_kind = ""
                adv_expects_input_gen = adv_kind in ("click", "double", "move", "press")
                st_mode = str((_read_status_dict() or {}).get("mode") or "")
                pending_min_seq = pre_act_seq
                pending_min_gen = (
                    pre_act_gen if (adv_expects_input_gen and st_mode != "dry-run") else None
                )
                changed = False
                last_probe_fresh: bool | None = None
                if complete_typing and adv.lower().startswith("click"):
                    await asyncio.sleep(0.12)
                    try:
                        img_a, seq_a, _, fresh_a = await _capture_step(
                            min_seq=pending_min_seq,
                            min_gen=pending_min_gen,
                            wait_budget_s=min(settle_s, 1.0),
                        )
                        last_probe_fresh = fresh_a
                        if fresh_a is True:
                            pending_min_seq = None
                            pending_min_gen = None
                            verified_step_fresh = True
                        if fresh_a is False:
                            # Do not risk a double-click based on a pre-action frame.
                            changed = False
                        else:
                            sig_a = await asyncio.to_thread(frame_signature, img_a)
                            await asyncio.sleep(0.10)
                            img_b, _, _, fresh_b = await _capture_step(
                                min_seq=seq_a,
                                wait_budget_s=min(0.3, settle_s) if seq_a is not None else 0.0,
                            )
                            if fresh_b is False:
                                # Never send a second click when the comparison frame timed out stale.
                                last_probe_fresh = False
                                changed = sig_a != sig
                            else:
                                sig_b = await asyncio.to_thread(frame_signature, img_b)
                                if sig_a != sig_b:
                                    pre_act_seq2, pre_act_gen2 = _snapshot_markers()
                                    act_resp2 = await bridge.call("act", lines=[adv])
                                    act_err2 = _act_response_error(act_resp2)
                                    if act_err2:
                                        stopped_reason = f"act_denied:{act_err2}"
                                        had_error = True
                                        break
                                    typing_completes += 1
                                    pending_min_seq = pre_act_seq2
                                    pending_min_gen = (
                                        pre_act_gen2
                                        if (adv_expects_input_gen and st_mode != "dry-run")
                                        else None
                                    )
                                    verified_step_fresh = None
                                    await asyncio.sleep(0.14)
                                    img_c, _, _, fresh_c = await _capture_step(
                                        min_seq=pending_min_seq,
                                        min_gen=pending_min_gen,
                                        wait_budget_s=min(settle_s, 1.0),
                                    )
                                    last_probe_fresh = fresh_c
                                    if fresh_c is True:
                                        pending_min_seq = None
                                        pending_min_gen = None
                                        verified_step_fresh = True
                                    sig_c = await asyncio.to_thread(frame_signature, img_c)
                                    changed = sig_c != sig if fresh_c is not False else False
                                else:
                                    changed = sig_b != sig
                    except Exception as exc:
                        stopped_reason = f"act_error:{type(exc).__name__}:{exc}"
                        had_error = True
                        break
                else:
                    await asyncio.sleep(min_wait_s)
                if not changed:
                    deadline = time.monotonic() + max(0.05, settle_s - min_wait_s)
                    while time.monotonic() < deadline:
                        try:
                            rem = max(0.0, min(settle_s, 1.0, deadline - time.monotonic()))
                            probe_img, _, _, probe_fresh = await _capture_step(
                                min_seq=pending_min_seq,
                                min_gen=pending_min_gen,
                                wait_budget_s=rem,
                            )
                            last_probe_fresh = probe_fresh
                            if probe_fresh is True:
                                pending_min_seq = None
                                pending_min_gen = None
                                verified_step_fresh = True
                            if probe_fresh is not False:
                                probe_sig = await asyncio.to_thread(frame_signature, probe_img)
                                if probe_sig != sig:
                                    changed = True
                                    await asyncio.sleep(0.12)
                                    break
                        except Exception:
                            break
                        await asyncio.sleep(0.05)
                if not changed and stop_on_unchanged:
                    stopped_reason = (
                        "native_frame_stale" if last_probe_fresh is False else "screen_unchanged"
                    )
                    break

        if not paths:
            return [
                TextContent(
                    type="text",
                    text=json.dumps({"ok": False, "status": "failed", "error": stopped_reason}),
                )
            ]

        elapsed_s = round(time.monotonic() - t_start, 2)
        sheet_path = scratch / f"{prefix}_burst_{run_tag}_sheet.png"
        sheet_meta = await asyncio.to_thread(build_contact_sheet, paths, sheet_path, 2, 400)
        buf = BytesIO()
        with Image.open(sheet_path) as opened:
            opened.save(buf, format="PNG")
        b64_sheet = base64.b64encode(buf.getvalue()).decode("ascii")
        if had_error:
            completion_status = "partial_error"
        elif stopped_reason == "native_frame_stale":
            completion_status = "native_frame_stale"
        elif stopped_reason == "screen_unchanged":
            completion_status = "stopped_unchanged"
        elif len(records) < n_steps:
            completion_status = "partial"
        else:
            completion_status = "completed"
        summary = {
            "ok": not had_error,
            "status": "partial" if had_error else "completed",
            "completion_status": completion_status,
            "burst_id": burst_id,
            "steps_requested": n_steps,
            "steps_captured": len(records),
            "elapsed_s": elapsed_s,
            "sec_per_step": round(elapsed_s / max(1, len(records)), 2),
            "stopped_reason": stopped_reason,
            "stale_captures": stale_captures,
            "sheet_path": sheet_meta["path"],
            "sheet_size": sheet_meta["size"],
            "total_lint_hits": total_lint_hits,
            "typing_completes": typing_completes,
            "flashes_skipped": flashes_skipped,
            "records": records,
        }
        return [
            TextContent(type="text", text=json.dumps(summary, ensure_ascii=False)),
            ImageContent(type="image", data=b64_sheet, mimeType="image/png"),
        ]

    def start_crawl(
        steps: int = profile.crawler.default_steps,
        label: str = "run1",
        game_dir: str = "",
        ledger_dir: str = "",
        extra_args: str = "",
    ) -> dict:
        """Start the profile's deterministic crawler asynchronously."""
        client_proc = proc_state.get("client_proc")
        if client_proc is not None and client_proc.poll() is None:
            return {"ok": False, "error": "client_already_running", "client_pid": client_proc.pid}
        crawl_proc = proc_state.get("crawl_proc")
        if crawl_proc is not None and crawl_proc.poll() is None:
            return {"ok": False, "error": "crawler_already_running", "crawler_pid": crawl_proc.pid}
        existing_pids = list_pids_by_name(exe_name) if exe_name else []
        if existing_pids:
            return {"ok": False, "error": f"target_already_running:{existing_pids}"}
        if profile.source_path is None:
            return {"ok": False, "error": "profile_source_path_missing"}

        parsed_extra: list[str] = []
        if extra_args.strip():
            parsed_extra = _split_cli_args(extra_args)
            reserved_err = _check_reserved_flags(
                parsed_extra, _RESERVED_CRAWL_FLAGS, "ERR_FFQA_RESERVED_ARG_OVERRIDE"
            )
            if reserved_err:
                return {"ok": False, "error": reserved_err}

        if crawl_status_path.exists():
            try:
                crawl_status_path.unlink()
            except OSError:
                pass
        _close_fh("crawl_log_fh")
        scratch.mkdir(parents=True, exist_ok=True)
        log_fh = crawl_stdout_path.open("w", encoding="utf-8", errors="replace")
        safe_label = re.sub(r"[^a-zA-Z0-9_-]+", "_", (label or "run1")).strip("_")[:32] or "run1"
        n_steps = max(1, min(64, int(steps)))
        custom_crawler = profile.resolved_crawler_script()
        if custom_crawler is not None and custom_crawler.is_file():
            cmd = [client_python, "-u", str(custom_crawler)]
        else:
            cmd = [client_python, "-u", "-m", "freefall_qa", "crawl", "--profile", str(profile.source_path)]
        cmd.extend(
            [
                "--steps",
                str(n_steps),
                "--label",
                safe_label,
                "--ledger-dir",
                ledger_dir or default_ledger_dir,
                "--output-dir",
                str(scratch),
                "--status-file",
                str(crawl_status_path),
            ]
        )
        effective_game_dir = game_dir or default_game_dir
        if effective_game_dir:
            cmd.extend(["--game-dir", effective_game_dir])
        if parsed_extra:
            cmd.extend(parsed_extra)

        proc = subprocess.Popen(
            cmd,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=sanitized_client_env(),
        )
        proc_state["crawl_proc"] = proc
        proc_state["crawl_log_fh"] = log_fh
        return {
            "ok": True,
            "crawler_pid": proc.pid,
            "status_path": str(crawl_status_path),
            "log_path": str(crawl_stdout_path),
        }

    def crawl_status() -> dict:
        """Return async crawler process state, status JSON, target PIDs, and log tail."""
        proc = proc_state.get("crawl_proc")
        running = proc is not None and proc.poll() is None
        status_data = None
        if crawl_status_path.is_file():
            try:
                status_data = json.loads(crawl_status_path.read_text(encoding="utf-8"))
            except Exception as exc:
                status_data = {"parse_error": f"{type(exc).__name__}: {exc}"}
        if not running:
            _close_fh("crawl_log_fh")
        return {
            "running": running,
            "crawler_pid": None if proc is None else proc.pid,
            "returncode": None if proc is None else proc.poll(),
            "target_pids": list_pids_by_name(exe_name) if exe_name else [],
            "status": status_data,
            "log_tail": _read_tail(crawl_stdout_path, max_chars=2500),
        }

    for suffix, fn in (
        ("launch_client", launch_client),
        ("client_status", client_status),
        ("stop_client", stop_client),
        ("save_roi", save_roi),
        ("recent_textdraw", recent_textdraw),
        ("log_finding", log_finding),
        ("watchdog_check", watchdog_check),
        ("burst_capture", burst_capture),
        ("start_crawl", start_crawl),
        ("crawl_status", crawl_status),
    ):
        tool_name = f"{prefix}_{suffix}"
        _register_tool(mcp_server, tool_name, fn)
        registered.append(tool_name)

    try:
        mcp_server._ffqa_cleanup = _stop_client
        mcp_server._ffqa_session_active = _session_is_alive
    except Exception:
        pass
    return registered


def serve_mcp_for_profile(profile: TargetProfile, extra_argv: list[str] | None = None) -> int:
    """Entrypoint for stdio MCP hosting (or --serve brain mode)."""
    args = list(extra_argv or [])
    if args and args[0] == "--serve":
        return run_serve(profile, args[1:])

    scratch = profile.resolved_scratch_dir()
    record_desktop_context(scratch / f"{profile.target.tool_prefix}_mcp_desktop.json")
    port = int(os.environ.get("FREEFALL_PORT", str(profile.freefall.port)))
    os.environ.setdefault("FREEFALL_PORT", str(port))
    brain_proc, stderr_fh = start_brain_if_needed(profile, scratch)
    cleanup_fn: Callable[[], dict] | None = None
    try:
        assert_upstream_compat()
        from freefall.mcp import build

        session_ref: dict[str, Callable[[], bool] | None] = {"fn": None}
        bridge = TargetOnlyBridge(
            port=port,
            session_active_fn=lambda: bool(session_ref["fn"] and session_ref["fn"]()),
        )
        mcp_server = build(bridge=bridge)
        register_profile_tools(mcp_server, profile, bridge)
        cleanup_fn = getattr(mcp_server, "_ffqa_cleanup", None)
        session_ref["fn"] = getattr(mcp_server, "_ffqa_session_active", None)
        mcp_server.run()
        return 0
    finally:
        if callable(cleanup_fn):
            try:
                cleanup_fn()
            except Exception:
                pass
        stop_brain(brain_proc, stderr_fh)
