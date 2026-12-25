from __future__ import annotations

import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from freefall_qa.frida_builder import build_frida_agent, write_frida_agent
from freefall_qa.profile import load_profile

REPO_ROOT = Path(__file__).resolve().parents[1]


def _check_js_syntax(js_source: str, tmp_path: Path, name: str) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    out = tmp_path / name
    out.write_text(js_source, encoding="utf-8")
    proc = subprocess.run([node, "--check", str(out)], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"node --check failed for {name}:\n{proc.stderr}"


def test_build_generic_and_d3d9_example_agents_and_x64_abi_safety(tmp_path: Path):
    generic = load_profile(REPO_ROOT / "profiles" / "generic_win32.toml")
    generic_js = build_frida_agent(generic)
    assert "initCursorSafetyHooks" in generic_js
    assert "initDirectInputHook" in generic_js
    assert "registerAdapter" in generic_js
    assert "var ABI = (PTR === 4) ? 'stdcall' : 'win64';" in generic_js
    assert "CreateFileW" in generic_js
    assert "CreateFileA" not in generic_js
    assert "MessageBoxW" in generic_js
    assert "MessageBoxExW" in generic_js
    assert "scaleLogicalToClient" in generic_js
    assert "initAutoD3D9PresentHook" in generic_js
    assert "findSystemD3D9" in generic_js
    assert "GetCursorPos" in generic_js
    assert "ClientToScreen" in generic_js
    assert "ScreenToClient" in generic_js
    assert "lastSetCursorPos" in generic_js
    assert "_sendRelativeMoveTo" in generic_js
    assert "relative_recenter" in generic_js
    assert "postmessage_relative" in generic_js
    assert "WM_MOUSEMOVE" in generic_js
    assert "wmActivateSent" in generic_js
    assert ">>> 0" in generic_js
    # No raw hardcoded 'stdcall' outside the ABI selector line.
    bad_stdcall = [ln for ln in generic_js.splitlines() if "'stdcall'" in ln and "var ABI =" not in ln]
    assert bad_stdcall == [], f"hardcoded stdcall found: {bad_stdcall}"
    _check_js_syntax(generic_js, tmp_path, "generic_agent.js")

    d3d9 = load_profile(REPO_ROOT / "profiles" / "examples" / "d3d9_game.toml")
    d3d9_js = build_frida_agent(d3d9)
    assert "d3d9_sample" in d3d9_js
    assert "triggerPendingFrameCapture" in d3d9_js
    assert "triggerSceneAction" in d3d9_js
    _check_js_syntax(d3d9_js, tmp_path, "d3d9_agent.js")

    written = write_frida_agent(d3d9, tmp_path / "out" / "d3d9.js")
    assert written.is_file() and written.stat().st_size == len(d3d9_js.encode("utf-8"))


def test_feature_toggles_exclude_modules():
    generic = load_profile(REPO_ROOT / "profiles" / "generic_win32.toml")
    minimal = replace(
        generic,
        frida=replace(
            generic.frida,
            cursor_guard=False,
            popup_guard=False,
            dinput_hook=False,
            win32_key_hook=False,
            d3d9_capture=False,
        ),
    )
    js = build_frida_agent(minimal)
    assert "10_cursor_guard.js" not in js
    assert "20_popup_guard.js" not in js
    assert "30_d3d9_capture.js" not in js
    assert "40_input_dinput.js" not in js
    assert "50_input_win32.js" not in js
    assert "90_rpc_core.js" in js
