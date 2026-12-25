#!/usr/bin/env python3
"""Fail-closed repository integrity, version, pin, link, leak, and history validator."""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import py_compile
import re
import subprocess
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_REPO_URL = "https://github.com/Team-JHF-Patch/jhf-freefall-qa"
EXPECTED_SKILLS = ("freefall-qa", "freefall-qa-adapter", "freefall-qa-run", "freefall-qa-setup")
REQUIRED_ROOT_FILES = (
    ".gitignore",
    ".gitattributes",
    ".pre-commit-config.yaml",
    ".github/workflows/validate.yml",
    "LICENSE",
    "NOTICE",
    "README.md",
    "CHANGELOG.md",
    "pyproject.toml",
    "setup.py",
    "MANIFEST.in",
    ".claude-plugin/plugin.json",
    ".claude-plugin/marketplace.json",
    ".codex-plugin/plugin.json",
    "skills/freefall-qa/SKILL.md",
    "skills/freefall-qa/scripts/bootstrap.py",
    "skills/freefall-qa-setup/SKILL.md",
    "skills/freefall-qa-setup/references/presets-matrix.md",
    "skills/freefall-qa-adapter/SKILL.md",
    "skills/freefall-qa-run/SKILL.md",
)
FORBIDDEN_BINARY_SUFFIXES = frozenset(
    {
        ".exe",
        ".dll",
        ".pyd",
        ".so",
        ".dylib",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".bmp",
        ".ico",
        ".webp",
        ".fon",
        ".ttf",
        ".otf",
        ".zip",
        ".7z",
        ".rar",
        ".tar",
        ".gz",
        ".sav",
        ".dat",
        ".jbf",
        ".raw",
        ".pyc",
        ".pyo",
        ".class",
        ".bin",
    }
)
IGNORE_PARTS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", "dist", "build", "scratch"}
SKILL_MD_MAX_BYTES = 12 * 1024

_BS = chr(92)
_AT = chr(64)

LEAK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "windows-drive-path",
        re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:(?:\\+|/)[^\s\\/:*?\"<>|'`]", re.IGNORECASE),
    ),
    (
        "unc-network-path",
        re.compile(
            r"(?<![A-Za-z0-9_./:\\])"
            + re.escape(_BS * 2)
            + r"+(?!u[0-9a-fA-F]{4})[A-Za-z0-9_.-]+(?:\\+|/)[A-Za-z0-9_.-]+"
        ),
    ),
    (
        "unix-home-path",
        re.compile(r"(?<![A-Za-z0-9_<*>:/\\])/(?:Users|home)/[A-Za-z0-9_.-]+"),
    ),
    (
        "secret-token",
        re.compile(
            r"(?:\b"
            + "gh"
            + r"[pousr]_[A-Za-z0-9]{20,}"
            + r"|\b"
            + "github_"
            + r"pat_[A-Za-z0-9_]{20,}"
            + r"|(?<![A-Za-z0-9])"
            + "sk"
            + r"-[A-Za-z0-9_-]{20,}"
            + r"|\b"
            + "AK"
            + r"IA[0-9A-Z]{16}\b"
            + r"|-----BEGIN "
            + r"(?:[A-Z ]+ )?PRIVATE KEY-----"
            + r"|\b"
            + "Bea"
            + r"rer\s+[A-Za-z0-9._-]{20,})"
        ),
    ),
    (
        "email-address",
        re.compile(r"\b[A-Za-z0-9._%+-]+" + re.escape(_AT) + r"[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    ),
)

GITHUB_NOREPLY_EMAIL_RE = re.compile(
    r"\b(?:\d+\+)?[A-Za-z0-9-]+" + re.escape(_AT) + r"users\.noreply\.github\.com\b",
    re.IGNORECASE,
)

IPV4_RE = re.compile(r"(?<![A-Za-z0-9_.])(\d{1,3}(?:\.\d{1,3}){3})(?!(?:\.\d|[A-Za-z0-9_]))")
PRIVATE_NETS = (
    ipaddress.ip_network("10" + ".0.0.0/8"),
    ipaddress.ip_network("172" + ".16.0.0/12"),
    ipaddress.ip_network("192" + ".168.0.0/16"),
    ipaddress.ip_network("100" + ".64.0.0/10"),
)

# Narrow allowlist for standard Windows system DLL paths required by DirectInput and D3D9 hooking.
_SYS_DRIVE = chr(67) + ":" + (_BS * 2)
ALLOWLISTED_PATH_SUBSTRINGS: dict[str, tuple[str, ...]] = {
    "src/freefall_qa/frida_core/30_d3d9_capture.js": (
        _SYS_DRIVE + "Windows" + (_BS * 2) + "SysWOW64" + (_BS * 2) + "d3d9.dll",
        _SYS_DRIVE + "Windows" + (_BS * 2) + "System32" + (_BS * 2) + "d3d9.dll",
    ),
    "src/freefall_qa/frida_core/40_input_dinput.js": (
        _SYS_DRIVE + "Windows" + (_BS * 2) + "SysWOW64" + (_BS * 2) + "dinput8.dll",
        _SYS_DRIVE + "Windows" + (_BS * 2) + "System32" + (_BS * 2) + "dinput8.dll",
    ),
}

MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]+)?\)")


