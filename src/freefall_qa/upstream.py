"""Upstream Freefall dependency pin, compatibility checks, diagnostics, and venv bootstrap."""

from __future__ import annotations

import importlib
import importlib.metadata
import inspect
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .profile import load_profile
from .win32 import SECRET_ENV_NAMES, SECRET_ENV_SUFFIXES

DEFAULT_FREEFALL_QA_REPO = "git+https://github.com/Team-JHF-Patch/jhf-freefall-qa.git"
UPSTREAM_FREEFALL_REPO = "https://github.com/walidboulanouar/freefall.git"
UPSTREAM_FREEFALL_TAG = "v0.3.1"
UPSTREAM_FREEFALL_COMMIT = "88520b21c6afdb85ad616d3486ca6cf988a40eeb"

_URL_CRED_RE = re.compile(r"(://)([^/@\s]+)@")


def _redact_text(text: str) -> str:
    return _URL_CRED_RE.sub(r"\1<redacted>@", str(text))


def upstream_freefall_spec(ref: str | None = None) -> str:
    """Return the PEP 508 git dependency string for upstream Freefall."""
    target_ref = str(ref or UPSTREAM_FREEFALL_COMMIT).strip()
    if not target_ref:
        target_ref = UPSTREAM_FREEFALL_COMMIT
    return f"freefall @ git+{UPSTREAM_FREEFALL_REPO}@{target_ref}"


def _check_symbol(label: str, fn) -> tuple[str, dict[str, Any]]:
    try:
        detail = fn()
        return label, {"ok": True, "detail": str(detail)}
    except Exception as exc:
        return label, {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}


def check_upstream_compat() -> dict[str, Any]:
    """Verify that installed upstream `freefall` satisfies the symbols used by freefall-qa."""
    try:
        installed_version: str | None = importlib.metadata.version("freefall")
    except importlib.metadata.PackageNotFoundError:
        installed_version = None

    def _chk_cli_main() -> str:
        mod = importlib.import_module("freefall.cli")
        main_fn = getattr(mod, "main")
        if not callable(main_fn):
            raise TypeError("freefall.cli.main is not callable")
        return f"callable ({getattr(mod, '__file__', 'unknown')})"

    def _chk_mcp_bridge() -> str:
        mod = importlib.import_module("freefall.mcp")
        bridge_cls = getattr(mod, "Bridge")
        if not inspect.isclass(bridge_cls) or not callable(getattr(bridge_cls, "call", None)):
            raise TypeError("freefall.mcp.Bridge.call is missing or not callable")
        return "class with callable call()"

    def _chk_mcp_build() -> str:
        mod = importlib.import_module("freefall.mcp")
        build_fn = getattr(mod, "build")
        if not callable(build_fn):
            raise TypeError("freefall.mcp.build is not callable")
        sig = inspect.signature(build_fn)
        if "bridge" not in sig.parameters:
            raise TypeError("freefall.mcp.build missing 'bridge' parameter")
        return f"signature={sig}"

    def _chk_openai_headers() -> str:
        mod = importlib.import_module("freefall.providers.openai_compatible")
        cls = getattr(mod, "OpenAICompatibleProvider")
        if not inspect.isclass(cls) or not hasattr(cls, "headers"):
            raise TypeError("OpenAICompatibleProvider.headers missing")
        return "class with headers attribute"

    def _chk_dispatch_contract() -> str:
        mod = importlib.import_module("freefall.server.dispatch")
        required = ("stale", "target", "ELEMENT_REF_VERBS", "READS_ITS_FRAME")
        absent = [name for name in required if not hasattr(mod, name)]
        if absent:
            raise AttributeError(f"missing attributes: {absent}")
        if not callable(mod.stale) or not callable(mod.target):
            raise TypeError("dispatch.stale/target must be callable")
        return "stale, target, ELEMENT_REF_VERBS, READS_ITS_FRAME present"

    checks: dict[str, dict[str, Any]] = {}
    for name, fn in (
        ("freefall.cli:main", _chk_cli_main),
        ("freefall.mcp:Bridge", _chk_mcp_bridge),
        ("freefall.mcp:build", _chk_mcp_build),
        ("freefall.providers.openai_compatible:OpenAICompatibleProvider", _chk_openai_headers),
        ("freefall.server.dispatch", _chk_dispatch_contract),
    ):
        k, v = _check_symbol(name, fn)
        checks[k] = v

    missing = [k for k, v in checks.items() if not v["ok"]]
    return {
        "ok": len(missing) == 0,
        "version": installed_version,
        "expected_tag": UPSTREAM_FREEFALL_TAG,
        "expected_commit": UPSTREAM_FREEFALL_COMMIT,
        "checks": checks,
        "missing": missing,
    }


