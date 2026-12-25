"""Read-only Windows target inspection and portable profile/adapter scaffolding."""

from __future__ import annotations

import json
import re
import struct
import tomllib
from pathlib import Path
from typing import Any

from .frida_builder import build_frida_agent
from .profile import profile_from_dict

_TOOL_PREFIX_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_MAX_SCAN_BYTES = 16 * 1024 * 1024
_MAX_DIR_ENTRIES = 2000

_HELPER_EXE_RE = re.compile(
    r"(?:unins|setup|install|crash|report|updater|patcher|vc_redist|vcredist|dxsetup|prereq|helper)",
    re.IGNORECASE,
)

_GRAPHICS_DLLS: tuple[tuple[str, str], ...] = (
    ("d3d9.dll", "d3d9"),
    ("d3d11.dll", "d3d11"),
    ("dxgi.dll", "dxgi"),
    ("d3d8.dll", "d3d8"),
    ("ddraw.dll", "ddraw"),
    ("opengl32.dll", "opengl"),
    ("vulkan-1.dll", "vulkan"),
)

_INPUT_DLLS: tuple[tuple[str, str], ...] = (
    ("dinput8.dll", "dinput8"),
    ("dinput.dll", "dinput"),
    ("xinput1_4.dll", "xinput"),
    ("xinput1_3.dll", "xinput"),
    ("xinput9_1_0.dll", "xinput"),
    ("user32.dll", "user32"),
    ("gdi32.dll", "gdi32"),
)

_GFX_MAP = dict(_GRAPHICS_DLLS)
_INP_MAP = dict(_INPUT_DLLS)
_PROXY_DLL_NAMES = frozenset({"d3d9.dll", "dinput8.dll", "dxgi.dll", "version.dll", "winmm.dll", "dsound.dll"})

# Exact-oriented tokens minimize false positives (e.g., games titled "Vanguard ...").
_ANTICHEAT_TOKENS: tuple[tuple[str, str], ...] = (
    ("easyanticheat", "EasyAntiCheat"),
    ("battleye", "BattlEye"),
    ("beclient", "BattlEye"),
    ("beservice", "BattlEye"),
    ("vgk.sys", "Vanguard"),
    ("vgc.exe", "Vanguard"),
    ("riot vanguard", "Vanguard"),
    ("gameguard", "GameGuard"),
    ("gamemon", "GameGuard"),
    ("nprotect", "nProtect"),
    ("xigncode", "XIGNCODE"),
    ("blackcipher", "BlackCipher"),
    ("denuvo", "Denuvo"),
    ("mhyprot", "miHoYoProtect"),
    ("hackshield", "HackShield"),
    ("punkbuster", "PunkBuster"),
    ("ace-base", "ACE"),
    ("anticheat", "GenericAntiCheat"),
)

PRESET_SPECS: dict[str, dict[str, Any]] = {
    "legacy_d3d9_dinput": {
        "description": "Legacy Direct3D 9 / DirectInput game with optional backbuffer and text hooks.",
        "capture_mode": "auto",
        "frida_enabled": True,
        "cursor_guard": True,
        "popup_guard": True,
        "dinput_hook": True,
        "win32_key_hook": True,
        "d3d9_capture": True,
        "with_adapter": True,
        "decoder": "cp949",
        "fallback_encoding": "cp950",
        "min_window_width": 640,
        "min_window_height": 480,
    },
    "modern_dx11_unity": {
        "description": "Modern DX11+/Unity/Unreal/Godot/RPG Maker/Ren'Py/Electron title using PrintWindow capture.",
        "capture_mode": "printwindow",
        "frida_enabled": True,
        "cursor_guard": True,
        "popup_guard": False,
        "dinput_hook": False,
        "win32_key_hook": True,
        "d3d9_capture": False,
        "with_adapter": False,
        "decoder": "utf8",
        "fallback_encoding": "utf8",
        "min_window_width": 640,
        "min_window_height": 360,
    },
    "win32_gui_light": {
        "description": "Standard Win32 GUI application without Frida instrumentation.",
        "capture_mode": "printwindow",
        "frida_enabled": False,
        "cursor_guard": False,
        "popup_guard": False,
        "dinput_hook": False,
        "win32_key_hook": False,
        "d3d9_capture": False,
        "with_adapter": False,
        "decoder": "utf8",
        "fallback_encoding": "utf8",
        "min_window_width": 320,
        "min_window_height": 240,
    },
    "frida_blocked_anticheat": {
        "description": "Protected target with anti-cheat signals; Frida instrumentation is disabled.",
        "capture_mode": "printwindow",
        "frida_enabled": False,
        "cursor_guard": False,
        "popup_guard": False,
        "dinput_hook": False,
        "win32_key_hook": False,
        "d3d9_capture": False,
        "with_adapter": False,
        "decoder": "utf8",
        "fallback_encoding": "utf8",
        "min_window_width": 320,
        "min_window_height": 240,
    },
}


