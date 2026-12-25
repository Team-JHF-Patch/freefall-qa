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
    assert run_res["steps_requested"] == 2
    assert run_res["steps_captured"] == 1
    assert run_res["completion_status"] == "partial_error"
    assert run_res["stopped_reason"].startswith("act_failed:")
    rows = [json.loads(ln) for ln in (ledger_dir / "qa_ledger.jsonl").read_text(encoding="utf-8").splitlines()]
    new_row = [r for r in rows if r["run_id"] == lc.run_id][0]
    assert new_row["vlm_verdict"] == "PENDING"
    assert new_row["previously_passed_text"] is True
    assert lc.run_id in new_row["image_path"]


def test_crawler_reports_steps_requested_and_completion_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    game_dir = tmp_path / "game"
    game_dir.mkdir()
    (game_dir / "App.exe").write_bytes(b"stub")
    base = default_generic_profile()
    profile = replace(
        base,
        target=replace(base.target, exe_name="App.exe", game_dir=str(game_dir)),
        freefall=replace(base.freefall, scratch_dir=str(tmp_path / "out"), ledger_dir=str(tmp_path / "ledger")),
        frida=replace(base.frida, enabled=False),
    )

    def _patterned(c1: tuple[int, int, int], c2: tuple[int, int, int]) -> Image.Image:
        # Use non-flat two-tone images so skip_flash_std does not discard them as solid flashes.
        row = bytes(c1) * 32 + bytes(c2) * 32
        return Image.frombytes("RGB", (64, 64), row * 64)

    frames = [
        _patterned((10, 20, 30), (240, 200, 180)),
        _patterned((120, 140, 160), (20, 230, 80)),
        _patterned((200, 40, 240), (30, 60, 90)),
    ]
    idx_box = {"i": 0}

    def fake_changing_capture():
        img = frames[min(idx_box["i"], len(frames) - 1)]
        idx_box["i"] += 1
        return img, {"source": "fake"}

    lc_ok = crawler_mod.LinearCrawler(profile, steps=2, label="ok2", advance_cmd="click 10 10 left")
    monkeypatch.setattr(lc_ok, "launch", lambda: None)
    monkeypatch.setattr(lc_ok, "cleanup", lambda: None)
    monkeypatch.setattr(lc_ok, "capture", fake_changing_capture)
    monkeypatch.setattr(lc_ok, "recent_texts_with_meta", lambda limit=16: (["대사"], [False]))
    monkeypatch.setattr(lc_ok, "act", lambda _cmd: {"ok": True})
    monkeypatch.setattr(crawler_mod.time, "sleep", lambda _s: None)
    res_ok = lc_ok.run()
    assert res_ok["ok"] is True
    assert res_ok["steps_requested"] == 2
    assert res_ok["steps_captured"] == 2
    assert res_ok["completion_status"] == "completed"

    static_img = _patterned((50, 60, 70), (210, 220, 230))
    lc_same = crawler_mod.LinearCrawler(profile, steps=3, label="same", advance_cmd="click 10 10 left")
    monkeypatch.setattr(lc_same, "launch", lambda: None)
    monkeypatch.setattr(lc_same, "cleanup", lambda: None)
    monkeypatch.setattr(lc_same, "capture", lambda: (static_img, {"source": "fake"}))
    monkeypatch.setattr(lc_same, "recent_texts_with_meta", lambda limit=16: (["정지"], [False]))
    monkeypatch.setattr(lc_same, "act", lambda _cmd: {"ok": True})
    res_same = lc_same.run()
    assert res_same["ok"] is True
    assert res_same["steps_requested"] == 3
    assert res_same["steps_captured"] == 1
    assert res_same["stopped_reason"] == "screen_unchanged"
    assert res_same["completion_status"] == "stopped_unchanged"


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

    orig_os_name = win32_mod.os.name
    monkeypatch.setattr(win32_mod, "_is_windows", lambda: True)
    monkeypatch.setattr(win32_mod, "_load_user32", lambda: _FakeU32(0))
    monkeypatch.setattr(win32_mod, "_make_wnd_enum_proc", lambda: (lambda fn: fn))
    monkeypatch.setattr(win32_mod, "_set_last_error", lambda _v: None)
    monkeypatch.setattr(win32_mod, "_get_last_error", lambda: 0)
    assert win32_mod.find_target_window({1234}) is None

    monkeypatch.setattr(win32_mod, "_get_last_error", lambda: 5)
    with pytest.raises(RuntimeError, match="ERR_FFQA_ENUMWINDOWS: err=5"):
        win32_mod.find_target_window({1234})
    assert win32_mod.os.name == orig_os_name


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