def assert_upstream_compat() -> dict[str, Any]:
    """Raise RuntimeError with ERR_FFQA_UPSTREAM_COMPAT if upstream contracts fail."""
    report = check_upstream_compat()
    if not report["ok"]:
        raise RuntimeError(
            "ERR_FFQA_UPSTREAM_COMPAT: missing or incompatible symbols: "
            + ", ".join(report["missing"])
        )
    return report


def _probe_module(mod_name: str, dist_name: str | None = None) -> dict[str, Any]:
    try:
        mod = importlib.import_module(mod_name)
        ver: str | None = None
        if dist_name:
            try:
                ver = importlib.metadata.version(dist_name)
            except importlib.metadata.PackageNotFoundError:
                ver = getattr(mod, "__version__", None)
        else:
            ver = getattr(mod, "__version__", None)
        return {"ok": True, "version": ver, "file": getattr(mod, "__file__", None)}
    except Exception as exc:
        return {"ok": False, "version": None, "error": f"{type(exc).__name__}: {exc}"}


def run_doctor() -> dict[str, Any]:
    """Inspect single-runtime readiness, upstream Freefall compatibility, and packages."""
    upstream = check_upstream_compat()
    packages: dict[str, dict[str, Any]] = {
        "frida": _probe_module("frida", "frida"),
        "mcp": _probe_module("mcp", "mcp"),
        "PIL": _probe_module("PIL", "pillow"),
        "websockets": _probe_module("websockets", "websockets"),
    }
    if os.name == "nt":
        win32_gui = _probe_module("win32gui", "pywin32")
        win32_ui = _probe_module("win32ui", "pywin32")
        packages["pywin32"] = {
            "ok": bool(win32_gui["ok"] and win32_ui["ok"]),
            "version": win32_gui.get("version") or win32_ui.get("version"),
            "win32gui": win32_gui["ok"],
            "win32ui": win32_ui["ok"],
        }
    else:
        packages["pywin32"] = {"ok": True, "skipped": True, "reason": "non-windows"}

    node_path = shutil.which("node")
    uv_path = shutil.which("uv")
    git_path = shutil.which("git")
    optional = {
        "node": {"ok": bool(node_path), "path": node_path},
        "uv": {"ok": bool(uv_path), "path": uv_path},
        "git": {"ok": bool(git_path), "path": git_path},
    }

    all_pkgs_ok = all(bool(v.get("ok")) for v in packages.values())
    single_ready = bool(upstream["ok"] and all_pkgs_ok)
    return {
        "ok": single_ready,
        "single_runtime_ready": single_ready,
        "python": {
            "executable": sys.executable,
            "version": platform.python_version(),
            "platform": sys.platform,
        },
        "upstream": upstream,
        "packages": packages,
        "optional": optional,
    }