def _toml_str(value: str) -> str:
    return json.dumps(str(value), ensure_ascii=False)


def _iter_shallow(root: Path, max_depth: int = 4, max_entries: int = _MAX_DIR_ENTRIES) -> list[Path]:
    """Enumerate files and directories up to `max_depth` and `max_entries` without modifying anything."""
    entries: list[Path] = []
    root_resolved = root.resolve()
    stack: list[tuple[Path, int]] = [(root_resolved, 0)]
    while stack and len(entries) < max_entries:
        cur, depth = stack.pop()
        try:
            children = sorted(cur.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for child in children:
            entries.append(child)
            if len(entries) >= max_entries:
                break
            if child.is_dir() and depth + 1 < max_depth:
                stack.append((child, depth + 1))
    return entries


def detect_anticheat_signals(game_dir: Path | None) -> list[str]:
    """Scan a target directory read-only for known anti-cheat artifacts."""
    if game_dir is None:
        return []
    target_dir = Path(game_dir).resolve()
    if not target_dir.is_dir():
        return []
    signals: list[str] = []
    for entry in _iter_shallow(target_dir, max_depth=4):
        low = entry.name.lower()
        for token, label in _ANTICHEAT_TOKENS:
            if token in low and label not in signals:
                signals.append(label)
    return signals


def _rva_to_offset(rva: int, sections: list[tuple[int, int, int, int]]) -> int | None:
    for vaddr, vsize, raw_ptr, raw_size in sections:
        span = max(vsize, raw_size)
        if vaddr <= rva < vaddr + span:
            off = raw_ptr + (rva - vaddr)
            if raw_ptr <= off < raw_ptr + raw_size:
                return off
    return None


def _read_cstr(data: bytes, offset: int, limit: int = 256) -> str:
    if offset < 0 or offset >= len(data):
        return ""
    end = data.find(b"\x00", offset, min(len(data), offset + limit))
    if end < 0:
        end = min(len(data), offset + limit)
    return data[offset:end].decode("ascii", errors="ignore").strip()


def _parse_import_dlls(data: bytes, e_lfanew: int) -> tuple[list[str], bool]:
    """Parse PE32/PE32+ Import and Delay-Import directories to return imported DLL names."""
    if e_lfanew + 24 > len(data):
        return [], False
    num_sections = struct.unpack_from("<H", data, e_lfanew + 6)[0]
    opt_size = struct.unpack_from("<H", data, e_lfanew + 20)[0]
    opt_off = e_lfanew + 24
    if opt_size < 0x60 or opt_off + opt_size > len(data):
        return [], False
    magic = struct.unpack_from("<H", data, opt_off)[0]
    if magic == 0x010B:  # PE32
        dd_off = opt_off + 96
        num_rva_off = opt_off + 92
    elif magic == 0x020B:  # PE32+
        if opt_size < 0x70:
            return [], False
        dd_off = opt_off + 112
        num_rva_off = opt_off + 108
    else:
        return [], False

    num_rva = struct.unpack_from("<I", data, num_rva_off)[0]
    sec_off = opt_off + opt_size
    if sec_off + num_sections * 40 > len(data) or num_sections == 0:
        return [], False

    sections: list[tuple[int, int, int, int]] = []
    for i in range(num_sections):
        base = sec_off + i * 40
        vsize, vaddr, raw_size, raw_ptr = struct.unpack_from("<4I", data, base + 8)
        sections.append((vaddr, vsize, raw_ptr, raw_size))

    dlls: list[str] = []

    def _add(name: str) -> None:
        low = name.lower()
        if low.endswith(".dll") and low not in dlls:
            dlls.append(low)

    parsed_dir = False
    if num_rva > 1 and dd_off + 16 <= opt_off + opt_size:
        imp_rva, imp_size = struct.unpack_from("<2I", data, dd_off + 8)
        if imp_rva and imp_size:
            imp_off = _rva_to_offset(imp_rva, sections)
            if imp_off is not None:
                parsed_dir = True
                for idx in range(512):
                    desc_off = imp_off + idx * 20
                    if desc_off + 20 > len(data):
                        break
                    orig_thunk, _ts, _fwd, name_rva, first_thunk = struct.unpack_from("<5I", data, desc_off)
                    if not (orig_thunk or name_rva or first_thunk):
                        break
                    name_off = _rva_to_offset(name_rva, sections)
                    if name_off is not None:
                        _add(_read_cstr(data, name_off))

    if num_rva > 13 and dd_off + 14 * 8 <= opt_off + opt_size:
        delay_rva, delay_size = struct.unpack_from("<2I", data, dd_off + 13 * 8)
        if delay_rva and delay_size:
            delay_off = _rva_to_offset(delay_rva, sections)
            if delay_off is not None:
                parsed_dir = True
                for idx in range(256):
                    desc_off = delay_off + idx * 32
                    if desc_off + 32 > len(data):
                        break
                    attrs, name_rva = struct.unpack_from("<2I", data, desc_off)
                    if not (attrs or name_rva):
                        break
                    name_off = _rva_to_offset(name_rva, sections)
                    if name_off is not None:
                        _add(_read_cstr(data, name_off))

    return dlls, parsed_dir


def _inspect_pe(exe_path: Path, rel_exe_name: str | None = None) -> dict[str, Any]:
    """Parse PE32/PE32+ header and import directories read-only with heuristic fallback."""
    info: dict[str, Any] = {
        "exe_name": rel_exe_name or exe_path.name,
        "arch": "unknown",
        "is_pe": False,
        "graphics_apis": [],
        "input_apis": [],
        "imported_dlls": [],
        "import_source": "none",
        "low_confidence": False,
    }
    try:
        size = exe_path.stat().st_size
        read_len = min(size, _MAX_SCAN_BYTES)
        with exe_path.open("rb") as fh:
            data = fh.read(read_len)
    except OSError as exc:
        info["error"] = f"{type(exc).__name__}: {exc}"
        info["low_confidence"] = True
        return info

    if len(data) < 0x40 or data[:2] != b"MZ":
        info["low_confidence"] = True
        return info

    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    if e_lfanew < 0x40 or e_lfanew + 24 > len(data) or data[e_lfanew : e_lfanew + 4] != b"PE\x00\x00":
        info["low_confidence"] = True
        return info

    opt_size = struct.unpack_from("<H", data, e_lfanew + 20)[0]
    opt_off = e_lfanew + 24
    if opt_size < 0x60 or opt_off + opt_size > len(data):
        info["low_confidence"] = True
        return info
    magic = struct.unpack_from("<H", data, opt_off)[0]
    if magic not in (0x010B, 0x020B):
        info["low_confidence"] = True
        return info
    if magic == 0x020B and opt_size < 0x70:
        info["low_confidence"] = True
        return info

    info["is_pe"] = True
    machine = struct.unpack_from("<H", data, e_lfanew + 4)[0]
    if machine == 0x014C:
        info["arch"] = "x86"
    elif machine == 0x8664:
        info["arch"] = "x64"
    else:
        info["arch"] = f"machine_0x{machine:04x}"

    imported_dlls, parsed_dir = _parse_import_dlls(data, e_lfanew)
    if parsed_dir and imported_dlls:
        info["imported_dlls"] = imported_dlls
        info["import_source"] = "import_table"
        gfx = [label for dll, label in _GRAPHICS_DLLS if dll in imported_dlls]
        inp = [label for dll, label in _INPUT_DLLS if dll in imported_dlls]
        info["graphics_apis"] = list(dict.fromkeys(gfx))
        info["input_apis"] = list(dict.fromkeys(inp))
        return info

    # Fallback heuristic for packed/stub binaries where import tables are stripped or empty.
    lower_blob = data.lower()
    gfx = [label for dll, label in _GRAPHICS_DLLS if dll.encode("ascii") in lower_blob]
    inp = [label for dll, label in _INPUT_DLLS if dll.encode("ascii") in lower_blob]
    info["graphics_apis"] = list(dict.fromkeys(gfx))
    info["input_apis"] = list(dict.fromkeys(inp))
    info["import_source"] = "string_heuristic"
    info["low_confidence"] = True
    return info


def _is_godot_pck(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            return fh.read(4) == b"GDPC"
    except OSError:
        return False


def _detect_engines(entries: list[Path], game_dir: Path, selected_exe_stem: str = "") -> list[str]:
    names_lower = {p.name.lower() for p in entries}
    rels_lower = {p.relative_to(game_dir).as_posix().lower() for p in entries}
    hints: list[str] = []

    unity_data_dir = f"{selected_exe_stem.lower()}_data" if selected_exe_stem else ""
    if (
        "unityplayer.dll" in names_lower
        or "gameassembly.dll" in names_lower
        or (unity_data_dir and unity_data_dir in names_lower)
    ):
        hints.append("unity")
    if any(r.endswith(".uproject") or "binaries/win64" in r or r.startswith("engine/") for r in rels_lower):
        hints.append("unreal")
    if (
        ("www" in names_lower and ("nw.dll" in names_lower or "package.json" in names_lower))
        or "rmmz_core.js" in names_lower
        or ("nw.dll" in names_lower and "package.json" in names_lower)
        or any(n.startswith("rgss") and n.endswith(".dll") for n in names_lower)
    ):
        hints.append("rpgmaker")
    if (
        "electron.exe" in names_lower
        or "app.asar" in names_lower
        or any(r.endswith("resources/app.asar") for r in rels_lower)
        or "chrome_100_percent.pak" in names_lower
    ):
        hints.append("electron")
    if "renpy" in names_lower or any(r.endswith(".rpa") for r in rels_lower):
        hints.append("renpy")
    if any(n.endswith(".xp3") for n in names_lower):
        hints.append("kirikiri")
    if any("godot" in p.name.lower() for p in entries) or any(
        p.is_file() and p.suffix.lower() == ".pck" and _is_godot_pck(p) for p in entries
    ):
        hints.append("godot")

    if not hints:
        hints.append("native_win32")
    return hints


def _rank_exe(exe_path: Path, game_dir: Path, explicit_exe: str) -> tuple[int, int, int, str]:
    rel_posix = exe_path.relative_to(game_dir).as_posix()
    rel_low = rel_posix.lower()
    exp_norm = explicit_exe.replace("\\", "/").strip().lower()
    if exp_norm and (rel_low == exp_norm or exe_path.name.lower() == exp_norm):
        return (0, 0, 0, rel_low)
    depth_penalty = 0 if exe_path.parent == game_dir else 1
    helper_penalty = 1 if _HELPER_EXE_RE.search(exe_path.name) else 0
    try:
        size = exe_path.stat().st_size
    except OSError:
        size = 0
    return (1 + helper_penalty, depth_penalty, -size, rel_low)


def inspect_target(game_dir: Path, exe_name: str = "") -> dict[str, Any]:
    """Read-only reconnaissance of a Windows target directory to pick a safe preset."""
    target_dir = Path(game_dir).resolve()
    if not target_dir.is_dir():
        raise FileNotFoundError(f"ERR_FFQA_TARGET_DIR_MISSING: {target_dir}")

    entries = _iter_shallow(target_dir, max_depth=4)
    root_entries = [p for p in entries if p.parent == target_dir]
    all_exes = [p for p in entries if p.is_file() and p.suffix.lower() == ".exe"]

    explicit = exe_name.strip()
    if explicit:
        exp_norm = explicit.replace("\\", "/").lower()
        matches = [
            p
            for p in all_exes
            if p.relative_to(target_dir).as_posix().lower() == exp_norm or p.name.lower() == exp_norm
        ]
        if not matches:
            raise FileNotFoundError(f"ERR_FFQA_EXE_NOT_FOUND: '{explicit}' in {target_dir}")
        exe_candidates = matches + [p for p in all_exes if p not in matches]
    else:
        exe_candidates = all_exes

    exe_candidates.sort(key=lambda p: _rank_exe(p, target_dir, explicit))

    primary_pe: dict[str, Any] = {
        "exe_name": explicit,
        "arch": "unknown",
        "is_pe": False,
        "graphics_apis": [],
        "input_apis": [],
        "imported_dlls": [],
        "import_source": "none",
        "low_confidence": True,
    }
    selected_exe = exe_candidates[0] if exe_candidates else None
    selected_rel = ""
    if selected_exe is not None:
        selected_rel = selected_exe.relative_to(target_dir).as_posix()
        primary_pe = _inspect_pe(selected_exe, rel_exe_name=selected_rel)

    existing_proxies = sorted(
        p.name for p in root_entries if p.is_file() and p.name.lower() in _PROXY_DLL_NAMES
    )

    anticheat_signals = detect_anticheat_signals(target_dir)
    anticheat_detected = len(anticheat_signals) > 0

    engine_hints = _detect_engines(entries, target_dir, selected_exe.stem if selected_exe else "")
    gfx = set(primary_pe.get("graphics_apis") or [])
    inp = set(primary_pe.get("input_apis") or [])
    modern_engines = {"unity", "unreal", "rpgmaker", "renpy", "godot", "electron"}
    low_confidence = bool(primary_pe.get("low_confidence"))

    warnings: list[str] = []
    if anticheat_detected:
        preset = "frida_blocked_anticheat"
        warnings.append(
            f"Anti-cheat signals detected ({', '.join(anticheat_signals)}); Frida instrumentation disabled."
        )
    elif not primary_pe.get("is_pe"):
        preset = "win32_gui_light"
        low_confidence = True
        warnings.append("Selected target is not a valid PE32/PE32+ executable; defaulting to non-Frida preset.")
    elif (set(engine_hints) & modern_engines) or (
        bool(gfx & {"d3d11", "dxgi", "opengl", "vulkan"}) and "d3d9" not in gfx
    ):
        preset = "modern_dx11_unity"
    elif bool(gfx & {"d3d9", "d3d8", "ddraw"}) or bool(inp & {"dinput8", "dinput"}):
        preset = "legacy_d3d9_dinput"
    else:
        preset = "win32_gui_light"

    if primary_pe.get("import_source") == "string_heuristic":
        warnings.append(
            "PE import table unavailable or empty (possibly packed); DLL detection fell back to string heuristic."
        )
    if existing_proxies:
        warnings.append(
            f"Root proxy DLL(s) detected ({', '.join(existing_proxies)}); hook past any inline prologue patch."
        )

    return {
        "ok": True,
        "game_dir": str(target_dir),
        "selected_exe": selected_rel or primary_pe.get("exe_name") or "",
        "exe_candidates": [p.relative_to(target_dir).as_posix() for p in exe_candidates[:10]],
        "arch": primary_pe.get("arch", "unknown"),
        "is_pe": bool(primary_pe.get("is_pe")),
        "graphics_apis": primary_pe.get("graphics_apis", []),
        "input_apis": primary_pe.get("input_apis", []),
        "imported_dlls": primary_pe.get("imported_dlls", []),
        "import_source": primary_pe.get("import_source", "none"),
        "low_confidence": low_confidence,
        "engine_hints": engine_hints,
        "existing_proxy_dlls": existing_proxies,
        "anticheat_detected": anticheat_detected,
        "anticheat_signals": anticheat_signals,
        "recommended_preset": preset,
        "warnings": warnings,
    }


def _render_profile_toml(
    *,
    name: str,
    tool_prefix: str,
    exe_name: str,
    preset_name: str,
    spec: dict[str, Any],
    logical_width: int,
    logical_height: int,
    port: int,
    decoder: str,
    with_adapter: bool,
    with_crawler: bool,
) -> str:
    env_prefix = tool_prefix.upper()
    adapter_rel = f"adapters/{tool_prefix}_adapter.js" if with_adapter else ""
    crawler_rel = f"crawlers/{tool_prefix}_crawler.py" if with_crawler else ""
    glyph_val = f"${{{env_prefix}_GLYPH_REGISTRY}}" if decoder == "glyph_registry" else ""
    fallback_enc = spec["fallback_encoding"] if decoder == "glyph_registry" else decoder
    cx = logical_width // 2
    cy = int(logical_height * 0.83)

    return f"""# Generated by freefall-qa scaffold (preset: {preset_name}).
# Keep machine-specific paths in environment variables (see env.example).

[target]
name = {_toml_str(name)}
tool_prefix = {_toml_str(tool_prefix)}
exe_name = {_toml_str(exe_name)}
game_dir = {_toml_str(f"${{{env_prefix}_GAME_DIR}}")}
launch_args = []
logical_width = {logical_width}
logical_height = {logical_height}
min_window_width = {spec["min_window_width"]}
min_window_height = {spec["min_window_height"]}
no_activate = true
send_to_bottom = true
stabilize_delay_s = 1.5
target_app_label = {_toml_str(env_prefix)}

[target.env_overrides]

[freefall]
port = {port}
fps = 6.0
jpeg_quality = 75
provider = "fake:demo"
decider = "local"
stale_grace_s = 6.0
stale_mean_diff = 14.0
scratch_dir = {_toml_str(f"${{{env_prefix}_SCRATCH_DIR}}")}
ledger_dir = {_toml_str(f"${{{env_prefix}_LEDGER_DIR}}")}
client_python = {_toml_str(f"${{{env_prefix}_CLIENT_PYTHON}}")}

[capture]
mode = {_toml_str(spec["capture_mode"])}
pw_flag = 2
d3d9_timeout_s = 2.0
skip_flash_std = 6.0

[frida]
enabled = {str(spec["frida_enabled"]).lower()}
cursor_guard = {str(spec["cursor_guard"]).lower()}
popup_guard = {str(spec["popup_guard"]).lower()}
dinput_hook = {str(spec["dinput_hook"]).lower()}
win32_key_hook = {str(spec["win32_key_hook"]).lower()}
d3d9_capture = {str(spec["d3d9_capture"]).lower()}
adapter_script = {_toml_str(adapter_rel)}
popup_suppress_patterns = []
popup_block_patterns = ["debug"]

# Fill project-local RVAs only in your private workspace copy (leave 0 in shared repos).
[frida.extra_config]
render_rva = 0
text_hook_rva = 0
text_hook_post_offset = 6
mouse_state_ptr_rva = 0

[text]
decoder = {_toml_str(decoder)}
glyph_registry_path = {_toml_str(glyph_val)}
fallback_encoding = {_toml_str(fallback_enc)}

[lint]
enabled = true
untranslated_regex = '[\\u3400-\\u4dbf\\u4e00-\\u9fff\\uf900-\\ufaff]'
unknown_code_regex = '<[0-9a-fA-F]{{2,4}}>'
placeholder_regex = '^<[^>]+>$'
max_display_width = 44
max_lines = 6
noise_texts = []
noise_regexes = []

[crawler]
script = {_toml_str(crawler_rel)}
default_advance_cmd = {_toml_str(f"click {cx} {cy} left")}
default_steps = 12
roi_boxes = [[0.09, 0.78, 0.87, 0.94]]
"""


def _render_adapter_js(tool_prefix: str, arch: str, proxy_dlls: list[str]) -> str:
    proxy_note = (
        f"Detected root proxy DLL(s): {', '.join(proxy_dlls)}. Hook past inline prologues (e.g., +6 bytes)."
        if proxy_dlls
        else "No root proxy DLL detected during shallow scan; still verify prologue bytes before hooking."
    )
    return f"""/* Frida adapter skeleton generated by freefall-qa scaffold.
 * Target prefix: {tool_prefix} | Detected arch: {arch}
 * {proxy_note}
 */

(function () {{
    var extra = CONFIG.extra || {{}};
    var RVA_RENDER = Number(extra.render_rva || 0);
    var RVA_TEXT_HOOK = Number(extra.text_hook_rva || 0);
    var TEXT_HOOK_POST_OFFSET = (extra.text_hook_post_offset !== undefined && extra.text_hook_post_offset !== null)
        ? Number(extra.text_hook_post_offset)
        : 6;
    var RVA_MOUSE_STATE_PTR = Number(extra.mouse_state_ptr_rva || 0);

    var ctx = {{
        cachedMousePtr: ptr(0),
        textHookReason: 'not_configured'
    }};
    state.adapterState.{tool_prefix} = ctx;

    function attachRenderHook() {{
        if (!RVA_RENDER || !state.mainBase) return;
        try {{
            Interceptor.attach(state.mainBase.add(RVA_RENDER), {{
                onEnter: function () {{
                    // Populate state.pDevicePtr with the active IDirect3DDevice9* if available.
                }},
                onLeave: function () {{
                    if (typeof triggerPendingFrameCapture === 'function') {{
                        triggerPendingFrameCapture(state.pDevicePtr);
                    }}
                }}
            }});
            // Enable state.hooks.presentBefore only after state.pDevicePtr is populated.
        }} catch (e) {{}}
    }}

    function attachTextHook() {{
        if (state.hooks.textDraw || !RVA_TEXT_HOOK || !state.mainBase) return false;
        var pPost = state.mainBase.add(RVA_TEXT_HOOK + TEXT_HOOK_POST_OFFSET);
        try {{
            Interceptor.attach(pPost, {{
                onEnter: function () {{
                    state.counts.textDraw += 1;
                    try {{
                        // Adjust calling-convention argument extraction for your target binary.
                        var strPtr = this.context.ebp
                            ? this.context.ebp.add(PTR * 2).readPointer()
                            : ptr(0);
                        if (!strPtr.isNull() && strPtr.compare(ptr(0x10000)) > 0) {{
                            var res = readCStringHex(strPtr, 160);
                            if (res && res.len > 0) {{
                                recordTextSample(res.hex, res.len);
                            }}
                        }}
                    }} catch (e) {{}}
                }}
            }});
            state.hooks.textDraw = true;
            ctx.textHookReason = 'attached_post_prologue';
            return true;
        }} catch (e) {{
            ctx.textHookReason = 'attach_err:' + e.message;
            return false;
        }}
    }}

    registerAdapter({{
        name: '{tool_prefix}',
        onInit: function () {{
            attachRenderHook();
            attachTextHook();
        }},
        onMoveMouse: function (_x, _y) {{
            // Synchronize target-specific internal cursor buffers here when RVA_MOUSE_STATE_PTR is set.
            if (!RVA_MOUSE_STATE_PTR) return false;
            return false;
        }},
        onClickMouse: function (_x, _y, _button, _holdMs) {{
            return false;
        }},
        onDiPoll: function () {{}},
        onEnsureTextDraw: function () {{
            return {{ attached: attachTextHook(), reason: ctx.textHookReason }};
        }},
        getExtraStatus: function () {{
            return {{ textHookReason: ctx.textHookReason }};
        }},
        extraRpc: {{}}
    }});
}})();
"""


def _render_crawler_py(tool_prefix: str) -> str:
    cls_name = "".join(part.capitalize() for part in tool_prefix.split("_")) + "Crawler"
    return f'''"""Custom crawler skeleton generated by freefall-qa scaffold."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from freefall_qa.crawler import LinearCrawler
from freefall_qa.profile import load_profile


class {cls_name}(LinearCrawler):
    """Extend LinearCrawler with target-specific navigation or state guards."""

    def run(self) -> dict:
        return super().run()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Run custom crawler for {tool_prefix}.")
    p.add_argument("--profile", default=str(Path(__file__).resolve().parents[1] / "{tool_prefix}.toml"))
    p.add_argument("--steps", type=int, default=None)
    p.add_argument("--label", default="run1")
    p.add_argument("--game-dir", default="")
    p.add_argument("--ledger-dir", default="")
    p.add_argument("--output-dir", default="")
    p.add_argument("--status-file", default="")
    p.add_argument("--advance-cmd", default="")
    args = p.parse_args(argv)

    profile = load_profile(args.profile)
    crawler = {cls_name}(
        profile,
        steps=args.steps,
        label=args.label,
        game_dir=args.game_dir or None,
        ledger_dir=args.ledger_dir or None,
        output_dir=args.output_dir or None,
        status_file=args.status_file or None,
        advance_cmd=args.advance_cmd or None,
    )
    print(json.dumps(crawler.run(), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _render_env_example(tool_prefix: str, decoder: str) -> str:
    ep = tool_prefix.upper()
    lines = [
        f"{ep}_GAME_DIR=",
        f"{ep}_SCRATCH_DIR=",
        f"{ep}_LEDGER_DIR=",
        f"{ep}_CLIENT_PYTHON=",
    ]
    if decoder == "glyph_registry":
        lines.append(f"{ep}_GLYPH_REGISTRY=")
    return "\n".join(lines) + "\n"


def _render_checklist(
    *,
    name: str,
    tool_prefix: str,
    preset_name: str,
    exe_name: str,
    with_adapter: bool,
    with_crawler: bool,
    inspect_report: dict[str, Any] | None,
) -> str:
    arch = inspect_report.get("arch", "unknown") if inspect_report else "unknown"
    engines = ", ".join(inspect_report.get("engine_hints", [])) if inspect_report else "미정찰"
    proxies = ", ".join(inspect_report.get("existing_proxy_dlls", [])) if inspect_report else "없음"
    anticheat = (
        ", ".join(inspect_report.get("anticheat_signals", []))
        if inspect_report and inspect_report.get("anticheat_signals")
        else "없음"
    )
    exe_display = exe_name or "<exe-name>"
    exe_quoted = _toml_str(exe_display)
    adapter_step = (
        f"\n- [ ] `adapters/{tool_prefix}_adapter.js` 작성 후 "
        f"`python -m freefall_qa build-agent {tool_prefix}.toml --out scratch/{tool_prefix}_agent.js` "
        f"및 `node --check scratch/{tool_prefix}_agent.js` 통과"
        if with_adapter
        else ""
    )
    crawler_step = (
        f"\n- [ ] `crawlers/{tool_prefix}_crawler.py`에 화면 전환·종료 조건 구현"
        if with_crawler
        else ""
    )
    return f"""# {name} (`{tool_prefix}`) 온보딩 체크리스트

- 적용 프리셋: `{preset_name}`
- 대상 실행 파일: `{exe_display}`
- 탐지 아키텍처: `{arch}`
- 엔진 힌트: `{engines}`
- 루트 프록시 DLL: `{proxies}`
- 안티치트 시그니처: `{anticheat}`

## 진행 단계

- [ ] `env.example` 값을 로컬 환경변수에 설정합니다(저장소에 개인 경로·비밀정보 커밋 금지).
- [ ] `python -m freefall_qa validate-profile {tool_prefix}.toml` 통과를 확인합니다.
- [ ] 대상 앱을 실행한 뒤 `python -m freefall_qa probe-window --exe {exe_quoted}`으로 `PrintWindow` 플래그(`2`, `1`, `0`) 결과를 확인합니다.{adapter_step}{crawler_step}
- [ ] `python -m freefall_qa mcp-config --profile {tool_prefix}.toml` 출력을 MCP 클라이언트에 등록합니다.
- [ ] `{tool_prefix}_launch_client` -> `{tool_prefix}_watchdog_check` -> `{tool_prefix}_burst_capture` 순서로 첫 스모크를 실행하고 결과를 확인합니다.
"""


def scaffold_target(
    output_dir: Path,
    *,
    name: str,
    tool_prefix: str,
    exe_name: str = "",
    preset: str = "auto",
    logical_width: int = 800,
    logical_height: int = 600,
    port: int = 8768,
    decoder: str = "",
    with_adapter: bool | None = None,
    with_crawler: bool = False,
    inspect_report: dict[str, Any] | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Generate a portable target profile, optional adapter/crawler, env.example, and checklist."""
    if not _TOOL_PREFIX_RE.match(tool_prefix):
        raise ValueError(
            f"ERR_FFQA_SCAFFOLD_INVALID: tool_prefix '{tool_prefix}' must match ^[a-z][a-z0-9_]*$"
        )
    if not name.strip():
        raise ValueError("ERR_FFQA_SCAFFOLD_INVALID: name must not be empty")

    if preset == "auto":
        chosen_preset = (
            str(inspect_report.get("recommended_preset"))
            if inspect_report and inspect_report.get("recommended_preset") in PRESET_SPECS
            else "win32_gui_light"
        )
    else:
        if preset not in PRESET_SPECS:
            raise ValueError(
                f"ERR_FFQA_SCAFFOLD_INVALID: preset '{preset}' must be 'auto' or one of {tuple(PRESET_SPECS)}"
            )
        chosen_preset = preset

    spec = PRESET_SPECS[chosen_preset]
    if inspect_report and inspect_report.get("anticheat_detected") and spec["frida_enabled"]:
        signals = ", ".join(inspect_report.get("anticheat_signals") or []) or "detected"
        raise ValueError(
            f"ERR_FFQA_ANTICHEAT_BLOCKED: cannot use Frida-enabled preset '{chosen_preset}' "
            f"when anti-cheat signals are present ({signals})"
        )

    effective_exe = exe_name.strip() or (
        str(inspect_report.get("selected_exe") or "") if inspect_report else ""
    )
    effective_decoder = decoder.strip().lower() or spec["decoder"]
    use_adapter = bool(spec["with_adapter"] if with_adapter is None else with_adapter)
    if not spec["frida_enabled"]:
        use_adapter = False

    out = Path(output_dir).resolve()
    profile_path = out / f"{tool_prefix}.toml"
    adapter_path = out / "adapters" / f"{tool_prefix}_adapter.js"
    crawler_path = out / "crawlers" / f"{tool_prefix}_crawler.py"
    env_path = out / "env.example"
    checklist_path = out / "ONBOARDING_CHECKLIST.md"

    profile_toml = _render_profile_toml(
        name=name.strip(),
        tool_prefix=tool_prefix,
        exe_name=effective_exe,
        preset_name=chosen_preset,
        spec=spec,
        logical_width=int(logical_width),
        logical_height=int(logical_height),
        port=int(port),
        decoder=effective_decoder,
        with_adapter=use_adapter,
        with_crawler=bool(with_crawler),
    )

    # Validate in memory before touching disk so failed scaffolds leave zero partial files.
    parsed = tomllib.loads(profile_toml)
    profile = profile_from_dict(parsed, source_path=profile_path)
    warnings = list(inspect_report.get("warnings") or []) if inspect_report else []

    planned: list[tuple[Path, str]] = [
        (profile_path, profile_toml),
        (env_path, _render_env_example(tool_prefix, effective_decoder)),
        (
            checklist_path,
            _render_checklist(
                name=name.strip(),
                tool_prefix=tool_prefix,
                preset_name=chosen_preset,
                exe_name=effective_exe,
                with_adapter=use_adapter,
                with_crawler=bool(with_crawler),
                inspect_report=inspect_report,
            ),
        ),
    ]
    if use_adapter:
        arch = str(inspect_report.get("arch", "unknown")) if inspect_report else "unknown"
        proxies = list(inspect_report.get("existing_proxy_dlls", [])) if inspect_report else []
        planned.append((adapter_path, _render_adapter_js(tool_prefix, arch, proxies)))
    if with_crawler:
        planned.append((crawler_path, _render_crawler_py(tool_prefix)))

    if not overwrite:
        conflicts = [str(path) for path, _ in planned if path.exists()]
        if conflicts:
            raise FileExistsError(
                "ERR_FFQA_SCAFFOLD_EXISTS: refusing to overwrite existing file(s): "
                + ", ".join(conflicts)
            )

    written: list[str] = []
    for path, content in planned:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
        written.append(str(path))

    agent_bytes = 0
    if profile.frida.enabled:
        agent_bytes = len(build_frida_agent(profile).encode("utf-8"))

    return {
        "ok": True,
        "output_dir": str(out),
        "preset": chosen_preset,
        "tool_prefix": tool_prefix,
        "profile_path": str(profile_path),
        "files_written": written,
        "frida_agent_bytes": agent_bytes,
        "validation_warnings": warnings,
    }
