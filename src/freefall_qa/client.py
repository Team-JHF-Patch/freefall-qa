"""Generic Freefall protocol v1 WebSocket client for Windows apps and games."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import signal
import struct
import subprocess
import time
import uuid
from pathlib import Path

from .capture import capture_window_d3d9, capture_window_pw, frame_signature, to_freefall_jpeg
from .decoders import decode_hex, load_glyph_map
from .frida_builder import build_frida_agent
from .keys import parse_command
from .ledger import atomic_write_text
from .profile import TargetProfile, load_profile
from .scaffold import detect_anticheat_signals
from .win32 import (
    SW_SHOWNOACTIVATE,
    find_target_window,
    get_process_creation_time,
    is_pid_alive,
    kill_owned_pids,
    list_pids_by_name,
    post_key_press,
    post_mouse_click,
    post_mouse_move,
    post_window_close,
    sanitized_child_env,
    send_window_to_bottom,
)

HEADER = struct.Struct(">BdI")


class FreefallGameClient:
    """Launch a target Windows process, stream frames over Freefall v1 WS, and execute actions."""

    def __init__(
        self,
        profile: TargetProfile,
        *,
        mode: str = "background",
        game_dir: str | Path | None = None,
        ws_url: str | None = None,
        fps: float | None = None,
        jpeg_quality: int | None = None,
        debug_snapshots: bool = False,
        no_activate: bool | None = None,
        snapshot_dir: str | Path | None = None,
        status_file: str | Path | None = None,
    ) -> None:
        self.profile = profile
        self.mode = mode
        self.game_dir = Path(game_dir).resolve() if game_dir else profile.resolved_game_dir()
        self.ws_url = ws_url or f"ws://127.0.0.1:{profile.freefall.port}/v1/session"
        self.fps = float(fps if fps is not None else profile.freefall.fps)
        self.jpeg_quality = int(jpeg_quality if jpeg_quality is not None else profile.freefall.jpeg_quality)
        self.debug_snapshots = bool(debug_snapshots)
        self.no_activate = profile.target.no_activate if no_activate is None else bool(no_activate)
        self.snapshot_dir = (
            Path(snapshot_dir).resolve() if snapshot_dir else profile.resolved_scratch_dir().resolve()
        )
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)
        prefix = profile.target.tool_prefix
        self.status_file = (
            Path(status_file).resolve() if status_file else self.snapshot_dir / f"{prefix}_client_status.json"
        )
        self.cmd_log_file = self.snapshot_dir / f"{prefix}_client_commands.jsonl"
        self.log_file = self.snapshot_dir / f"{prefix}_client.log"
        self.latest_native_path = self.snapshot_dir / f"{prefix}_latest_native.png"
        self.textdraw_file = self.snapshot_dir / f"{prefix}_textdraw_recent.json"
        self.d3d_raw_path = self.snapshot_dir / f"{prefix}_d3d9_live.raw"

        self.glyph_map = load_glyph_map(profile.resolved_glyph_registry_path())
        self.untranslated_re = (
            re.compile(profile.lint.untranslated_regex) if profile.lint.untranslated_regex else None
        )

        self.session_id = uuid.uuid4().hex[:12]
        self._owns_target = False
        self._owned_pids: dict[int, int | None] = {}
        self.proc: subprocess.Popen | None = None
        self.target_pid: int | None = None
        self.hwnd: int | None = None
        self.frida_session = None
        self.frida_script = None
        self.use_d3d9_capture = False
        self.d3d9_capture_degraded = False
        self.d3d9_last_error: str | None = None
        self.latest_native_source: str | None = None
        self._last_pulse_activate_t = 0.0
        self.stop_event = asyncio.Event()
        self.frame_trigger = asyncio.Event()
        self.cmd_seq = 0
        self.frame_seq = 0
        self.latest_img = None
        self._last_sync_t = 0.0
        self._last_td_sync_t = 0.0
        self._sync_td_now = False
        self._input_gen = 0
        self._synced_input_gen = 0
        self._last_synced_sig: str | None = None
        self.latest_native_seq = 0
        self.latest_native_input_gen = 0
        self.latest_native_cmd_seq = 0
        self.latest_native_at = 0.0
        now_m = time.monotonic()
        self.last_frame_sig: str | None = None
        self.last_frame_change_t: float = now_m
        self.last_cmd_t: float = now_m
        self.status: dict = {
            "state": "init",
            "session_id": self.session_id,
            "profile": profile.target.name,
            "tool_prefix": prefix,
            "mode": mode,
            "game_dir": str(self.game_dir or ""),
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }

    def log(self, msg: str) -> None:
        line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
        print(line, flush=True)
        with self.log_file.open("a", encoding="utf-8", errors="replace") as fh:
            fh.write(line + "\n")

    def _should_sync_native(self, cap_input_gen: int, sig_changed: bool, ts: float) -> bool:
        need_input_sync = cap_input_gen > self._synced_input_gen
        if self.frame_seq == 1 or need_input_sync:
            return True
        if sig_changed and (ts - self._last_sync_t) >= 0.25:
            return True
        return (ts - self._last_sync_t) >= 1.5

    def _maybe_pulse_activate(self, reason: str, cooldown_s: float = 3.0) -> dict | None:
        if self.frida_script is None:
            return None
        now = time.monotonic()
        if cooldown_s > 0.0 and self._last_pulse_activate_t > 0.0 and (now - self._last_pulse_activate_t) < cooldown_s:
            return None
        exports = getattr(self.frida_script, "exports_sync", None)
        pulse_fn = getattr(exports, "pulse_activate", None)
        if not callable(pulse_fn):
            return None
        try:
            res = pulse_fn()
            self._last_pulse_activate_t = now
            self.log(f"pulse_activate ({reason}): {res}")
            return res if isinstance(res, dict) else {"ok": bool(res)}
        except Exception as exc:
            self.log(f"pulse_activate err ({reason}): {exc}")
            return None

    def _record_native_sync_meta(
        self, cap_input_gen: int, cap_cmd_seq: int, synced_sig: str | None = None
    ) -> None:
        self.latest_native_seq = self.frame_seq
        self.latest_native_input_gen = max(self.latest_native_input_gen, cap_input_gen)
        self.latest_native_cmd_seq = max(self.latest_native_cmd_seq, cap_cmd_seq)
        self._synced_input_gen = max(self._synced_input_gen, cap_input_gen)
        if synced_sig is not None:
            self._last_synced_sig = synced_sig
        self.latest_native_at = time.time()

    def write_status(self, **updates) -> None:
        self.status.update(updates)
        self.status["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        atomic_write_text(self.status_file, json.dumps(self.status, indent=2, ensure_ascii=False))

    def _clear_stale_session_files(self) -> None:
        for stale_path in (self.log_file, self.cmd_log_file, self.latest_native_path, self.textdraw_file):
            if stale_path.exists():
                try:
                    stale_path.unlink()
                except OSError:
                    pass

    def _register_owned_pid(self, pid: int) -> None:
        if pid > 0 and pid not in self._owned_pids:
            self._owned_pids[pid] = get_process_creation_time(pid)

    def launch_and_attach(self) -> None:
        self._clear_stale_session_files()

        exe_name = self.profile.target.exe_name
        if not exe_name:
            raise RuntimeError("ERR_FFQA_EXE_MISSING: target.exe_name is empty")
        if self.game_dir is None:
            raise RuntimeError("ERR_FFQA_GAME_DIR_MISSING: target.game_dir is not configured")
        exe_path = (self.game_dir / exe_name).resolve()
        if not exe_path.is_file():
            raise RuntimeError(f"ERR_FFQA_EXE_MISSING: {exe_path}")

        if self.profile.frida.enabled:
            ac_signals = detect_anticheat_signals(self.game_dir)
            if ac_signals:
                raise RuntimeError(
                    f"ERR_FFQA_ANTICHEAT_BLOCKED: refusing Frida attach ({', '.join(ac_signals)})"
                )

        existing = list_pids_by_name(exe_name)
        if existing:
            raise RuntimeError(f"ERR_FFQA_ALREADY_RUNNING: exe={exe_name} pids={existing}")
        baseline_pids = set(existing)

        self.write_status(state="starting")
        startupinfo = None
        if self.no_activate and os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = SW_SHOWNOACTIVATE

        child_env = sanitized_child_env(overrides=self.profile.target.env_overrides)
        cmd = [str(exe_path), *self.profile.target.launch_args]
        self.proc = subprocess.Popen(
            cmd,
            cwd=str(exe_path.parent),
            startupinfo=startupinfo,
            env=child_env,
        )
        self._owns_target = True
        self._register_owned_pid(self.proc.pid)
        self.log(f"launched {exe_name} pid={self.proc.pid} no_activate={self.no_activate}")
        self.write_status(
            state="waiting_window",
            launched_pid=self.proc.pid,
            owned_pids={str(k): v for k, v in self._owned_pids.items()},
        )

        deadline = time.monotonic() + 25.0
        win_info = None
        while time.monotonic() < deadline:
            pids = set(list_pids_by_name(exe_name)) - baseline_pids
            if self.proc.poll() is None:
                pids.add(self.proc.pid)
            win_info = find_target_window(
                pids,
                min_width=self.profile.target.min_window_width,
                min_height=self.profile.target.min_window_height,
            )
            if win_info:
                break
            time.sleep(0.15)
        if not win_info:
            raise RuntimeError(f"ERR_FFQA_WINDOW_TIMEOUT: poll={self.proc.poll()}")

        self.hwnd = win_info["hwnd"]
        self.target_pid = win_info["pid"]
        self._register_owned_pid(self.target_pid)
        if self.no_activate and self.profile.target.send_to_bottom:
            send_window_to_bottom(self.hwnd)
        self.log(f"window found: {win_info}")
        self.write_status(
            state="stabilizing",
            window=win_info,
            target_pid=self.target_pid,
            owned_pids={str(k): v for k, v in self._owned_pids.items()},
        )

        if self.profile.target.stabilize_delay_s > 0:
            time.sleep(self.profile.target.stabilize_delay_s)
        if not is_pid_alive(self.target_pid, self.hwnd):
            raise RuntimeError(
                "ERR_FFQA_TARGET_EXITED_EARLY: target exited during stabilization "
                "(for Steamworks titles, set SteamAppId and SteamGameId in [target.env_overrides])"
            )
        win_after = (
            find_target_window(
                {self.target_pid},
                min_width=self.profile.target.min_window_width,
                min_height=self.profile.target.min_window_height,
            )
            or win_info
        )
        self.hwnd = win_after["hwnd"]
        if self.no_activate and self.profile.target.send_to_bottom:
            send_window_to_bottom(self.hwnd)

        frida_status: dict = {"enabled": False}
        if self.profile.frida.enabled:
            import frida

            self.write_status(state="attaching", window=win_after)
            agent_src = build_frida_agent(self.profile)
            self.frida_session = frida.attach(self.target_pid)
            self.frida_script = self.frida_session.create_script(agent_src)
            self.frida_script.on("message", lambda msg, _data: self.log(f"FRIDA_MSG: {msg}"))
            self.frida_script.load()
            self.frida_script.exports_sync.set_hwnd(int(self.hwnd))
            frida_status = self.frida_script.exports_sync.status()
            if self.profile.frida.adapter_script:
                hook_deadline = time.monotonic() + 2.5
                while time.monotonic() < hook_deadline:
                    if bool((frida_status.get("hooks") or {}).get("textDraw")):
                        break
                    try:
                        td_res = self.frida_script.exports_sync.ensure_text_draw_hook()
                        self.log(f"textdraw retry: {json.dumps(td_res, ensure_ascii=False)}")
                    except Exception as exc:
                        self.log(f"textdraw retry err: {exc}")
                    time.sleep(0.25)
                    frida_status = self.frida_script.exports_sync.status()
            self.use_d3d9_capture = self.profile.capture.mode in ("d3d9", "auto") and bool(
                (frida_status.get("hooks") or {}).get("presentBefore")
            )
            if (
                self.use_d3d9_capture
                and int((frida_status.get("counts") or {}).get("presentCalls") or 0) == 0
                and self._maybe_pulse_activate("initial_present_idle", cooldown_s=0.0) is not None
            ):
                time.sleep(0.15)
                frida_status = self.frida_script.exports_sync.status()
        else:
            self.use_d3d9_capture = False

        self.log(
            f"attached: frida={self.profile.frida.enabled} use_d3d9_capture={self.use_d3d9_capture}"
        )
        self.write_status(
            state="connecting",
            window=win_after,
            frida=frida_status,
            use_d3d9_capture=self.use_d3d9_capture,
        )

    def _capture(self) -> tuple:
        mode = self.profile.capture.mode
        if mode == "d3d9":
            if self.frida_script is None:
                raise RuntimeError("ERR_FFQA_D3D9_UNAVAILABLE: frida script not attached")
            img, meta = capture_window_d3d9(
                self.frida_script,
                self.d3d_raw_path,
                timeout_s=self.profile.capture.d3d9_timeout_s,
            )
            self.d3d9_capture_degraded = False
            self.d3d9_last_error = None
            return img, meta
        if mode == "auto" and self.use_d3d9_capture and self.frida_script is not None:
            try:
                img, meta = capture_window_d3d9(
                    self.frida_script,
                    self.d3d_raw_path,
                    timeout_s=self.profile.capture.d3d9_timeout_s,
                )
                self.d3d9_capture_degraded = False
                self.d3d9_last_error = None
                return img, meta
            except Exception as exc:
                self.d3d9_capture_degraded = True
                self.d3d9_last_error = f"{type(exc).__name__}: {exc}"
                self.log(f"d3d9 capture fallback to PrintWindow: {self.d3d9_last_error}")
                # Nudge focus-paused legacy D3D9 loops without stealing OS foreground.
                if (
                    "ERR_FFQA_D3D9_CAPTURE_TIMEOUT" in self.d3d9_last_error
                    and "inFlight=True" not in self.d3d9_last_error
                ):
                    self._maybe_pulse_activate("d3d9_timeout", cooldown_s=3.0)
        return capture_window_pw(self.hwnd, pw_flag=self.profile.capture.pw_flag)

    def save_snapshot(self, label: str) -> str | None:
        if self.hwnd is None:
            return None
        try:
            img, _ = self._capture()
            self.latest_img = img
            path = self.snapshot_dir / f"{label}.png"
            img.save(path, format="PNG")
            return str(path)
        except Exception as exc:
            self.log(f"snapshot failed ({label}): {exc}")
            return None

    def _write_textdraw_file(self, frida_st: dict) -> None:
        if self.frida_script is None:
            return
        try:
            raw_items = self.frida_script.exports_sync.recent_text_draw(64) or []
        except Exception as exc:
            self.log(f"textdraw fetch failed: {exc}")
            return
        items = []
        for entry in raw_items:
            hx = str(entry.get("hex") or "")
            dec = decode_hex(hx, self.profile.text, self.glyph_map, self.untranslated_re)
            items.append(
                {
                    "t": entry.get("t"),
                    "hex": hx,
                    "len": entry.get("len", 0),
                    "text": dec["text"],
                    "has_cjk_han": dec["has_cjk_han"],
                    "has_untranslated": dec["has_untranslated"],
                    "has_unknown_code": dec["has_unknown_code"],
                }
            )
        payload = {
            "session_id": self.session_id,
            "target_pid": self.target_pid,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "decoder": self.profile.text.decoder,
            "glyph_map_loaded": len(self.glyph_map),
            "hooks": frida_st.get("hooks"),
            "count": (frida_st.get("counts") or {}).get("textDraw", 0),
            "items": items,
        }
        atomic_write_text(self.textdraw_file, json.dumps(payload, indent=2, ensure_ascii=False))

    async def execute_command(self, cmd: dict) -> dict:
        self.cmd_seq += 1
        self.last_cmd_t = time.monotonic()
        line = str(cmd.get("line") or "").strip()
        target = cmd.get("target")
        requested_mode = str(cmd.get("mode") or self.mode)
        # Never allow incoming commands to escalate past the client's startup mode cap.
        mode = "dry-run" if self.mode == "dry-run" else requested_mode
        prefix = self.profile.target.tool_prefix
        logical_size = self.profile.logical_size
        before_path = (
            await asyncio.to_thread(self.save_snapshot, f"{prefix}_cmd_{self.cmd_seq:03d}_before")
            if self.debug_snapshots
            else None
        )
        detail: dict = {"dry_run": mode == "dry-run"}
        if self.mode == "dry-run" and requested_mode != "dry-run":
            detail["mode_clamped_from"] = requested_mode
        ok = True
        error = None

        parsed = parse_command(line, target if isinstance(target, dict) else None)
        try:
            if mode == "dry-run":
                detail["note"] = "dry-run skipped injection"
            elif parsed.kind in ("click", "double"):
                x, y = float(parsed.x or 0), float(parsed.y or 0)
                if self.frida_script is not None:
                    if parsed.kind == "double":
                        r1 = await asyncio.to_thread(
                            self.frida_script.exports_sync.click_mouse, x, y, parsed.button, 30
                        )
                        await asyncio.sleep(0.05)
                        r2 = await asyncio.to_thread(
                            self.frida_script.exports_sync.click_mouse, x, y, parsed.button, 30
                        )
                        detail["click"] = [r1, r2]
                        ok = bool(r1.get("ok") and r2.get("ok"))
                    else:
                        r = await asyncio.to_thread(
                            self.frida_script.exports_sync.click_mouse, x, y, parsed.button, 35
                        )
                        detail["click"] = r
                        ok = bool(r.get("ok"))
                else:
                    if parsed.kind == "double":
                        r1 = await asyncio.to_thread(
                            post_mouse_click,
                            int(self.hwnd or 0),
                            int(x),
                            int(y),
                            parsed.button,
                            30,
                            logical_size=logical_size,
                        )
                        await asyncio.sleep(0.05)
                        r2 = await asyncio.to_thread(
                            post_mouse_click,
                            int(self.hwnd or 0),
                            int(x),
                            int(y),
                            parsed.button,
                            30,
                            logical_size=logical_size,
                        )
                        detail["click"] = [r1, r2]
                        ok = bool(r1.get("ok") and r2.get("ok"))
                    else:
                        r = await asyncio.to_thread(
                            post_mouse_click,
                            int(self.hwnd or 0),
                            int(x),
                            int(y),
                            parsed.button,
                            35,
                            logical_size=logical_size,
                        )
                        detail["click"] = r
                        ok = bool(r.get("ok"))
            elif parsed.kind == "move":
                x, y = float(parsed.x or 0), float(parsed.y or 0)
                if self.frida_script is not None:
                    r = await asyncio.to_thread(self.frida_script.exports_sync.move_mouse, x, y)
                else:
                    r = await asyncio.to_thread(
                        post_mouse_move, int(self.hwnd or 0), int(x), int(y), logical_size=logical_size
                    )
                detail["move"] = r
                ok = bool(r.get("ok"))
            elif parsed.kind == "press":
                if parsed.dik is None or not parsed.vks:
                    ok = False
                    error = f"ERR_FFQA_UNSUPPORTED_KEY:{parsed.key_name}"
                elif self.frida_script is not None:
                    dik_arg = list(parsed.diks) if parsed.diks else parsed.dik
                    r = await asyncio.to_thread(
                        self.frida_script.exports_sync.press_key, dik_arg, list(parsed.vks), 120
                    )
                    detail["press"] = r
                    ok = bool(r.get("ok"))
                else:
                    r = await asyncio.to_thread(post_key_press, int(self.hwnd or 0), list(parsed.vks), 120)
                    detail["press"] = r
                    ok = bool(r.get("ok"))
            elif parsed.kind == "wait":
                await asyncio.sleep(parsed.wait_s)
                detail["waited_s"] = round(parsed.wait_s, 3)
            elif parsed.kind == "meta":
                detail["meta_cmd"] = True
            else:
                ok = False
                error = f"ERR_FFQA_UNSUPPORTED_CMD:{line}"
        except Exception as exc:
            ok = False
            error = f"{type(exc).__name__}: {exc}"

        if ok and mode != "dry-run" and parsed.kind in ("click", "double", "move", "press"):
            self._input_gen += 1
            self._sync_td_now = True
            asyncio.get_running_loop().call_later(0.08, self.frame_trigger.set)
        after_path = (
            await asyncio.to_thread(self.save_snapshot, f"{prefix}_cmd_{self.cmd_seq:03d}_after")
            if self.debug_snapshots
            else None
        )

        record = {
            "seq": self.cmd_seq,
            "session_id": self.session_id,
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "cmd_id": cmd.get("cmd_id"),
            "line": line,
            "target": target,
            "mode": mode,
            "ok": ok,
            "error": error,
            "detail": detail,
            "before_png": before_path,
            "after_png": after_path,
        }
        with self.cmd_log_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            fh.flush()
        self.log(f"cmd #{self.cmd_seq}: line={line!r} ok={ok} err={error} detail={detail}")
        return record

    async def connect_ws(self):
        import websockets

        deadline = time.monotonic() + 30.0
        last_err = None
        while time.monotonic() < deadline and not self.stop_event.is_set():
            try:
                return await websockets.connect(self.ws_url, max_size=16 * 1024 * 1024)
            except Exception as exc:
                last_err = exc
                await asyncio.sleep(0.5)
        raise RuntimeError(f"ERR_FFQA_WS_CONNECT: {last_err}")

    async def run(self) -> None:
        self.launch_and_attach()
        ws = await self.connect_ws()
        logical_w, logical_h = self.profile.logical_size
        app_label = self.profile.target.target_app_label or self.profile.target.tool_prefix.upper()
        advertised_modes = ["dry-run"] if self.mode == "dry-run" else ["dry-run", "background"]
        try:
            await ws.send(
                json.dumps(
                    {
                        "type": "session.create",
                        "id": f"evt_create_{self.profile.target.tool_prefix}",
                        "ts": 0.0,
                        "data": {
                            "platform": "windows",
                            "mode": self.mode,
                            "modes": advertised_modes,
                            "target_app": app_label,
                            "capture": "app",
                            "confirmations": False,
                            "displays": [{"id": 0, "origin": [0, 0], "size": [logical_w, logical_h]}],
                        },
                    }
                )
            )
            created = await asyncio.wait_for(ws.recv(), timeout=10)
            self.log(f"session.created: {created}")
            await ws.send(
                json.dumps(
                    {
                        "type": "client.state",
                        "id": "evt_state_1",
                        "ts": time.monotonic(),
                        "data": {"held": [], "frontmost_app": app_label},
                    }
                )
            )

            interval = 1.0 / max(0.5, min(15.0, self.fps))

            async def sync_textdraw_only() -> None:
                if self.frida_script is None:
                    return
                frida_st = await asyncio.to_thread(self.frida_script.exports_sync.status)
                await asyncio.to_thread(self._write_textdraw_file, frida_st)

            async def sync_telemetry_and_native(
                img, meta: dict, cap_input_gen: int, cap_cmd_seq: int, synced_sig: str
            ) -> None:
                def _save_png_atomic(target_img, out_path: Path) -> None:
                    tmp = out_path.with_name(f".{out_path.name}.tmp.{os.getpid()}.png")
                    try:
                        target_img.save(tmp, "PNG")
                        for attempt in range(5):
                            try:
                                os.replace(tmp, out_path)
                                return
                            except PermissionError:
                                if attempt == 4:
                                    raise
                                time.sleep(0.02 * (attempt + 1))
                    except BaseException:
                        tmp.unlink(missing_ok=True)
                        raise

                src = str(meta.get("source") or "")
                is_degraded_fallback = self.use_d3d9_capture and src != "d3d9_backbuffer"
                if not is_degraded_fallback:
                    await asyncio.to_thread(_save_png_atomic, img, self.latest_native_path)
                    self._record_native_sync_meta(cap_input_gen, cap_cmd_seq, synced_sig=synced_sig)
                    self.latest_native_source = src
                frida_st = (
                    await asyncio.to_thread(self.frida_script.exports_sync.status)
                    if self.frida_script is not None
                    else {"enabled": False}
                )
                if self.frida_script is not None:
                    await asyncio.to_thread(self._write_textdraw_file, frida_st)
                self.write_status(
                    state="streaming",
                    frame_seq=self.frame_seq,
                    latest_native_seq=self.latest_native_seq,
                    latest_native_source=self.latest_native_source,
                    latest_native_input_gen=self.latest_native_input_gen,
                    latest_native_cmd_seq=self.latest_native_cmd_seq,
                    input_gen=self._input_gen,
                    latest_native_at=round(self.latest_native_at, 3),
                    d3d9_capture_degraded=self.d3d9_capture_degraded,
                    d3d9_last_error=self.d3d9_last_error,
                    last_capture=meta,
                    frida=frida_st,
                    watchdog={
                        "frame_sig": self.last_frame_sig,
                        "same_frame_s": round(max(0.0, time.monotonic() - self.last_frame_change_t), 2),
                        "last_cmd_age_s": round(max(0.0, time.monotonic() - self.last_cmd_t), 2),
                        "textdraw_count": (frida_st.get("counts") or {}).get("textDraw", 0),
                    },
                )

            async def stream_frames() -> None:
                while not self.stop_event.is_set():
                    if not is_pid_alive(self.target_pid, self.hwnd):
                        self.log(f"target {self.profile.target.exe_name} exited; stopping stream")
                        self.stop_event.set()
                        try:
                            await ws.close()
                        except Exception:
                            pass
                        break
                    t0 = time.monotonic()
                    # Clear before capture so an input trigger firing mid-frame is not dropped.
                    self.frame_trigger.clear()
                    try:
                        # Snapshot input generation before capture so pre-action frames cannot consume post-action syncs.
                        cap_input_gen = self._input_gen
                        cap_cmd_seq = self.cmd_seq
                        prev_degraded = self.d3d9_capture_degraded
                        img, meta = await asyncio.to_thread(self._capture)
                        degraded_changed = self.d3d9_capture_degraded != prev_degraded
                        self.latest_img = img
                        sig = await asyncio.to_thread(frame_signature, img)
                        jpeg = await asyncio.to_thread(
                            to_freefall_jpeg, img, (logical_w, logical_h), self.jpeg_quality
                        )
                        self.frame_seq += 1
                        ts = time.monotonic()
                        sig_changed = sig != self.last_frame_sig
                        if sig_changed:
                            self.last_frame_sig = sig
                            self.last_frame_change_t = ts
                        unsynced_change = (not self.d3d9_capture_degraded) and (sig != self._last_synced_sig)
                        await ws.send(HEADER.pack(1, ts, self.frame_seq) + jpeg)
                        await ws.send(
                            json.dumps(
                                {
                                    "type": "media.frame.meta",
                                    "id": f"evt_meta_{self.frame_seq}",
                                    "ts": ts,
                                    "data": {"seq": self.frame_seq, "display": 0, "captured": ts},
                                }
                            )
                        )
                        if degraded_changed or self._should_sync_native(cap_input_gen, unsynced_change, ts):
                            self._last_sync_t = ts
                            self._last_td_sync_t = ts
                            self._sync_td_now = False
                            await sync_telemetry_and_native(img, meta, cap_input_gen, cap_cmd_seq, sig)
                        elif self._sync_td_now or (ts - self._last_td_sync_t) >= 0.35:
                            self._sync_td_now = False
                            self._last_td_sync_t = ts
                            await sync_textdraw_only()
                    except Exception as exc:
                        self.log(f"frame stream error: {type(exc).__name__}: {exc}")
                    elapsed = time.monotonic() - t0
                    wait_s = (
                        0.02
                        if self._input_gen > self._synced_input_gen
                        else max(0.02, interval - elapsed)
                    )
                    stop_task = asyncio.create_task(self.stop_event.wait())
                    trig_task = asyncio.create_task(self.frame_trigger.wait())
                    _done, pending = await asyncio.wait(
                        {stop_task, trig_task},
                        timeout=wait_s,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for task in pending:
                        task.cancel()
                    if pending:
                        await asyncio.gather(*pending, return_exceptions=True)

            sender = asyncio.create_task(stream_frames())
            res_seq = 0
            try:
                async for msg in ws:
                    if self.stop_event.is_set():
                        break
                    if isinstance(msg, bytes):
                        continue
                    evt = json.loads(msg)
                    etype = evt.get("type")
                    if etype == "computer.commands":
                        cmds = evt.get("data", {}).get("cmds", [])
                        results = []
                        for cmd in cmds:
                            res_seq += 1
                            rec = await self.execute_command(cmd)
                            item = {"cmd_id": cmd.get("cmd_id"), "ok": rec["ok"], "at": time.monotonic()}
                            if rec["error"]:
                                item["error"] = rec["error"]
                            results.append(item)
                        await ws.send(
                            json.dumps(
                                {
                                    "type": "computer.command.results",
                                    "id": f"evt_res_{res_seq}",
                                    "ts": time.monotonic(),
                                    "data": {"results": results},
                                }
                            )
                        )
                    elif etype == "confirm.request":
                        # Fail closed immediately instead of stalling 60s on non-owner sessions.
                        req_data = evt.get("data") or {}
                        req_id = req_data.get("id") or evt.get("id")
                        self.log(f"confirm.request declined (headless non-owner): id={req_id}")
                        await ws.send(
                            json.dumps(
                                {
                                    "type": "confirm.reply",
                                    "id": f"evt_confirm_{req_id}",
                                    "ts": time.monotonic(),
                                    "data": {
                                        "id": req_id,
                                        "approved": False,
                                        "reason": "headless_non_owner_confirmation_required",
                                    },
                                }
                            )
                        )
                    elif etype not in ("computer.label.updated",):
                        self.log(f"event: {etype} data={evt.get('data')}")
            finally:
                self.stop_event.set()
                sender.cancel()
                try:
                    await sender
                except asyncio.CancelledError:
                    pass
        finally:
            try:
                await ws.close()
            except Exception:
                pass

    def cleanup(self) -> None:
        if self.frida_script is not None:
            try:
                self.frida_script.unload()
            except Exception as exc:
                self.log(f"frida unload err: {exc}")
            self.frida_script = None
        if self.frida_session is not None:
            try:
                self.frida_session.detach()
            except Exception as exc:
                self.log(f"frida detach err: {exc}")
            self.frida_session = None

        if not self._owns_target:
            # Never touch pre-existing user processes when launch was rejected or never started.
            self.write_status(state="stopped", owned_cleanup=False, remaining_pids=[])
            return

        if self.hwnd is not None:
            try:
                post_window_close(self.hwnd)
            except Exception:
                pass
            time.sleep(2.0)

        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=3.0)
            except Exception:
                try:
                    self.proc.kill()
                    self.proc.wait(timeout=2.0)
                except Exception:
                    pass

        killed = kill_owned_pids(self._owned_pids)
        remaining = [pid for pid in self._owned_pids if is_pid_alive(pid)]
        self.write_status(
            state="stopped",
            owned_cleanup=True,
            killed_owned_pids=killed,
            remaining_pids=remaining,
        )


def run_client_cli(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="freefall-qa client")
    p.add_argument("--profile", required=True)
    p.add_argument("--game-dir", default="")
    p.add_argument("--ws-url", default="")
    p.add_argument("--mode", default="background", choices=["dry-run", "background"])
    p.add_argument("--fps", type=float, default=None)
    p.add_argument("--jpeg-quality", type=int, default=None)
    p.add_argument("--debug-snapshots", action="store_true", default=False)
    p.add_argument("--no-activate", action="store_true", default=None)
    p.add_argument("--activate", action="store_false", dest="no_activate")
    p.add_argument("--snapshot-dir", default="")
    p.add_argument("--status-file", default="")
    args = p.parse_args(argv)

    profile = load_profile(args.profile)
    client = FreefallGameClient(
        profile,
        mode=args.mode,
        game_dir=args.game_dir or None,
        ws_url=args.ws_url or None,
        fps=args.fps,
        jpeg_quality=args.jpeg_quality,
        debug_snapshots=args.debug_snapshots,
        no_activate=args.no_activate,
        snapshot_dir=args.snapshot_dir or None,
        status_file=args.status_file or None,
    )
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    def handle_stop(*_):
        client.stop_event.set()

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, handle_stop)
            except Exception:
                pass

    rc = 0
    try:
        loop.run_until_complete(client.run())
    except Exception as exc:
        client.log(f"fatal: {type(exc).__name__}: {exc}")
        client.write_status(state="error", error=f"{type(exc).__name__}: {exc}")
        rc = 1
    finally:
        client.cleanup()
        loop.close()
    return rc
