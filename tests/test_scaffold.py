from __future__ import annotations

import py_compile
import re
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

from freefall_qa.frida_builder import build_frida_agent
from freefall_qa.profile import load_profile, validate_profile
from freefall_qa.scaffold import PRESET_SPECS, inspect_target, scaffold_target

DRIVE_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:(?:\\+|/)[^\s\\/:*?\"<>|'`]", re.I)


def _make_fake_pe(machine: int, dll_strings: tuple[str, ...]) -> bytes:
    """Build a minimal PE32/PE32+ image with valid OptionalHeader bounds and optional string tail."""
    is_x64 = machine == 0x8664
    opt_size = 0x70 if is_x64 else 0x60
    magic = 0x020B if is_x64 else 0x010B
    buf = bytearray(0x200)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, 0x80)
    buf[0x80:0x84] = b"PE\x00\x00"
    struct.pack_into("<H", buf, 0x84, machine)
    struct.pack_into("<H", buf, 0x86, 1)  # NumberOfSections
    struct.pack_into("<H", buf, 0x94, opt_size)
    struct.pack_into("<H", buf, 0x98, magic)
    for s in dll_strings:
        buf.extend(s.encode("ascii") + b"\x00")
    return bytes(buf)


def test_inspect_legacy_d3d9_with_proxy(tmp_path: Path):
    game_dir = tmp_path / "legacy_game"
    game_dir.mkdir()
    (game_dir / "GameMain.exe").write_bytes(_make_fake_pe(0x014C, ("d3d9.dll", "dinput8.dll", "user32.dll")))
    (game_dir / "unins000.exe").write_bytes(_make_fake_pe(0x014C, ("user32.dll",)))
    (game_dir / "d3d9.dll").write_bytes(b"proxy")

    report = inspect_target(game_dir)
    assert report["ok"] is True
    assert report["selected_exe"] == "GameMain.exe"
    assert report["arch"] == "x86"
    assert report["is_pe"] is True
    assert "d3d9" in report["graphics_apis"]
    assert "dinput8" in report["input_apis"]
    assert report["existing_proxy_dlls"] == ["d3d9.dll"]
    assert report["anticheat_detected"] is False
    assert report["recommended_preset"] == "legacy_d3d9_dinput"


def test_inspect_truncated_pe_is_rejected_and_modern_beats_dinput(tmp_path: Path):
    bad_dir = tmp_path / "bad_pe"
    bad_dir.mkdir()
    trunc = bytearray(70)
    trunc[0:2] = b"MZ"
    struct.pack_into("<I", trunc, 0x3C, 0x40)
    trunc[0x40:0x44] = b"PE\x00\x00"
    struct.pack_into("<H", trunc, 0x44, 0x8664)
    (bad_dir / "Broken.exe").write_bytes(bytes(trunc) + b"d3d9.dll")
    bad_rep = inspect_target(bad_dir)
    assert bad_rep["is_pe"] is False
    assert bad_rep["recommended_preset"] == "win32_gui_light"
    assert bad_rep["low_confidence"] is True

    # Modern Unity/DX11 referencing dinput8.dll for gamepad fallback must stay modern_dx11_unity.
    unity_dir = tmp_path / "unity_dinput"
    unity_dir.mkdir()
    (unity_dir / "Player.exe").write_bytes(_make_fake_pe(0x8664, ("d3d11.dll", "dxgi.dll", "dinput8.dll")))
    (unity_dir / "UnityPlayer.dll").write_bytes(b"stub")
    (unity_dir / "Player_Data").mkdir()
    rep = inspect_target(unity_dir)
    assert rep["arch"] == "x64"
    assert "unity" in rep["engine_hints"]
    assert rep["recommended_preset"] == "modern_dx11_unity"


def test_inspect_subfolder_exe_and_missing_explicit_exe(tmp_path: Path):
    game_dir = tmp_path / "sub_game"
    (game_dir / "bin").mkdir(parents=True)
    (game_dir / "bin" / "MainGame.exe").write_bytes(_make_fake_pe(0x8664, ("d3d11.dll",)))
    rep = inspect_target(game_dir)
    assert rep["selected_exe"] == "bin/MainGame.exe"

    with pytest.raises(FileNotFoundError, match="ERR_FFQA_EXE_NOT_FOUND"):
        inspect_target(game_dir, exe_name="Missing.exe")


