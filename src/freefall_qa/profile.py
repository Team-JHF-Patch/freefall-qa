"""Target profile schema, loader (TOML/JSON), and strict validator."""

from __future__ import annotations

import json
import os
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_TOOL_PREFIX_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_ENV_BRACE_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

VALID_CAPTURE_MODES = ("printwindow", "d3d9", "auto")
VALID_TEXT_DECODERS = ("utf8", "cp949", "cp950", "shift_jis", "glyph_registry")

_ALLOWED_ROOT_KEYS = frozenset({"target", "freefall", "capture", "frida", "text", "lint", "crawler"})
_ALLOWED_SECTION_KEYS: dict[str, frozenset[str]] = {
    "target": frozenset(
        {
            "name",
            "tool_prefix",
            "exe_name",
            "game_dir",
            "launch_args",
            "env_overrides",
            "logical_width",
            "logical_height",
            "min_window_width",
            "min_window_height",
            "no_activate",
            "send_to_bottom",
            "stabilize_delay_s",
            "target_app_label",
        }
    ),
    "freefall": frozenset(
        {
            "port",
            "fps",
            "jpeg_quality",
            "provider",
            "decider",
            "stale_grace_s",
            "stale_mean_diff",
            "scratch_dir",
            "ledger_dir",
            "client_python",
        }
    ),
    "capture": frozenset({"mode", "pw_flag", "d3d9_timeout_s", "skip_flash_std"}),
    "frida": frozenset(
        {
            "enabled",
            "cursor_guard",
            "popup_guard",
            "dinput_hook",
            "win32_key_hook",
            "d3d9_capture",
            "adapter_script",
            "popup_suppress_patterns",
            "popup_block_patterns",
            "extra_config",
        }
    ),
    "text": frozenset({"decoder", "glyph_registry_path", "fallback_encoding"}),
    "lint": frozenset(
        {
            "enabled",
            "untranslated_regex",
            "unknown_code_regex",
            "placeholder_regex",
            "max_display_width",
            "max_lines",
            "noise_texts",
            "noise_regexes",
        }
    ),
    "crawler": frozenset({"script", "default_advance_cmd", "default_steps", "roi_boxes"}),
}


def _expand_env_with_status(value: str) -> tuple[str, bool]:
    """Expand ${VAR} and OS env vars, reporting whether any ${VAR} placeholder was undefined."""
    if not value:
        return "", False
    missing = False

    def _repl(match: re.Match[str]) -> str:
        nonlocal missing
        name = match.group(1)
        if name not in os.environ:
            missing = True
            return ""
        return os.environ[name]

    expanded = _ENV_BRACE_RE.sub(_repl, value)
    return os.path.expandvars(expanded), missing


def _expand_env(value: str) -> str:
    """Expand ${VAR} and OS environment variables; leave undefined ${VAR} empty."""
    expanded, _ = _expand_env_with_status(value)
    return expanded


def _expand_env_obj(obj: Any) -> Any:
    if isinstance(obj, str):
        return _expand_env(obj)
    if isinstance(obj, list):
        return [_expand_env_obj(item) for item in obj]
    if isinstance(obj, dict):
        return {k: _expand_env_obj(v) for k, v in obj.items()}
    return obj


def _as_bool(raw: Any, field_name: str, default: bool) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    raise ValueError(
        f"ERR_FFQA_PROFILE_INVALID: {field_name} must be a boolean, got {type(raw).__name__} ({raw!r})"
    )


def _check_known_keys(section_name: str, raw: dict[str, Any], allowed: frozenset[str]) -> None:
    unknown = sorted(set(raw.keys()) - allowed)
    if unknown:
        raise ValueError(
            f"ERR_FFQA_PROFILE_INVALID: unknown key(s) in [{section_name}]: {', '.join(unknown)}"
        )


def _get_section_dict(data: dict[str, Any], name: str) -> dict[str, Any]:
    raw = data.get(name)
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"ERR_FFQA_PROFILE_INVALID: [{name}] must be a mapping")
    _check_known_keys(name, raw, _ALLOWED_SECTION_KEYS[name])
    return raw


@dataclass(frozen=True)
class TargetConfig:
    name: str
    tool_prefix: str = "qa"
    exe_name: str = ""
    game_dir: str = ""
    launch_args: tuple[str, ...] = ()
    env_overrides: dict[str, str] = field(default_factory=dict)
    logical_width: int = 800
    logical_height: int = 600
    min_window_width: int = 320
    min_window_height: int = 240
    no_activate: bool = True
    send_to_bottom: bool = True
    stabilize_delay_s: float = 1.5
    target_app_label: str = ""


