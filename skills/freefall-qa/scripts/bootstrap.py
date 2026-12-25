"""Standalone stdlib bootstrap script shipped inside skills/freefall-qa.

Creates or updates a single isolated virtual environment containing freefall-qa,
pinned upstream walidboulanouar/freefall, Frida, MCP, Pillow, WebSockets, and
pywin32 (on Windows), then runs `freefall_qa doctor` to confirm compatibility.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_FREEFALL_QA_REPO = "git+https://github.com/Team-JHF-Patch/jhf-freefall-qa.git"
UPSTREAM_FREEFALL_REPO = "https://github.com/walidboulanouar/freefall.git"
UPSTREAM_FREEFALL_TAG = "v0.3.1"
UPSTREAM_FREEFALL_COMMIT = "88520b21c6afdb85ad616d3486ca6cf988a40eeb"

_URL_CRED_RE = re.compile(r"(://)([^/@\s]+)@")


def _redact_text(text: str) -> str:
    return _URL_CRED_RE.sub(r"\1<redacted>@", str(text))


def upstream_freefall_spec(ref: str | None = None) -> str:
    target_ref = str(ref or UPSTREAM_FREEFALL_COMMIT).strip() or UPSTREAM_FREEFALL_COMMIT
    return f"freefall @ git+{UPSTREAM_FREEFALL_REPO}@{target_ref}"


def _venv_python(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _looks_like_freefall_qa_repo(path: Path) -> bool:
    pyproject = path / "pyproject.toml"
    if not pyproject.is_file():
        return False
    try:
        text = pyproject.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return 'name = "freefall-qa"' in text


def _resolve_repo_source(explicit: str, ref: str | None = None) -> str:
    if explicit.strip():
        return explicit.strip()
    env_repo = os.environ.get("FREEFALL_QA_REPO", "").strip()
    if env_repo:
        return env_repo
    # When a caller explicitly pins --freefall-qa-ref, prefer the remote repo instead of silently ignoring it.
    if ref and ref.strip():
        return DEFAULT_FREEFALL_QA_REPO
    script_repo = Path(__file__).resolve().parents[3]
    if _looks_like_freefall_qa_repo(script_repo):
        return str(script_repo)
    cwd = Path.cwd()
    if _looks_like_freefall_qa_repo(cwd):
        return str(cwd)
    return DEFAULT_FREEFALL_QA_REPO


def _is_local_repo(source: str) -> bool:
    if source.startswith(("git+", "http://", "https://", "ssh://")):
        return False
    return Path(source).is_dir()


def _format_remote_repo_spec(url: str, ref: str | None) -> str:
    clean = url.strip()
    if ref and ref.strip() and "@" not in clean.rsplit("/", 1)[-1]:
        return f"{clean}@{ref.strip()}"
    return clean


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Bootstrap a unified freefall-qa venv with pinned upstream freefall."
    )
    p.add_argument("--venv", default=os.environ.get("FREEFALL_QA_VENV", ".venv"))
    p.add_argument("--repo", default="")
    p.add_argument("--freefall-qa-ref", default=None)
    p.add_argument("--python", default="")
    p.add_argument("--freefall-ref", default=None)
    p.add_argument("--dev", action="store_true", default=False)
    args = p.parse_args(argv)

    repo_source = _resolve_repo_source(args.repo, args.freefall_qa_ref)
    target_venv = Path(args.venv).resolve()
    base_python = args.python.strip() or sys.executable
    uv_exe = shutil.which("uv")

    if _is_local_repo(repo_source):
        if args.freefall_qa_ref and args.freefall_qa_ref.strip():
            sys.stderr.write(
                "ERR_FFQA_BOOTSTRAP_ARGS_CONFLICT: --freefall-qa-ref cannot be used with a local --repo path\n"
            )
            return 2
        src_path = Path(repo_source).resolve()
        pkg_args = ["-e", f"{src_path}[dev]" if args.dev else str(src_path)]
    else:
        url = _format_remote_repo_spec(repo_source, args.freefall_qa_ref)
        spec_prefix = "freefall-qa[dev]" if args.dev else "freefall-qa"
        pkg_args = [f"{spec_prefix} @ {url}"]

    commands: list[list[str]] = []
    if uv_exe:
        commands.append([uv_exe, "venv", "--allow-existing", str(target_venv), "--python", base_python])
        py_bin = _venv_python(target_venv)
        commands.append([uv_exe, "pip", "install", "--python", str(py_bin), *pkg_args])
        if args.freefall_ref is not None:
            commands.append(
                [uv_exe, "pip", "install", "--python", str(py_bin), upstream_freefall_spec(args.freefall_ref)]
            )
    else:
        commands.append([base_python, "-m", "venv", str(target_venv)])
        py_bin = _venv_python(target_venv)
        commands.append([str(py_bin), "-m", "pip", "install", "--upgrade", "pip"])
        commands.append([str(py_bin), "-m", "pip", "install", *pkg_args])
        if args.freefall_ref is not None:
            commands.append(
                [str(py_bin), "-m", "pip", "install", upstream_freefall_spec(args.freefall_ref)]
            )

    for cmd in commands:
        proc = subprocess.run(cmd, check=False, capture_output=True, text=True)
        if proc.returncode != 0:
            safe_cmd = [_redact_text(part) for part in cmd]
            sys.stderr.write(
                f"ERR_FFQA_BOOTSTRAP_FAILED: cmd={safe_cmd!r} rc={proc.returncode}\n"
                f"stdout={_redact_text(proc.stdout[-1500:])}\nstderr={_redact_text(proc.stderr[-1500:])}\n"
            )
            return 1

    doc_proc = subprocess.run(
        [str(py_bin), "-m", "freefall_qa", "doctor"],
        check=False,
        capture_output=True,
        text=True,
    )
    try:
        doctor = json.loads(doc_proc.stdout)
    except json.JSONDecodeError:
        doctor = {
            "ok": False,
            "returncode": doc_proc.returncode,
            "stdout": _redact_text(doc_proc.stdout[-1000:]),
            "stderr": _redact_text(doc_proc.stderr[-1000:]),
        }

    result = {
        "ok": doc_proc.returncode == 0 and bool(doctor.get("ok")),
        "installer": "uv" if uv_exe else "pip",
        "venv_dir": str(target_venv),
        "venv_python": str(py_bin),
        "repo_source": _redact_text(repo_source),
        "upstream_tag": UPSTREAM_FREEFALL_TAG,
        "upstream_spec": _redact_text(upstream_freefall_spec(args.freefall_ref)),
        "doctor": doctor,
    }
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
