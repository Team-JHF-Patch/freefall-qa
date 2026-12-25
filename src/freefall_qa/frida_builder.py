"""Assemble modular Frida core JS snippets with an optional target adapter."""

from __future__ import annotations

import json
from pathlib import Path

from .profile import TargetProfile

CORE_DIR = Path(__file__).resolve().parent / "frida_core"


def _read_core(filename: str) -> str:
    path = CORE_DIR / filename
    if not path.is_file():
        raise FileNotFoundError(f"ERR_FFQA_FRIDA_CORE_MISSING: {path}")
    return path.read_text(encoding="utf-8")


def build_frida_config(profile: TargetProfile) -> dict:
    """Build the JSON-serializable CONFIG object embedded into the Frida agent."""
    return {
        "name": profile.target.name,
        "toolPrefix": profile.target.tool_prefix,
        "exeName": profile.target.exe_name,
        "logicalWidth": profile.target.logical_width,
        "logicalHeight": profile.target.logical_height,
        "features": {
            "cursorGuard": profile.frida.cursor_guard,
            "popupGuard": profile.frida.popup_guard,
            "dinputHook": profile.frida.dinput_hook,
            "win32KeyHook": profile.frida.win32_key_hook,
            "d3d9Capture": profile.frida.d3d9_capture,
        },
        "popupSuppressPatterns": list(profile.frida.popup_suppress_patterns),
        "popupBlockPatterns": list(profile.frida.popup_block_patterns),
        "extra": dict(profile.frida.extra_config),
    }


def build_frida_agent(profile: TargetProfile) -> str:
    """Concatenate CONFIG, enabled core JS modules, optional adapter JS, and RPC footer."""
    cfg_json = json.dumps(build_frida_config(profile), ensure_ascii=True, indent=2)
    chunks: list[str] = [
        "'use strict';",
        f"var CONFIG = {cfg_json};",
        "// === 00_header.js ===",
        _read_core("00_header.js"),
    ]

    if profile.frida.cursor_guard:
        chunks.extend(["// === 10_cursor_guard.js ===", _read_core("10_cursor_guard.js")])
    if profile.frida.popup_guard:
        chunks.extend(["// === 20_popup_guard.js ===", _read_core("20_popup_guard.js")])
    if profile.frida.d3d9_capture:
        chunks.extend(["// === 30_d3d9_capture.js ===", _read_core("30_d3d9_capture.js")])
    if profile.frida.dinput_hook:
        chunks.extend(["// === 40_input_dinput.js ===", _read_core("40_input_dinput.js")])
    if profile.frida.win32_key_hook:
        chunks.extend(["// === 50_input_win32.js ===", _read_core("50_input_win32.js")])

    adapter_path = profile.resolved_adapter_path()
    if profile.frida.adapter_script:
        if adapter_path is None or not adapter_path.is_file():
            raise FileNotFoundError(f"ERR_FFQA_ADAPTER_NOT_FOUND: {adapter_path}")
        chunks.extend(
            [
                f"// === adapter: {adapter_path.name} ===",
                adapter_path.read_text(encoding="utf-8"),
            ]
        )

    chunks.extend(["// === 90_rpc_core.js ===", _read_core("90_rpc_core.js")])
    return "\n\n".join(chunks) + "\n"


def write_frida_agent(profile: TargetProfile, out_path: Path) -> Path:
    """Build and persist the assembled Frida agent script to `out_path`."""
    script = build_frida_agent(profile)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(script, encoding="utf-8", newline="\n")
    return out