@dataclass(frozen=True)
class FreefallConfig:
    port: int = 8767
    fps: float = 6.0
    jpeg_quality: int = 75
    provider: str = "fake:demo"
    decider: str = "local"
    stale_grace_s: float = 6.0
    stale_mean_diff: float = 14.0
    scratch_dir: str = ""
    ledger_dir: str = ""
    client_python: str = ""


@dataclass(frozen=True)
class CaptureConfig:
    mode: str = "auto"
    pw_flag: int = 2
    d3d9_timeout_s: float = 2.0
    skip_flash_std: float = 6.0


@dataclass(frozen=True)
class FridaConfig:
    # Default closed so omitted [frida] sections never silently inject instrumentation.
    enabled: bool = False
    cursor_guard: bool = True
    popup_guard: bool = True
    dinput_hook: bool = True
    win32_key_hook: bool = True
    d3d9_capture: bool = True
    adapter_script: str = ""
    popup_suppress_patterns: tuple[str, ...] = ()
    popup_block_patterns: tuple[str, ...] = ("debug",)
    extra_config: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TextConfig:
    decoder: str = "cp949"
    glyph_registry_path: str = ""
    fallback_encoding: str = "cp950"


@dataclass(frozen=True)
class LintConfig:
    enabled: bool = True
    untranslated_regex: str = r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]"
    unknown_code_regex: str = r"<[0-9a-fA-F]{2,4}>"
    placeholder_regex: str = r"^<[^>]{1,24}>$"
    max_display_width: int = 44
    max_lines: int = 6
    noise_texts: tuple[str, ...] = ()
    noise_regexes: tuple[str, ...] = ()


@dataclass(frozen=True)
class CrawlerConfig:
    script: str = ""
    default_advance_cmd: str = "click 400 500 left"
    default_steps: int = 12
    roi_boxes: tuple[tuple[float, float, float, float], ...] = ((0.09, 0.78, 0.87, 0.94),)


@dataclass(frozen=True)
class TargetProfile:
    target: TargetConfig
    freefall: FreefallConfig = field(default_factory=FreefallConfig)
    capture: CaptureConfig = field(default_factory=CaptureConfig)
    frida: FridaConfig = field(default_factory=FridaConfig)
    text: TextConfig = field(default_factory=TextConfig)
    lint: LintConfig = field(default_factory=LintConfig)
    crawler: CrawlerConfig = field(default_factory=CrawlerConfig)
    source_path: Path | None = None

    def _base_dir(self) -> Path:
        if self.source_path is not None:
            return self.source_path.resolve().parent
        return Path.cwd()

    def _resolve_optional_path(self, raw: str) -> Path | None:
        expanded, missing = _expand_env_with_status(str(raw or ""))
        if missing:
            # Never let "${UNSET_VAR}/sub" collapse into "/sub" and escape to drive root.
            return None
        text = expanded.strip()
        if not text:
            return None
        p = Path(text)
        return p if p.is_absolute() else (self._base_dir() / p).resolve()

    def resolved_scratch_dir(self) -> Path:
        p = self._resolve_optional_path(self.freefall.scratch_dir)
        if p is not None:
            return p
        return (self._base_dir() / "scratch" / self.target.tool_prefix).resolve()

    def resolved_ledger_dir(self) -> Path:
        p = self._resolve_optional_path(self.freefall.ledger_dir)
        if p is not None:
            return p
        return (self.resolved_scratch_dir() / "ledger").resolve()

    def resolved_adapter_path(self) -> Path | None:
        return self._resolve_optional_path(self.frida.adapter_script)

    def resolved_glyph_registry_path(self) -> Path | None:
        return self._resolve_optional_path(self.text.glyph_registry_path)

    def resolved_crawler_script(self) -> Path | None:
        return self._resolve_optional_path(self.crawler.script)

    def resolved_client_python(self) -> str:
        expanded, missing = _expand_env_with_status(str(self.freefall.client_python or ""))
        if missing:
            return sys.executable
        raw = expanded.strip()
        return raw if raw else sys.executable

    def resolved_game_dir(self) -> Path | None:
        return self._resolve_optional_path(self.target.game_dir)

    @property
    def logical_size(self) -> tuple[int, int]:
        return (self.target.logical_width, self.target.logical_height)


