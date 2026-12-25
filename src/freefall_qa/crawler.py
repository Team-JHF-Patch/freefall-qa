"""Deterministic headless linear crawler built on the generic freefall-qa core."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
import uuid
from pathlib import Path

from .capture import (
    build_contact_sheets,
    capture_window_d3d9,
    capture_window_pw,
    frame_signature,
    image_stats,
    roi_changed_px,
)
from .decoders import decode_hex, load_glyph_map
from .frida_builder import build_frida_agent
from .keys import parse_command
from .ledger import (
    append_ledger_record,
    atomic_write_text,
    load_passed_hashes,
    load_seen_hashes,
    scene_text_hash,
    update_ledger_sheet_paths,
    write_coverage_summary,
)
from .linter import lint_texts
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


def _safe_label(raw: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", (raw or "run1")).strip("_")[:32] or "run1"


class BaseCrawler:
    """Lifecycle wrapper for launching, capturing, acting, and cleaning up an owned target process."""

    def __init__(
        self,
        profile: TargetProfile,
        *,
        steps: int | None = None,
        label: str = "run1",
        game_dir: str | Path | None = None,
        ledger_dir: str | Path | None = None,
        output_dir: str | Path | None = None,
        status_file: str | Path | None = None,
        advance_cmd: str | None = None,
    ) -> None:
        self.profile = profile
        self.steps = max(1, int(steps if steps is not None else profile.crawler.default_steps))
        self.label = _safe_label(label)
        self.game_dir = Path(game_dir).resolve() if game_dir else profile.resolved_game_dir()
        self.ledger_dir = Path(ledger_dir).resolve() if ledger_dir else profile.resolved_ledger_dir().resolve()
        self.output_dir = Path(output_dir).resolve() if output_dir else profile.resolved_scratch_dir().resolve()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.ledger_dir.mkdir(parents=True, exist_ok=True)
        prefix = profile.target.tool_prefix
        self.status_file = (
            Path(status_file).resolve() if status_file else self.output_dir / f"{prefix}_crawl_status.json"
        )
        self.d3d_raw_path = self.output_dir / f"{prefix}_crawl_d3d9.raw"
        self.advance_cmd = advance_cmd or profile.crawler.default_advance_cmd
        self.run_id = f"{time.strftime('%Y%m%dT%H%M%S')}_{self.label}_{uuid.uuid4().hex[:6]}"
        self.glyph_map = load_glyph_map(profile.resolved_glyph_registry_path())
        self.untranslated_re = (
            re.compile(profile.lint.untranslated_regex) if profile.lint.untranslated_regex else None
        )

        self._owns_target = False
        self._owned_pids: dict[int, int | None] = {}
        self.proc: subprocess.Popen | None = None
        self.target_pid: int | None = None
        self.hwnd: int | None = None
        self.frida_session = None
        self.frida_script = None
        self.use_d3d9 = False
        self.status: dict = {
            "state": "init",
            "run_id": self.run_id,
            "label": self.label,
            "profile": profile.target.name,
            "steps_target": self.steps,
        }

    def write_status(self, **updates) -> None:
        self.status.update(updates)
        self.status["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        atomic_write_text(self.status_file, json.dumps(self.status, indent=2, ensure_ascii=False), non_fatal=True)

    def _register_owned_pid(self, pid: int) -> None:
        if pid > 0 and pid not in self._owned_pids:
            self._owned_pids[pid] = get_process_creation_time(pid)

    def launch(self) -> None:
        exe_name = self.profile.target.exe_name
        if not exe_name or self.game_dir is None:
            raise RuntimeError("ERR_FFQA_CRAWL_CONFIG: target.exe_name and target.game_dir are required")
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

        startupinfo = None
        if self.profile.target.no_activate and os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = SW_SHOWNOACTIVATE
        env = sanitized_child_env(overrides=self.profile.target.env_overrides)
        self.proc = subprocess.Popen(
            [str(exe_path), *self.profile.target.launch_args],
            cwd=str(exe_path.parent),
            startupinfo=startupinfo,
            env=env,
        )
        self._owns_target = True
        self._register_owned_pid(self.proc.pid)
        self.write_status(state="waiting_window", launched_pid=self.proc.pid)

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
            raise RuntimeError("ERR_FFQA_WINDOW_TIMEOUT")
        self.hwnd = win_info["hwnd"]
        self.target_pid = win_info["pid"]
        self._register_owned_pid(self.target_pid)
        if self.profile.target.no_activate and self.profile.target.send_to_bottom:
            send_window_to_bottom(self.hwnd)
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

        if self.profile.frida.enabled:
            import frida

            agent_src = build_frida_agent(self.profile)
            self.frida_session = frida.attach(self.target_pid)
            self.frida_script = self.frida_session.create_script(agent_src)
            self.frida_script.load()
            self.frida_script.exports_sync.set_hwnd(int(self.hwnd))
            st = self.frida_script.exports_sync.status()
            self.use_d3d9 = self.profile.capture.mode in ("d3d9", "auto") and bool(
                (st.get("hooks") or {}).get("presentBefore")
            )
        self.write_status(state="running", target_pid=self.target_pid, hwnd=self.hwnd)

    def capture(self):
        if self.profile.capture.mode == "d3d9":
            return capture_window_d3d9(
                self.frida_script,
                self.d3d_raw_path,
                timeout_s=self.profile.capture.d3d9_timeout_s,
            )
        if self.profile.capture.mode == "auto" and self.use_d3d9 and self.frida_script is not None:
            try:
                return capture_window_d3d9(
                    self.frida_script,
                    self.d3d_raw_path,
                    timeout_s=self.profile.capture.d3d9_timeout_s,
                )
            except Exception:
                pass
        return capture_window_pw(int(self.hwnd or 0), pw_flag=self.profile.capture.pw_flag)

    def act(self, cmd_line: str) -> dict:
        parsed = parse_command(cmd_line)
        logical_size = self.profile.logical_size
        if parsed.kind == "double":
            x, y = float(parsed.x or 0), float(parsed.y or 0)
            if self.frida_script is not None:
                r1 = self.frida_script.exports_sync.click_mouse(x, y, parsed.button, 30)
                time.sleep(0.05)
                r2 = self.frida_script.exports_sync.click_mouse(x, y, parsed.button, 30)
            else:
                r1 = post_mouse_click(
                    int(self.hwnd or 0), int(x), int(y), parsed.button, 30, logical_size=logical_size
                )
                time.sleep(0.05)
                r2 = post_mouse_click(
                    int(self.hwnd or 0), int(x), int(y), parsed.button, 30, logical_size=logical_size
                )
            ok = bool(r1.get("ok") and r2.get("ok"))
            return {"ok": ok, "clicks": [r1, r2], "error": None if ok else "ERR_FFQA_DOUBLE_CLICK_FAILED"}
        if parsed.kind == "click":
            x, y = float(parsed.x or 0), float(parsed.y or 0)
            if self.frida_script is not None:
                return self.frida_script.exports_sync.click_mouse(x, y, parsed.button, 35)
            return post_mouse_click(
                int(self.hwnd or 0), int(x), int(y), parsed.button, 35, logical_size=logical_size
            )
        if parsed.kind == "move":
            x, y = float(parsed.x or 0), float(parsed.y or 0)
            if self.frida_script is not None:
                return self.frida_script.exports_sync.move_mouse(x, y)
            return post_mouse_move(int(self.hwnd or 0), int(x), int(y), logical_size=logical_size)
        if parsed.kind == "press":
            if parsed.dik is None or not parsed.vks:
                return {"ok": False, "error": f"ERR_FFQA_UNSUPPORTED_KEY:{parsed.key_name}"}
            if self.frida_script is not None:
                dik_arg = list(parsed.diks) if parsed.diks else parsed.dik
                return self.frida_script.exports_sync.press_key(dik_arg, list(parsed.vks), 120)
            return post_key_press(int(self.hwnd or 0), list(parsed.vks), 120)
        if parsed.kind == "wait":
            time.sleep(parsed.wait_s)
            return {"ok": True, "waited_s": parsed.wait_s}
        return {"ok": False, "error": f"ERR_FFQA_UNSUPPORTED_CMD:{cmd_line}"}

    def recent_texts_with_meta(self, limit: int = 16) -> tuple[list[str], list[bool]]:
        if self.frida_script is None:
            return [], []
        try:
            raw_items = self.frida_script.exports_sync.recent_text_draw(limit) or []
        except Exception:
            return [], []
        texts: list[str] = []
        unknown_flags: list[bool] = []
        for entry in raw_items:
            dec = decode_hex(
                str(entry.get("hex") or ""),
                self.profile.text,
                self.glyph_map,
                self.untranslated_re,
            )
            if dec["text"]:
                texts.append(dec["text"])
                unknown_flags.append(bool(dec["has_unknown_code"]))
        return texts, unknown_flags

    def recent_texts(self, limit: int = 16) -> list[str]:
        texts, _ = self.recent_texts_with_meta(limit=limit)
        return texts

    def cleanup(self) -> None:
        if self.frida_script is not None:
            try:
                self.frida_script.unload()
            except Exception:
                pass
            self.frida_script = None
        if self.frida_session is not None:
            try:
                self.frida_session.detach()
            except Exception:
                pass
            self.frida_session = None

        if not self._owns_target:
            return

        if self.hwnd is not None:
            try:
                post_window_close(self.hwnd)
            except Exception:
                pass
            time.sleep(1.5)
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=3.0)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        kill_owned_pids(self._owned_pids)

    def run(self) -> dict:
        raise NotImplementedError


class LinearCrawler(BaseCrawler):
    """Advance through screens linearly, lint captured text, log ledger entries, and build sheets."""

    def run(self) -> dict:
        prefix = self.profile.target.tool_prefix
        seen_hashes = load_seen_hashes(self.ledger_dir)
        passed_hashes = load_passed_hashes(self.ledger_dir)
        scene_items: list[tuple[int, Path]] = []
        sheet_by_idx: dict[int, str] = {}
        lint_total = 0
        new_scenes = 0
        stopped_reason = "completed"
        run_ok = True

        try:
            self.launch()
            for idx in range(1, self.steps + 1):
                img, _ = self.capture()
                for _ in range(2):
                    if float(image_stats(img).get("std", 99.0)) >= self.profile.capture.skip_flash_std:
                        break
                    time.sleep(0.28)
                    img, _ = self.capture()

                sig = frame_signature(img)
                # Include run_id in evidence filenames so later runs never overwrite earlier proof.
                scene_path = self.output_dir / f"{prefix}_crawl_{self.run_id}_{idx:02d}.png"
                img.save(scene_path, format="PNG")
                scene_items.append((idx, scene_path))

                texts, unknown_flags = self.recent_texts_with_meta(16)
                sh = scene_text_hash(texts)
                lint_flags = lint_texts(texts, self.profile.lint, unknown_flags=unknown_flags)
                lint_total += len(lint_flags)
                previously_passed_text = bool(sh and sh in passed_hashes)
                if sh and sh not in seen_hashes:
                    seen_hashes.add(sh)
                    new_scenes += 1

                # Always require same-run visual review; never auto-inherit PASS from text hash alone.
                append_ledger_record(
                    self.ledger_dir,
                    {
                        "run_id": self.run_id,
                        "label": self.label,
                        "scene_idx": idx,
                        "frame_sig": sig,
                        "scene_hash": sh,
                        "previously_passed_text": previously_passed_text,
                        "image_path": str(scene_path),
                        "texts": texts,
                        "lint_flags": lint_flags,
                        "vlm_verdict": "PENDING",
                        "recorded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    },
                )
                self.write_status(
                    state="running",
                    scene_idx=idx,
                    new_scenes=new_scenes,
                    lint_total=lint_total,
                )

                if idx < self.steps and self.advance_cmd:
                    act_res = self.act(self.advance_cmd)
                    if not act_res.get("ok"):
                        stopped_reason = f"act_failed:{act_res.get('error') or 'unknown'}"
                        run_ok = False
                        break
                    time.sleep(0.22)
                    probe_img, _ = self.capture()
                    changed = roi_changed_px(img, probe_img, self.profile.crawler.roi_boxes) > 0
                    if not changed and frame_signature(probe_img) == sig:
                        time.sleep(0.45)
                        probe_img2, _ = self.capture()
                        if (
                            roi_changed_px(img, probe_img2, self.profile.crawler.roi_boxes) == 0
                            and frame_signature(probe_img2) == sig
                        ):
                            stopped_reason = "screen_unchanged"
                            break

            sheets = build_contact_sheets(
                scene_items,
                self.output_dir,
                self.run_id,
                file_prefix=f"{prefix}_crawl",
            )
            for sheet in sheets:
                lo, hi = sheet["scene_range"]
                for s_idx in range(lo, hi + 1):
                    sheet_by_idx[s_idx] = sheet["path"]
            update_ledger_sheet_paths(self.ledger_dir, self.run_id, sheet_by_idx)
            coverage = write_coverage_summary(self.ledger_dir)
            if not run_ok:
                completion_status = "partial_error"
            elif stopped_reason == "screen_unchanged":
                completion_status = "stopped_unchanged"
            elif len(scene_items) < self.steps:
                completion_status = "partial"
            else:
                completion_status = "completed"
            result = {
                "ok": run_ok,
                "run_id": self.run_id,
                "steps_requested": self.steps,
                "steps_captured": len(scene_items),
                "completion_status": completion_status,
                "new_scenes": new_scenes,
                "lint_total": lint_total,
                "stopped_reason": stopped_reason,
                "sheets": sheets,
                "coverage": coverage,
            }
            self.write_status(state="done" if run_ok else "partial_error", **result)
            return result
        except Exception as exc:
            self.write_status(
                state="error",
                steps_requested=self.steps,
                steps_captured=len(scene_items),
                completion_status="error",
                error=f"{type(exc).__name__}: {exc}",
            )
            raise
        finally:
            self.cleanup()


def run_crawl_cli(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="freefall-qa crawl")
    p.add_argument("--profile", required=True)
    p.add_argument("--steps", type=int, default=None)
    p.add_argument("--label", default="run1")
    p.add_argument("--game-dir", default="")
    p.add_argument("--ledger-dir", default="")
    p.add_argument("--output-dir", default="")
    p.add_argument("--status-file", default="")
    p.add_argument("--advance-cmd", default="")
    args = p.parse_args(argv)

    profile = load_profile(args.profile)
    crawler = LinearCrawler(
        profile,
        steps=args.steps,
        label=args.label,
        game_dir=args.game_dir or None,
        ledger_dir=args.ledger_dir or None,
        output_dir=args.output_dir or None,
        status_file=args.status_file or None,
        advance_cmd=args.advance_cmd or None,
    )
    res = crawler.run()
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("ok") else 1