def _extract_const(text: str, name: str) -> str | None:
    m = re.search(rf'^{name}\s*=\s*"([^"]+)"', text, re.MULTILINE)
    return m.group(1) if m else None


def _load_extra_patterns(path_str: str | None) -> tuple[tuple[str, re.Pattern[str]], ...]:
    target = (path_str or os.environ.get("FREEFALL_QA_EXTRA_LEAK_PATTERNS", "")).strip()
    if not target:
        return ()
    pat_path = Path(target).expanduser().resolve()
    if not pat_path.is_file():
        raise FileNotFoundError(f"ERR_FFQA_EXTRA_PATTERNS_MISSING: {pat_path}")
    patterns: list[tuple[str, re.Pattern[str]]] = []
    for lineno, raw in enumerate(pat_path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            label, regex = line.split("=", 1)
            label = label.strip() or f"extra-{lineno}"
            regex = regex.strip()
        else:
            label = f"extra-{lineno}"
            regex = line
        patterns.append((label, re.compile(regex, re.IGNORECASE)))
    return tuple(patterns)


def _format_leak_match(label: str, matched_text: str) -> str:
    if label == "secret-token":
        return f"<redacted len={len(matched_text)}>"
    return repr(matched_text)


def _check_path_name(source_label: str, rel_posix: str, patterns: tuple[tuple[str, re.Pattern[str]], ...], errors: list[str]) -> None:
    suffix = Path(rel_posix).suffix.lower()
    if suffix in FORBIDDEN_BINARY_SUFFIXES:
        errors.append(f"forbidden binary suffix tracked: {source_label}")
    for label, pat in patterns:
        if pat.search(rel_posix):
            errors.append(f"leak-path[{label}] {source_label}")


def _decode_strict_text(raw: bytes, source_label: str, errors: list[str]) -> str | None:
    if b"\x00" in raw:
        errors.append(f"forbidden binary content (NUL byte): {source_label}")
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        errors.append(f"non-utf8 tracked file: {source_label}")
        return None


def _collect_tracked_paths() -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z"],
        check=False,
        capture_output=True,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"ERR_FFQA_GIT_LS_FILES: {err}")
    entries = [p.decode("utf-8", errors="strict") for p in proc.stdout.split(b"\x00") if p]
    return sorted(entries)


def _collect_workspace_paths() -> list[str]:
    out: list[str] = []
    for p in ROOT.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(ROOT)
        if any(part in IGNORE_PARTS for part in rel.parts):
            continue
        out.append(rel.as_posix())
    return sorted(out)