def test_client_input_generation_prevents_pre_action_frame_consuming_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    game_dir = tmp_path / "game"
    game_dir.mkdir()
    (game_dir / "App.exe").write_bytes(b"stub")
    monkeypatch.setattr(client_mod, "post_mouse_click", lambda *args, **kwargs: {"ok": True})

    base = default_generic_profile()
    profile = replace(
        base,
        target=replace(base.target, exe_name="App.exe", game_dir=str(game_dir)),
        freefall=replace(base.freefall, scratch_dir=str(tmp_path / "scratch")),
        frida=replace(base.frida, enabled=False),
    )
    cli = client_mod.FreefallGameClient(profile, mode="background")
    cli.hwnd = 1234
    cli.frame_seq = 10
    cli._last_sync_t = 100.0

    # Snapshot generation 0 before an input command completes during in-flight capture.
    cap_gen_before = cli._input_gen
    cap_cmd_before = cli.cmd_seq
    rec = asyncio.run(cli.execute_command({"line": "click 10 20 left", "mode": "background"}))
    assert rec["ok"] is True
    assert cli._input_gen == 1

    # Saving the stale pre-action capture must NOT advance latest_native_input_gen or clear pending sync.
    cli.frame_seq = 11
    cli._record_native_sync_meta(cap_gen_before, cap_cmd_before)
    assert cli.latest_native_input_gen == 0
    assert cli._synced_input_gen == 0
    assert cli._should_sync_native(cap_gen_before, sig_changed=False, ts=100.1) is False
    assert cli._should_sync_native(cli._input_gen, sig_changed=False, ts=100.1) is True

    # Next capture started after input advances both markers.
    cli.frame_seq = 12
    cli._record_native_sync_meta(cli._input_gen, cli.cmd_seq, synced_sig="sigA")
    assert cli.latest_native_input_gen == 1
    assert cli._synced_input_gen == 1
    assert cli._should_sync_native(cli._input_gen, sig_changed=False, ts=100.1) is False

    # Throttled change must still sync once 0.25s passes even if the screen then holds still.
    cli._last_sync_t = 100.0
    unsynced_change = "sigB" != cli._last_synced_sig
    assert cli._should_sync_native(cli._input_gen, sig_changed=unsynced_change, ts=100.10) is False
    assert cli._should_sync_native(cli._input_gen, sig_changed=unsynced_change, ts=100.26) is True
    cli._record_native_sync_meta(cli._input_gen, cli.cmd_seq, synced_sig="sigB")
    assert ("sigB" != cli._last_synced_sig) is False


def test_crawler_exception_status_records_completion_and_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    game_dir = tmp_path / "game"
    game_dir.mkdir()
    (game_dir / "App.exe").write_bytes(b"stub")
    status_path = tmp_path / "out" / "crawl_err_status.json"
    base = default_generic_profile()
    profile = replace(
        base,
        target=replace(base.target, exe_name="App.exe", game_dir=str(game_dir)),
        freefall=replace(base.freefall, scratch_dir=str(tmp_path / "out"), ledger_dir=str(tmp_path / "ledger")),
        frida=replace(base.frida, enabled=False),
    )

    lc = crawler_mod.LinearCrawler(
        profile, steps=3, label="err", status_file=status_path, advance_cmd="click 10 10 left"
    )
    monkeypatch.setattr(lc, "launch", lambda: None)
    monkeypatch.setattr(lc, "cleanup", lambda: None)
    monkeypatch.setattr(lc, "capture", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError, match="boom"):
        lc.run()

    st = json.loads(status_path.read_text(encoding="utf-8"))
    assert st["state"] == "error"
    assert st["completion_status"] == "error"
    assert st["steps_requested"] == 3
    assert st["steps_captured"] == 0