def default_generic_profile() -> TargetProfile:
    """Return a safe starter profile for an arbitrary Win32 window."""
    return TargetProfile(
        target=TargetConfig(name="Generic Win32 App", tool_prefix="qa"),
        freefall=FreefallConfig(),
        capture=CaptureConfig(),
        frida=FridaConfig(enabled=False),
        text=TextConfig(),
        lint=LintConfig(),
        crawler=CrawlerConfig(),
    )


def _as_str_tuple(raw: Any, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    if raw is None:
        return default
    if isinstance(raw, (list, tuple)):
        return tuple(str(item) for item in raw)
    return (str(raw),)


def _as_roi_boxes(
    raw: Any,
    default: tuple[tuple[float, float, float, float], ...],
) -> tuple[tuple[float, float, float, float], ...]:
    if raw is None:
        return default
    if not isinstance(raw, (list, tuple)):
        raise ValueError("ERR_FFQA_PROFILE_INVALID: crawler.roi_boxes must be a list of 4-tuples")
    boxes: list[tuple[float, float, float, float]] = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) != 4:
            raise ValueError("ERR_FFQA_PROFILE_INVALID: each roi_box must have exactly 4 floats")
        boxes.append((float(item[0]), float(item[1]), float(item[2]), float(item[3])))
    return tuple(boxes)