def _venv_python(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _is_local_repo(source: str | Path) -> bool:
    s = str(source).strip()
    if s.startswith(("git+", "http://", "https://", "ssh://")):
        return False
    return Path(s).is_dir()


def bootstrap_venv(
    venv_dir: Path,
    *,
    repo_source: str | Path,
    python_exe: str | None = None,
    freefall_ref: str | None = None,
    with_dev: bool = False,
) -> dict[str, Any]:
    """Create or update a unified venv installing freefall-qa, upstream freefall, and runtime deps."""
    target_venv = Path(venv_dir).resolve()
    uv_exe = shutil.which("uv")
    base_python = python_exe or sys.executable

    if _is_local_repo(repo_source):
        src_path = Path(repo_source).resolve()
        pkg_args = ["-e", f"{src_path}[dev]" if with_dev else str(src_path)]
    else:
        url = str(repo_source).strip()
        spec_prefix = "freefall-qa[dev]" if with_dev else "freefall-qa"
        pkg_args = [f"{spec_prefix} @ {url}"]

    install_steps: list[list[str]] = []
    if uv_exe:
        create_cmd = [uv_exe, "venv", "--allow-existing", str(target_venv), "--python", base_python]
        install_steps.append(create_cmd)
        py_bin = _venv_python(target_venv)
        install_steps.append([uv_exe, "pip", "install", "--python", str(py_bin), *pkg_args])
        if freefall_ref is not None:
            install_steps.append(
                [uv_exe, "pip", "install", "--python", str(py_bin), upstream_freefall_spec(freefall_ref)]
            )
    else:
        create_cmd = [base_python, "-m", "venv", str(target_venv)]
        install_steps.append(create_cmd)
        py_bin = _venv_python(target_venv)
        install_steps.append([str(py_bin), "-m", "pip", "install", "--upgrade", "pip"])
        install_steps.append([str(py_bin), "-m", "pip", "install", *pkg_args])
        if freefall_ref is not None:
            install_steps.append(
                [str(py_bin), "-m", "pip", "install", upstream_freefall_spec(freefall_ref)]
            )

    for cmd in install_steps:
        proc = subprocess.run(cmd, check=False, capture_output=True, text=True)
        if proc.returncode != 0:
            safe_cmd = [_redact_text(part) for part in cmd]
            raise RuntimeError(
                f"ERR_FFQA_BOOTSTRAP_FAILED: cmd={safe_cmd!r} rc={proc.returncode}\n"
                f"stdout={_redact_text(proc.stdout[-1500:])}\nstderr={_redact_text(proc.stderr[-1500:])}"
            )

    doc_proc = subprocess.run(
        [str(py_bin), "-m", "freefall_qa", "doctor"],
        check=False,
        capture_output=True,
        text=True,
    )
    doctor_report: dict[str, Any]
    try:
        doctor_report = json.loads(doc_proc.stdout)
    except json.JSONDecodeError:
        doctor_report = {
            "ok": False,
            "returncode": doc_proc.returncode,
            "stdout": _redact_text(doc_proc.stdout[-1000:]),
            "stderr": _redact_text(doc_proc.stderr[-1000:]),
        }

    return {
        "ok": doc_proc.returncode == 0 and bool(doctor_report.get("ok")),
        "installer": "uv" if uv_exe else "pip",
        "venv_dir": str(target_venv),
        "venv_python": str(py_bin),
        "upstream_spec": _redact_text(upstream_freefall_spec(freefall_ref)),
        "doctor": doctor_report,
    }


_ENV_REF_RE = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}")


def _is_secret_env_name(key: str) -> bool:
    upper = key.upper()
    return upper in SECRET_ENV_NAMES or upper.endswith(SECRET_ENV_SUFFIXES)


