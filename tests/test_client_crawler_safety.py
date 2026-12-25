from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image

from freefall_qa import client as client_mod
from freefall_qa import crawler as crawler_mod
from freefall_qa import win32 as win32_mod
from freefall_qa.ledger import append_ledger_record, scene_text_hash
from freefall_qa.profile import default_generic_profile


def test_client_already_running_cleanup_never_kills_existing_pid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    game_dir = tmp_path / "game"
    game_dir.mkdir()
    (game_dir / "App.exe").write_bytes(b"stub")

    killed: list = []
    monkeypatch.setattr(client_mod, "list_pids_by_name", lambda _exe: [4242])
    monkeypatch.setattr(client_mod, "kill_owned_pids", lambda owned: killed.append(owned) or [])

    base = default_generic_profile()
    profile = replace(
        base,
        target=replace(base.target, exe_name="App.exe", game_dir=str(game_dir)),
        freefall=replace(base.freefall, scratch_dir=str(tmp_path / "scratch")),
        frida=replace(base.frida, enabled=False),
    )
    cli = client_mod.FreefallGameClient(profile)
    with pytest.raises(RuntimeError, match="ERR_FFQA_ALREADY_RUNNING"):
        cli.launch_and_attach()
    cli.cleanup()
    assert killed == []


def test_client_blocks_anticheat_and_clamps_dry_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    game_dir = tmp_path / "protected"
    game_dir.mkdir()
    (game_dir / "App.exe").write_bytes(b"stub")
    (game_dir / "EasyAntiCheat_EOS.exe").write_bytes(b"ac")

    base = default_generic_profile()
    profile_ac = replace(
        base,
        target=replace(base.target, exe_name="App.exe", game_dir=str(game_dir)),
        freefall=replace(base.freefall, scratch_dir=str(tmp_path / "scratch")),
        frida=replace(base.frida, enabled=True),
    )
    cli_ac = client_mod.FreefallGameClient(profile_ac)
    with pytest.raises(RuntimeError, match="ERR_FFQA_ANTICHEAT_BLOCKED"):
        cli_ac.launch_and_attach()

    clicks: list = []
    monkeypatch.setattr(client_mod, "post_mouse_click", lambda *args, **kwargs: clicks.append(args) or {"ok": True})
    profile_dry = replace(profile_ac, frida=replace(base.frida, enabled=False))
    cli_dry = client_mod.FreefallGameClient(profile_dry, mode="dry-run")
    cli_dry.hwnd = 1234
    rec = asyncio.run(cli_dry.execute_command({"line": "click 10 20 left", "mode": "background"}))
    assert rec["mode"] == "dry-run"
    assert rec["detail"]["mode_clamped_from"] == "background"
    assert clicks == []


def test_crawler_ownership_double_click_no_auto_pass_and_act_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    game_dir = tmp_path / "game"
    game_dir.mkdir()
    (game_dir / "App.exe").write_bytes(b"stub")
    ledger_dir = tmp_path / "ledger"
    out_dir = tmp_path / "out"

    killed: list = []
    monkeypatch.setattr(crawler_mod, "list_pids_by_name", lambda _exe: [7777])
    monkeypatch.setattr(crawler_mod, "kill_owned_pids", lambda owned: killed.append(owned) or [])

    base = default_generic_profile()
    profile = replace(
        base,
        target=replace(base.target, exe_name="App.exe", game_dir=str(game_dir)),
        freefall=replace(base.freefall, scratch_dir=str(out_dir), ledger_dir=str(ledger_dir)),
        frida=replace(base.frida, enabled=False),
    )

    c_err = crawler_mod.BaseCrawler(profile)
    with pytest.raises(RuntimeError, match="ERR_FFQA_ALREADY_RUNNING"):
        c_err.launch()
    c_err.cleanup()
    assert killed == []

    # Verify double click executes two clicks.
    clicks: list = []
    monkeypatch.setattr(crawler_mod, "post_mouse_click", lambda *args, **kwargs: clicks.append(args) or {"ok": True})
    c_dbl = crawler_mod.BaseCrawler(profile)
    c_dbl.hwnd = 555
    res_dbl = c_dbl.act("double 100 100 left")
    assert res_dbl["ok"] is True
    assert len(clicks) == 2

    # Prior PASS text hash must NOT auto-inherit PASS; act failure must mark ok=False.
    prev_hash = scene_text_hash(["같은 대사"])
    append_ledger_record(
        ledger_dir,
        {"run_id": "prev", "scene_idx": 1, "scene_hash": prev_hash, "vlm_verdict": "PASS"},
    )
    lc = crawler_mod.LinearCrawler(profile, steps=2, label="r1", advance_cmd="click 10 10 left")
    monkeypatch.setattr(lc, "launch", lambda: None)
    monkeypatch.setattr(lc, "cleanup", lambda: None)
    monkeypatch.setattr(lc, "capture", lambda: (Image.new("RGB", (64, 64), (100, 120, 140)), {"source": "fake"}))
    monkeypatch.setattr(lc, "recent_texts_with_meta", lambda limit=16: (["같은 대사"], [False]))
    monkeypatch.setattr(lc, "act", lambda _cmd: {"ok": False, "error": "blocked"})
    run_res = lc.run()
    assert run_res["ok"] is False
    assert run_res["stopped_reason"].startswith("act_failed:")
    rows = [json.loads(ln) for ln in (ledger_dir / "qa_ledger.jsonl").read_text(encoding="utf-8").splitlines()]
    new_row = [r for r in rows if r["run_id"] == lc.run_id][0]
    assert new_row["vlm_verdict"] == "PENDING"
    assert new_row["previously_passed_text"] is True
    assert lc.run_id in new_row["image_path"]