def test_inspect_anticheat_precision_and_blocks_explicit_preset(tmp_path: Path):
    clean_dir = tmp_path / "vanguard_game"
    clean_dir.mkdir()
    (clean_dir / "Vanguard Princess.exe").write_bytes(_make_fake_pe(0x014C, ("d3d9.dll",)))
    assert inspect_target(clean_dir)["anticheat_detected"] is False

    game_dir = tmp_path / "protected_game"
    game_dir.mkdir()
    (game_dir / "Client.exe").write_bytes(_make_fake_pe(0x8664, ("d3d9.dll", "dinput8.dll")))
    (game_dir / "EasyAntiCheat_EOS.exe").write_bytes(b"stub")
    report = inspect_target(game_dir)
    assert report["anticheat_detected"] is True
    assert "EasyAntiCheat" in report["anticheat_signals"]
    assert report["recommended_preset"] == "frida_blocked_anticheat"

    out_dir = tmp_path / "blocked_out"
    with pytest.raises(ValueError, match="ERR_FFQA_ANTICHEAT_BLOCKED"):
        scaffold_target(
            out_dir,
            name="Protected",
            tool_prefix="prot_app",
            preset="legacy_d3d9_dinput",
            inspect_report=report,
        )
    assert not out_dir.exists()


def test_scaffold_escapes_toml_and_validates_before_writing(tmp_path: Path):
    out_dir = tmp_path / "escaped"
    res = scaffold_target(
        out_dir,
        name='The "Best"\nGame',
        tool_prefix="best_game",
        exe_name=r"bin\Game.exe",
        preset="win32_gui_light",
    )
    assert res["ok"] is True
    loaded = load_profile(res["profile_path"])
    assert loaded.target.name == 'The "Best"\nGame'
    assert loaded.target.exe_name == r"bin\Game.exe"

    bad_dir = tmp_path / "bad_scaf"
    with pytest.raises(ValueError, match="ERR_FFQA_PROFILE_INVALID"):
        scaffold_target(
            bad_dir,
            name="BadPort",
            tool_prefix="bad_port",
            port=80,
            preset="win32_gui_light",
        )
    assert not bad_dir.exists()


@pytest.mark.parametrize("preset", list(PRESET_SPECS.keys()))
def test_scaffold_all_presets_valid_and_portable(tmp_path: Path, preset: str):
    out_dir = tmp_path / f"scaf_{preset}"
    fake_report = {
        "arch": "x86" if preset == "legacy_d3d9_dinput" else "x64",
        "selected_exe": "Sample.exe",
        "engine_hints": ["native_win32"],
        "existing_proxy_dlls": ["d3d9.dll"] if preset == "legacy_d3d9_dinput" else [],
        "anticheat_detected": preset == "frida_blocked_anticheat",
        "anticheat_signals": ["EasyAntiCheat"] if preset == "frida_blocked_anticheat" else [],
        "recommended_preset": preset,
    }
    res = scaffold_target(
        out_dir,
        name=f"Target {preset}",
        tool_prefix="sample_app",
        preset=preset,
        with_crawler=(preset == "legacy_d3d9_dinput"),
        inspect_report=fake_report,
    )
    assert res["ok"] is True
    assert res["preset"] == preset

    profile = load_profile(res["profile_path"])
    assert validate_profile(profile) is not None

    if profile.frida.enabled:
        js = build_frida_agent(profile)
        node = shutil.which("node")
        if node:
            js_path = tmp_path / f"{preset}_agent.js"
            js_path.write_text(js, encoding="utf-8", newline="\n")
            proc = subprocess.run([node, "--check", str(js_path)], capture_output=True, text=True, check=False)
            assert proc.returncode == 0, proc.stderr

    crawler_path = out_dir / "crawlers" / "sample_app_crawler.py"
    if crawler_path.is_file():
        py_compile.compile(str(crawler_path), cfile=str(tmp_path / "crawler.pyc"), doraise=True)
        assert "--advance-cmd" in crawler_path.read_text(encoding="utf-8")

    for written in res["files_written"]:
        text = Path(written).read_text(encoding="utf-8")
        assert DRIVE_PATH_RE.search(text) is None, f"Drive path leaked in {written}"

    with pytest.raises(FileExistsError, match="ERR_FFQA_SCAFFOLD_EXISTS"):
        scaffold_target(out_dir, name="Dup", tool_prefix="sample_app", preset=preset)

    res_over = scaffold_target(
        out_dir,
        name="Dup OK",
        tool_prefix="sample_app",
        preset=preset,
        overwrite=True,
    )
    assert res_over["ok"] is True