def profile_from_dict(data: dict[str, Any], source_path: Path | None = None) -> TargetProfile:
    """Construct and validate a TargetProfile from a decoded TOML/JSON mapping."""
    if not isinstance(data, dict):
        raise ValueError("ERR_FFQA_PROFILE_INVALID: root document must be a mapping")
    unknown_root = sorted(set(data.keys()) - _ALLOWED_ROOT_KEYS)
    if unknown_root:
        raise ValueError(f"ERR_FFQA_PROFILE_INVALID: unknown root section(s): {', '.join(unknown_root)}")

    t_raw = _get_section_dict(data, "target")
    f_raw = _get_section_dict(data, "freefall")
    c_raw = _get_section_dict(data, "capture")
    fr_raw = _get_section_dict(data, "frida")
    tx_raw = _get_section_dict(data, "text")
    l_raw = _get_section_dict(data, "lint")
    cr_raw = _get_section_dict(data, "crawler")

    target_name = _expand_env(str(t_raw.get("name") or "")).strip()
    if not target_name:
        raise ValueError("ERR_FFQA_PROFILE_INVALID: target.name is required")

    env_raw = t_raw.get("env_overrides") or {}
    if not isinstance(env_raw, dict):
        raise ValueError("ERR_FFQA_PROFILE_INVALID: target.env_overrides must be a mapping")
    extra_raw = fr_raw.get("extra_config") or {}
    if not isinstance(extra_raw, dict):
        raise ValueError("ERR_FFQA_PROFILE_INVALID: frida.extra_config must be a mapping")

    def _keep_raw_or_expand_path(val: Any) -> str:
        raw_s = str(val or "").strip()
        if not raw_s:
            return ""
        expanded, missing = _expand_env_with_status(raw_s)
        return raw_s if missing else expanded.strip()

    target = TargetConfig(
        name=target_name,
        tool_prefix=str(t_raw.get("tool_prefix", "qa")).strip(),
        exe_name=_expand_env(str(t_raw.get("exe_name", ""))).strip(),
        game_dir=_keep_raw_or_expand_path(t_raw.get("game_dir", "")),
        launch_args=tuple(_expand_env(str(a)) for a in (t_raw.get("launch_args") or ())),
        env_overrides={str(k): _expand_env(str(v)) for k, v in env_raw.items()},
        logical_width=int(t_raw.get("logical_width", 800)),
        logical_height=int(t_raw.get("logical_height", 600)),
        min_window_width=int(t_raw.get("min_window_width", 320)),
        min_window_height=int(t_raw.get("min_window_height", 240)),
        no_activate=_as_bool(t_raw.get("no_activate"), "target.no_activate", True),
        send_to_bottom=_as_bool(t_raw.get("send_to_bottom"), "target.send_to_bottom", True),
        stabilize_delay_s=float(t_raw.get("stabilize_delay_s", 1.5)),
        target_app_label=_expand_env(str(t_raw.get("target_app_label", ""))).strip(),
    )

    ff = FreefallConfig(
        port=int(f_raw.get("port", 8767)),
        fps=float(f_raw.get("fps", 6.0)),
        jpeg_quality=int(f_raw.get("jpeg_quality", 75)),
        provider=_expand_env(str(f_raw.get("provider", "fake:demo"))).strip() or "fake:demo",
        decider=_expand_env(str(f_raw.get("decider", "local"))).strip() or "local",
        stale_grace_s=float(f_raw.get("stale_grace_s", 6.0)),
        stale_mean_diff=float(f_raw.get("stale_mean_diff", 14.0)),
        scratch_dir=_keep_raw_or_expand_path(f_raw.get("scratch_dir", "")),
        ledger_dir=_keep_raw_or_expand_path(f_raw.get("ledger_dir", "")),
        client_python=_keep_raw_or_expand_path(f_raw.get("client_python", "")),
    )

    cap = CaptureConfig(
        mode=str(c_raw.get("mode", "auto")).strip().lower(),
        pw_flag=int(c_raw.get("pw_flag", 2)),
        d3d9_timeout_s=float(c_raw.get("d3d9_timeout_s", 2.0)),
        skip_flash_std=float(c_raw.get("skip_flash_std", 6.0)),
    )

    frida_cfg = FridaConfig(
        enabled=_as_bool(fr_raw.get("enabled"), "frida.enabled", False),
        cursor_guard=_as_bool(fr_raw.get("cursor_guard"), "frida.cursor_guard", True),
        popup_guard=_as_bool(fr_raw.get("popup_guard"), "frida.popup_guard", True),
        dinput_hook=_as_bool(fr_raw.get("dinput_hook"), "frida.dinput_hook", True),
        win32_key_hook=_as_bool(fr_raw.get("win32_key_hook"), "frida.win32_key_hook", True),
        d3d9_capture=_as_bool(fr_raw.get("d3d9_capture"), "frida.d3d9_capture", True),
        adapter_script=_keep_raw_or_expand_path(fr_raw.get("adapter_script", "")),
        popup_suppress_patterns=_as_str_tuple(fr_raw.get("popup_suppress_patterns"), ()),
        popup_block_patterns=_as_str_tuple(fr_raw.get("popup_block_patterns"), ("debug",)),
        extra_config=_expand_env_obj(dict(extra_raw)),
    )

    text_cfg = TextConfig(
        decoder=str(tx_raw.get("decoder", "cp949")).strip().lower(),
        glyph_registry_path=_keep_raw_or_expand_path(tx_raw.get("glyph_registry_path", "")),
        fallback_encoding=str(tx_raw.get("fallback_encoding", "cp950")).strip().lower() or "cp950",
    )

    lint_cfg = LintConfig(
        enabled=_as_bool(l_raw.get("enabled"), "lint.enabled", True),
        untranslated_regex=str(
            l_raw.get("untranslated_regex", r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
        ),
        unknown_code_regex=str(l_raw.get("unknown_code_regex", r"<[0-9a-fA-F]{2,4}>")),
        placeholder_regex=str(l_raw.get("placeholder_regex", r"^<[^>]{1,24}>$")),
        max_display_width=int(l_raw.get("max_display_width", 44)),
        max_lines=int(l_raw.get("max_lines", 6)),
        noise_texts=_as_str_tuple(l_raw.get("noise_texts"), ()),
        noise_regexes=_as_str_tuple(l_raw.get("noise_regexes"), ()),
    )

    crawler_cfg = CrawlerConfig(
        script=_keep_raw_or_expand_path(cr_raw.get("script", "")),
        default_advance_cmd=str(cr_raw.get("default_advance_cmd", "click 400 500 left")).strip(),
        default_steps=int(cr_raw.get("default_steps", 12)),
        roi_boxes=_as_roi_boxes(cr_raw.get("roi_boxes"), ((0.09, 0.78, 0.87, 0.94),)),
    )

    profile = TargetProfile(
        target=target,
        freefall=ff,
        capture=cap,
        frida=frida_cfg,
        text=text_cfg,
        lint=lint_cfg,
        crawler=crawler_cfg,
        source_path=source_path.resolve() if source_path is not None else None,
    )
    validate_profile(profile)
    return profile


def load_profile(path: str | Path) -> TargetProfile:
    """Load and validate a .toml or .json TargetProfile."""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"ERR_FFQA_PROFILE_NOT_FOUND: {p}")
    suffix = p.suffix.lower()
    if suffix == ".toml":
        with p.open("rb") as fh:
            data = tomllib.load(fh)
    elif suffix == ".json":
        data = json.loads(p.read_text(encoding="utf-8"))
    else:
        raise ValueError(f"ERR_FFQA_PROFILE_INVALID: unsupported extension '{suffix}' (use .toml or .json)")
    return profile_from_dict(data, source_path=p)