def test_client_d3d9_fallback_sets_degraded_and_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    game_dir = tmp_path / "game"
    game_dir.mkdir()
    (game_dir / "App.exe").write_bytes(b"stub")
    base = default_generic_profile()
    profile = replace(
        base,
        target=replace(base.target, exe_name="App.exe", game_dir=str(game_dir)),
        freefall=replace(base.freefall, scratch_dir=str(tmp_path / "scratch")),
        capture=replace(base.capture, mode="auto"),
        frida=replace(base.frida, enabled=True),
    )
    cli = client_mod.FreefallGameClient(profile, mode="background")
    cli.hwnd = 1234
    cli.use_d3d9_capture = True
    cli.frida_script = object()

    pw_img = Image.new("RGB", (64, 64), (255, 255, 255))
    d3d_img = Image.new("RGB", (64, 64), (20, 80, 160))

    monkeypatch.setattr(
        client_mod,
        "capture_window_d3d9",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("ERR_FFQA_D3D9_CAPTURE_TIMEOUT: seq=24")),
    )
    monkeypatch.setattr(client_mod, "capture_window_pw", lambda *_a, **_kw: (pw_img, {"source": "printwindow"}))
    img_fb, meta_fb = cli._capture()
    assert img_fb is pw_img
    assert meta_fb["source"] == "printwindow"
    assert cli.d3d9_capture_degraded is True
    assert "ERR_FFQA_D3D9_CAPTURE_TIMEOUT" in (cli.d3d9_last_error or "")

    monkeypatch.setattr(
        client_mod,
        "capture_window_d3d9",
        lambda *_a, **_kw: (d3d_img, {"source": "d3d9_backbuffer"}),
    )
    img_ok, meta_ok = cli._capture()
    assert img_ok is d3d_img
    assert meta_ok["source"] == "d3d9_backbuffer"
    assert cli.d3d9_capture_degraded is False
    assert cli.d3d9_last_error is None


def test_client_pulse_activate_on_d3d9_timeout_respects_cooldown_and_inflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    game_dir = tmp_path / "game"
    game_dir.mkdir()
    (game_dir / "App.exe").write_bytes(b"stub")
    base = default_generic_profile()
    profile = replace(
        base,
        target=replace(base.target, exe_name="App.exe", game_dir=str(game_dir)),
        freefall=replace(base.freefall, scratch_dir=str(tmp_path / "scratch")),
        capture=replace(base.capture, mode="auto"),
        frida=replace(base.frida, enabled=True),
    )

    pulses: list[str] = []

    class _FakeExports:
        @staticmethod
        def pulse_activate():
            pulses.append("pulse")
            return {"ok": True}

    class _FakeScript:
        exports_sync = _FakeExports()

    cli = client_mod.FreefallGameClient(profile, mode="background")
    cli.hwnd = 1234
    cli.use_d3d9_capture = True
    cli.frida_script = _FakeScript()
    monkeypatch.setattr(
        client_mod,
        "capture_window_pw",
        lambda *_a, **_kw: (Image.new("RGB", (64, 64), (255, 255, 255)), {"source": "printwindow"}),
    )

    # inFlight=True timeout must NOT send pulse_activate.
    monkeypatch.setattr(
        client_mod,
        "capture_window_d3d9",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            RuntimeError("ERR_FFQA_D3D9_CAPTURE_TIMEOUT: seq=1 pending=False inFlight=True err=None")
        ),
    )
    cli._capture()
    assert pulses == []

    # Idle pending=True timeout sends pulse_activate once; immediate repeat respects cooldown.
    monkeypatch.setattr(
        client_mod,
        "capture_window_d3d9",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            RuntimeError("ERR_FFQA_D3D9_CAPTURE_TIMEOUT: seq=2 pending=True inFlight=False err=None")
        ),
    )
    cli._capture()
    cli._capture()
    assert pulses == ["pulse"]