def test_find_target_window_handles_empty_desktop_vs_error(monkeypatch: pytest.MonkeyPatch):
    class _FakeFunc:
        def __init__(self, impl):
            self._impl = impl
            self.argtypes = None
            self.restype = None

        def __call__(self, *args):
            return self._impl(*args)

    class _FakeU32:
        def __init__(self, err_code: int):
            self.EnumWindows = _FakeFunc(lambda _cb, _lp: 0)
            self._err = err_code
            for name in (
                "IsWindow",
                "IsWindowVisible",
                "GetWindowThreadProcessId",
                "GetClientRect",
                "GetWindowRect",
                "GetClassNameW",
                "GetWindowTextW",
                "SetWindowPos",
                "PostMessageA",
                "ChildWindowFromPointEx",
                "MapWindowPoints",
                "GetProcessWindowStation",
                "GetThreadDesktop",
                "GetUserObjectInformationW",
            ):
                setattr(self, name, _FakeFunc(lambda *args: 0))

    monkeypatch.setattr(win32_mod.os, "name", "nt")
    monkeypatch.setattr(win32_mod.ctypes, "WinDLL", lambda *_a, **_kw: _FakeU32(0))
    monkeypatch.setattr(win32_mod.ctypes, "set_last_error", lambda _v: None)
    monkeypatch.setattr(win32_mod.ctypes, "get_last_error", lambda: 0)
    assert win32_mod.find_target_window({1234}) is None

    monkeypatch.setattr(win32_mod.ctypes, "get_last_error", lambda: 5)
    with pytest.raises(RuntimeError, match="ERR_FFQA_ENUMWINDOWS: err=5"):
        win32_mod.find_target_window({1234})


def test_crawler_raises_early_exit_during_stabilization(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    game_dir = tmp_path / "game"
    game_dir.mkdir()
    (game_dir / "App.exe").write_bytes(b"stub")

    class _FakeProc:
        pid = 1001

        @staticmethod
        def poll():
            return None

    monkeypatch.setattr(crawler_mod, "list_pids_by_name", lambda _exe: [])
    monkeypatch.setattr(crawler_mod, "get_process_creation_time", lambda _pid: 123)
    monkeypatch.setattr(crawler_mod, "find_target_window", lambda *_a, **_kw: {"hwnd": 99, "pid": 1001})
    monkeypatch.setattr(crawler_mod, "send_window_to_bottom", lambda _hwnd: None)
    monkeypatch.setattr(crawler_mod, "is_pid_alive", lambda _pid, _hwnd=None: False)
    monkeypatch.setattr(crawler_mod.subprocess, "Popen", lambda *_a, **_kw: _FakeProc())

    base = default_generic_profile()
    profile = replace(
        base,
        target=replace(base.target, exe_name="App.exe", game_dir=str(game_dir), stabilize_delay_s=0.0),
        freefall=replace(base.freefall, scratch_dir=str(tmp_path / "out"), ledger_dir=str(tmp_path / "ledger")),
        frida=replace(base.frida, enabled=False),
    )
    crawler = crawler_mod.BaseCrawler(profile)
    with pytest.raises(RuntimeError, match="ERR_FFQA_TARGET_EXITED_EARLY"):
        crawler.launch()