def validate_profile(profile: TargetProfile) -> list[str]:
    """Validate a TargetProfile. Raise ValueError on fatal errors; return non-fatal warnings."""
    errors: list[str] = []
    warnings: list[str] = []

    if not profile.target.name.strip():
        errors.append("target.name must not be empty")
    if not _TOOL_PREFIX_RE.match(profile.target.tool_prefix):
        errors.append(
            f"target.tool_prefix '{profile.target.tool_prefix}' must match ^[a-z][a-z0-9_]*$"
        )
    if profile.target.logical_width <= 0 or profile.target.logical_height <= 0:
        errors.append("target.logical_width and target.logical_height must be > 0")
    if profile.target.min_window_width <= 0 or profile.target.min_window_height <= 0:
        errors.append("target.min_window_width and target.min_window_height must be > 0")
    if profile.target.stabilize_delay_s < 0:
        errors.append("target.stabilize_delay_s must be >= 0")

    if not (1024 <= profile.freefall.port <= 65535):
        errors.append(f"freefall.port {profile.freefall.port} must be in 1024..65535")
    if profile.freefall.fps <= 0:
        errors.append("freefall.fps must be > 0")
    if not (1 <= profile.freefall.jpeg_quality <= 100):
        errors.append("freefall.jpeg_quality must be in 1..100")
    if profile.freefall.stale_grace_s < 0:
        errors.append("freefall.stale_grace_s must be >= 0")
    if profile.freefall.stale_mean_diff < 0:
        errors.append("freefall.stale_mean_diff must be >= 0")

    if profile.capture.mode not in VALID_CAPTURE_MODES:
        errors.append(f"capture.mode '{profile.capture.mode}' must be one of {VALID_CAPTURE_MODES}")
    if profile.capture.d3d9_timeout_s <= 0:
        errors.append("capture.d3d9_timeout_s must be > 0")

    if profile.text.decoder not in VALID_TEXT_DECODERS:
        errors.append(f"text.decoder '{profile.text.decoder}' must be one of {VALID_TEXT_DECODERS}")

    if profile.lint.max_display_width <= 0:
        errors.append("lint.max_display_width must be > 0")
    if profile.lint.max_lines <= 0:
        errors.append("lint.max_lines must be > 0")

    for label, pattern in (
        ("lint.untranslated_regex", profile.lint.untranslated_regex),
        ("lint.unknown_code_regex", profile.lint.unknown_code_regex),
        ("lint.placeholder_regex", profile.lint.placeholder_regex),
    ):
        if pattern:
            try:
                re.compile(pattern)
            except re.error as exc:
                errors.append(f"{label} invalid regex: {exc}")

    for idx, pattern in enumerate(profile.lint.noise_regexes):
        try:
            re.compile(pattern)
        except re.error as exc:
            errors.append(f"lint.noise_regexes[{idx}] invalid regex: {exc}")

    for idx, box in enumerate(profile.crawler.roi_boxes):
        x0, y0, x1, y1 = box
        if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
            errors.append(
                f"crawler.roi_boxes[{idx}] {box} must satisfy 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1"
            )

    if errors:
        raise ValueError("ERR_FFQA_PROFILE_INVALID: " + "; ".join(errors))

    # Non-fatal environment / portability warnings
    if not profile.target.exe_name:
        warnings.append("target.exe_name is empty (process discovery requires explicit override)")
    if not profile.target.game_dir:
        warnings.append("target.game_dir is empty (pass game_dir at launch or set env var)")
    adapter_path = profile.resolved_adapter_path()
    if profile.frida.adapter_script and adapter_path is not None and not adapter_path.is_file():
        warnings.append(f"frida.adapter_script not found: {adapter_path}")
    glyph_path = profile.resolved_glyph_registry_path()
    if profile.text.decoder == "glyph_registry":
        if glyph_path is None:
            warnings.append("text.glyph_registry_path is empty for glyph_registry decoder")
        elif not glyph_path.is_file():
            warnings.append(f"text.glyph_registry_path not found: {glyph_path}")

    return warnings