def _check_versions_and_urls(errors: list[str]) -> str | None:
    with (ROOT / "pyproject.toml").open("rb") as fh:
        pyproject = tomllib.load(fh)
    py_ver = pyproject.get("project", {}).get("version")
    py_repo_url = pyproject.get("project", {}).get("urls", {}).get("Repository")
    init_ver = _extract_const((ROOT / "src/freefall_qa/__init__.py").read_text(encoding="utf-8"), "__version__")
    claude_plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
    claude_mkt = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))
    codex_plugin = json.loads((ROOT / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))

    mkt_plugins = claude_mkt.get("plugins") or []
    mkt_ver = mkt_plugins[0].get("version") if mkt_plugins else None

    versions = {
        "pyproject.toml": py_ver,
        "src/freefall_qa/__init__.py": init_ver,
        ".claude-plugin/plugin.json": claude_plugin.get("version"),
        ".claude-plugin/marketplace.json": mkt_ver,
        ".codex-plugin/plugin.json": codex_plugin.get("version"),
    }
    unique = set(versions.values())
    if None in unique or len(unique) != 1:
        errors.append(f"version mismatch: {versions}")

    repo_urls = {
        "pyproject.toml": py_repo_url,
        ".claude-plugin/plugin.json": claude_plugin.get("repository"),
        ".codex-plugin/plugin.json": codex_plugin.get("repository"),
    }
    for src_name, url in repo_urls.items():
        if url != EXPECTED_REPO_URL:
            errors.append(f"repository URL mismatch in {src_name}: got {url!r}, expected {EXPECTED_REPO_URL!r}")

    return py_ver


def _check_upstream_pins(errors: list[str]) -> str | None:
    with (ROOT / "pyproject.toml").open("rb") as fh:
        pyproject = tomllib.load(fh)
    deps = pyproject.get("project", {}).get("dependencies") or []
    upstream_py = (ROOT / "src/freefall_qa/upstream.py").read_text(encoding="utf-8")
    boot_py = (ROOT / "skills/freefall-qa/scripts/bootstrap.py").read_text(encoding="utf-8")

    up_repo = _extract_const(upstream_py, "UPSTREAM_FREEFALL_REPO")
    up_commit = _extract_const(upstream_py, "UPSTREAM_FREEFALL_COMMIT")
    up_default_qa = _extract_const(upstream_py, "DEFAULT_FREEFALL_QA_REPO")
    boot_repo = _extract_const(boot_py, "UPSTREAM_FREEFALL_REPO")
    boot_commit = _extract_const(boot_py, "UPSTREAM_FREEFALL_COMMIT")
    boot_default_qa = _extract_const(boot_py, "DEFAULT_FREEFALL_QA_REPO")

    expected_default_qa = f"git+{EXPECTED_REPO_URL}.git"
    if up_default_qa != expected_default_qa or boot_default_qa != expected_default_qa:
        errors.append(
            f"DEFAULT_FREEFALL_QA_REPO mismatch: upstream={up_default_qa!r} boot={boot_default_qa!r} "
            f"expected={expected_default_qa!r}"
        )
    if not up_repo or not up_commit:
        errors.append("upstream.py missing UPSTREAM_FREEFALL_REPO or UPSTREAM_FREEFALL_COMMIT")
        return None
    if up_repo != boot_repo or up_commit != boot_commit:
        errors.append(
            f"bootstrap pin mismatch: upstream=({up_repo}, {up_commit}) boot=({boot_repo}, {boot_commit})"
        )
    expected_spec = f"freefall @ git+{up_repo}@{up_commit}"
    if expected_spec not in deps:
        errors.append(f"pyproject.toml dependencies missing exact pinned spec: {expected_spec}")
    return up_commit


def _check_skill_bundle(errors: list[str]) -> None:
    for skill_name in EXPECTED_SKILLS:
        skill_dir = ROOT / "skills" / skill_name
        skill_md = skill_dir / "SKILL.md"
        if not skill_md.is_file():
            errors.append(f"missing skill entrypoint: skills/{skill_name}/SKILL.md")
            continue
        raw = skill_md.read_bytes()
        if len(raw) > SKILL_MD_MAX_BYTES:
            errors.append(f"skills/{skill_name}/SKILL.md exceeds {SKILL_MD_MAX_BYTES} bytes: {len(raw)}")
        text = raw.decode("utf-8")
        if not text.startswith("---\n"):
            errors.append(f"skills/{skill_name}/SKILL.md missing YAML frontmatter")
        else:
            parts = text.split("---", 2)
            fm = parts[1] if len(parts) >= 3 else ""
            if not re.search(rf"^name:\s*{re.escape(skill_name)}\s*$", fm, re.MULTILINE):
                errors.append(f"skills/{skill_name}/SKILL.md frontmatter must declare 'name: {skill_name}'")
            if not re.search(r"^description:\s*\S+", fm, re.MULTILINE):
                errors.append(f"skills/{skill_name}/SKILL.md frontmatter missing non-empty description")

        md_files = [skill_md]
        refs_dir = skill_dir / "references"
        if refs_dir.is_dir():
            md_files.extend(sorted(refs_dir.glob("*.md")))
        for md_path in md_files:
            content = md_path.read_text(encoding="utf-8")
            for match in MD_LINK_RE.finditer(content):
                target = match.group(1).strip()
                if target.startswith(("http://", "https://", "mailto:")):
                    continue
                resolved = (md_path.parent / target).resolve()
                if not resolved.exists():
                    rel_md = md_path.relative_to(ROOT).as_posix()
                    errors.append(f"broken relative link in {rel_md}: {target}")

    boot_py = ROOT / "skills/freefall-qa/scripts/bootstrap.py"
    with tempfile.TemporaryDirectory() as tmp:
        py_compile.compile(str(boot_py), cfile=str(Path(tmp) / "bootstrap.pyc"), doraise=True)