def generate_mcp_config(
    profile_path: Path,
    *,
    python_exe: str | Path | None = None,
    server_name: str | None = None,
    env_values: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Generate a portable MCP server registration snippet for a validated target profile."""
    resolved_profile = Path(profile_path).resolve()
    profile = load_profile(resolved_profile)
    prefix = profile.target.tool_prefix
    name = (server_name or f"{prefix}_freefall").strip()
    cmd_python = str(Path(python_exe).resolve()) if python_exe else sys.executable

    raw_text = resolved_profile.read_text(encoding="utf-8")
    env_hints: dict[str, str] = {}
    for token in _extract_env_placeholders(raw_text):
        # Optional client_python defaults to the MCP server interpreter when left empty.
        env_hints[token] = "" if token.upper().endswith("_CLIENT_PYTHON") else f"<set {token}>"

    if env_values:
        for raw_key, raw_val in env_values.items():
            key = str(raw_key).strip()
            if not key or any(ch.isspace() for ch in key):
                raise ValueError(f"ERR_FFQA_MCP_INVALID_ENV_KEY: {raw_key!r}")
            val = str(raw_val)
            if _is_secret_env_name(key) and val.strip() and not _ENV_REF_RE.fullmatch(val.strip()):
                raise ValueError(
                    f"ERR_FFQA_MCP_SECRET_LITERAL: refusing plaintext secret env '{key}'; "
                    f"pass '${{{key}}}' reference instead"
                )
            env_hints[key] = val

    server_entry = {
        "command": cmd_python,
        "args": ["-m", "freefall_qa", "mcp", "--profile", str(resolved_profile)],
        "env": env_hints,
    }
    return {
        "server_name": name,
        "tool_prefix": prefix,
        "port": profile.freefall.port,
        "mcpServers": {name: server_entry},
    }


def format_mcp_registration(
    cfg: Mapping[str, Any],
    fmt: str = "json",
    *,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Format a generated MCP config payload for json, t3, claude, or codex registration."""
    fmt_norm = str(fmt or "json").strip().lower()
    if fmt_norm not in ("json", "t3", "claude", "codex"):
        raise ValueError(f"ERR_FFQA_MCP_UNSUPPORTED_FORMAT: {fmt!r}")
    if fmt_norm == "json":
        return dict(cfg)

    name = str(cfg["server_name"])
    entry = cfg["mcpServers"][name]
    command = str(entry["command"])
    args = [str(a) for a in entry["args"]]
    env_map = {str(k): str(v) for k, v in (entry.get("env") or {}).items()}

    if fmt_norm == "t3":
        args_obj: dict[str, Any] = {
            "name": name,
            "server": {
                "enabled": True,
                "command": command,
                "args": list(args),
                "env": dict(env_map),
            },
        }
        remove_obj: dict[str, Any] = {"name": name, "server": None}
        if project_id:
            args_obj["projectId"] = str(project_id)
            remove_obj["projectId"] = str(project_id)
        return {
            "format": "t3",
            "tool": "t3_mcp_server_update",
            "server_name": name,
            "tool_prefix": cfg["tool_prefix"],
            "port": cfg["port"],
            "arguments": args_obj,
            "remove_arguments": remove_obj,
        }

    if fmt_norm == "claude":
        argv = ["claude", "mcp", "add", "--scope", "local", name]
        for k, v in env_map.items():
            argv.extend(["-e", f"{k}={v}"])
        argv.extend(["--", command, *args])
        return {
            "format": "claude",
            "server_name": name,
            "tool_prefix": cfg["tool_prefix"],
            "port": cfg["port"],
            "argv": argv,
            "remove_argv": ["claude", "mcp", "remove", "--scope", "local", name],
        }

    argv = ["codex", "mcp", "add", name]
    for k, v in env_map.items():
        argv.extend(["--env", f"{k}={v}"])
    argv.extend(["--", command, *args])
    return {
        "format": "codex",
        "server_name": name,
        "tool_prefix": cfg["tool_prefix"],
        "port": cfg["port"],
        "argv": argv,
        "remove_argv": ["codex", "mcp", "remove", name],
    }


def _extract_env_placeholders(text: str) -> list[str]:
    seen: list[str] = []
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        for match in re.finditer(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", line):
            var = match.group(1)
            if var not in seen:
                seen.append(var)
    return seen