def _line_is_allowlisted(rel_posix: str, line: str) -> bool:
    allowed = ALLOWLISTED_PATH_SUBSTRINGS.get(rel_posix, ())
    return any(tok in line for tok in allowed)


def _scan_text(
    source_label: str,
    rel_posix: str,
    text: str,
    patterns: tuple[tuple[str, re.Pattern[str]], ...],
    errors: list[str],
    *,
    allow_github_noreply_email: bool = False,
) -> None:
    for lineno, line in enumerate(text.splitlines(), 1):
        allowlisted_path = _line_is_allowlisted(rel_posix, line)
        for label, pat in patterns:
            if label == "windows-drive-path" and allowlisted_path:
                continue
            for m in pat.finditer(line):
                matched = m.group(0)
                if label == "email-address" and allow_github_noreply_email and GITHUB_NOREPLY_EMAIL_RE.fullmatch(matched):
                    continue
                errors.append(f"leak[{label}] {source_label}:{lineno}: {_format_leak_match(label, matched)}")
        for m in IPV4_RE.finditer(line):
            raw_ip = m.group(1)
            try:
                addr = ipaddress.ip_address(raw_ip)
            except ValueError:
                continue
            if any(addr in net for net in PRIVATE_NETS):
                errors.append(f"leak[private-ipv4] {source_label}:{lineno}: {raw_ip}")


def _scan_files(
    paths: list[str],
    patterns: tuple[tuple[str, re.Pattern[str]], ...],
    errors: list[str],
    *,
    strict_tracked: bool,
    staged: bool,
) -> int:
    scanned = 0
    for rel_posix in paths:
        _check_path_name(rel_posix, rel_posix, patterns, errors)
        if staged:
            blob_proc = subprocess.run(
                ["git", "-C", str(ROOT), "show", f":{rel_posix}"],
                check=False,
                capture_output=True,
            )
            if blob_proc.returncode != 0:
                err = blob_proc.stderr.decode("utf-8", errors="replace").strip()
                errors.append(f"git-show-staged-failed: {rel_posix}: {err}")
                continue
            raw = blob_proc.stdout
        else:
            fpath = ROOT / rel_posix
            if not fpath.is_file():
                if strict_tracked:
                    errors.append(f"tracked file missing in working tree: {rel_posix}")
                continue
            raw = fpath.read_bytes()

        if Path(rel_posix).suffix.lower() in FORBIDDEN_BINARY_SUFFIXES:
            continue
        text = _decode_strict_text(raw, rel_posix, errors)
        if text is None:
            continue
        _scan_text(rel_posix, rel_posix, text, patterns, errors)
        scanned += 1
    return scanned


def _scan_history(patterns: tuple[tuple[str, re.Pattern[str]], ...], errors: list[str]) -> int:
    revs_proc = subprocess.run(
        ["git", "-C", str(ROOT), "rev-list", "--all"],
        check=False,
        capture_output=True,
    )
    if revs_proc.returncode != 0:
        err = revs_proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"ERR_FFQA_GIT_REV_LIST: {err}")
    commits = [ln.decode("utf-8").strip() for ln in revs_proc.stdout.splitlines() if ln.strip()]
    for sha in commits:
        short = sha[:7]
        hdr_proc = subprocess.run(
            ["git", "-C", str(ROOT), "show", "-s", "--format=%an <%ae>%n%cn <%ce>", sha],
            check=False,
            capture_output=True,
        )
        if hdr_proc.returncode != 0:
            err = hdr_proc.stderr.decode("utf-8", errors="replace").strip()
            errors.append(f"history:{short}:<header-read-failed>: {err}")
        else:
            hdr_text = hdr_proc.stdout.decode("utf-8", errors="replace")
            _scan_text(
                f"history:{short}:<commit-header>",
                "<commit-header>",
                hdr_text,
                patterns,
                errors,
                allow_github_noreply_email=True,
            )

        msg_proc = subprocess.run(
            ["git", "-C", str(ROOT), "show", "-s", "--format=%B", sha],
            check=False,
            capture_output=True,
        )
        if msg_proc.returncode != 0:
            err = msg_proc.stderr.decode("utf-8", errors="replace").strip()
            errors.append(f"history:{short}:<commit-msg-read-failed>: {err}")
        else:
            msg_text = msg_proc.stdout.decode("utf-8", errors="replace")
            _scan_text(f"history:{short}:<commit-msg>", "<commit-msg>", msg_text, patterns, errors)

        tree_proc = subprocess.run(
            ["git", "-C", str(ROOT), "ls-tree", "-r", "-z", "--name-only", sha],
            check=False,
            capture_output=True,
        )
        if tree_proc.returncode != 0:
            err = tree_proc.stderr.decode("utf-8", errors="replace").strip()
            errors.append(f"history:{short}:<ls-tree-failed>: {err}")
            continue
        for raw_entry in tree_proc.stdout.split(b"\x00"):
            if not raw_entry:
                continue
            rel_posix = raw_entry.decode("utf-8", errors="replace")
            source_label = f"history:{short}:{rel_posix}"
            _check_path_name(source_label, rel_posix, patterns, errors)
            if Path(rel_posix).suffix.lower() in FORBIDDEN_BINARY_SUFFIXES:
                continue
            blob_proc = subprocess.run(
                ["git", "-C", str(ROOT), "show", f"{sha}:{rel_posix}"],
                check=False,
                capture_output=True,
            )
            if blob_proc.returncode != 0:
                err = blob_proc.stderr.decode("utf-8", errors="replace").strip()
                errors.append(f"history-blob-read-failed: {source_label}: {err}")
                continue
            text = _decode_strict_text(blob_proc.stdout, source_label, errors)
            if text is None:
                continue
            _scan_text(source_label, rel_posix, text, patterns, errors)
    return len(commits)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Validate freefall-qa skill repository integrity.")
    p.add_argument("--strict-tracked", action="store_true", default=False)
    p.add_argument("--staged", action="store_true", default=False)
    p.add_argument("--check-history", action="store_true", default=False)
    p.add_argument("--extra-patterns", default="")
    args = p.parse_args(argv)

    errors: list[str] = []
    extra_patterns = _load_extra_patterns(args.extra_patterns)
    patterns = LEAK_PATTERNS + extra_patterns

    for rel in REQUIRED_ROOT_FILES:
        if not (ROOT / rel).is_file():
            errors.append(f"missing required file: {rel}")

    version = _check_versions_and_urls(errors) if not errors else None
    upstream_commit = _check_upstream_pins(errors) if (ROOT / "src/freefall_qa/upstream.py").is_file() else None
    if (ROOT / "skills/freefall-qa/SKILL.md").is_file():
        _check_skill_bundle(errors)

    paths = _collect_tracked_paths() if (args.strict_tracked or args.staged) else _collect_workspace_paths()
    scanned = _scan_files(
        paths,
        patterns,
        errors,
        strict_tracked=args.strict_tracked,
        staged=args.staged,
    )

    history_commits = _scan_history(patterns, errors) if args.check_history else 0

    result = {
        "ok": len(errors) == 0,
        "strict_tracked": args.strict_tracked,
        "staged": args.staged,
        "check_history": args.check_history,
        "extra_patterns_loaded": len(extra_patterns),
        "history_commits_scanned": history_commits,
        "version": version,
        "upstream_commit": upstream_commit,
        "files_scanned": scanned,
        "error_count": len(errors),
        "errors": errors,
    }
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
