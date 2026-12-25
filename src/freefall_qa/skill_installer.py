"""Standard-library-only skill installer shared by CLI and standalone helper script."""

from __future__ import annotations

import hashlib
import shutil
import uuid
from pathlib import Path

ROUTER_SKILL_NAME = "freefall-qa"
_IGNORE_PATTERNS = shutil.ignore_patterns("__pycache__", "*.py[cod]")


def default_skills_root() -> Path:
    """Return checkout `skills/` when present, otherwise packaged `_bundled_skills/`."""
    pkg_dir = Path(__file__).resolve().parent
    checkout_skills = pkg_dir.parents[1] / "skills"
    if (checkout_skills / ROUTER_SKILL_NAME / "SKILL.md").is_file():
        return checkout_skills
    return pkg_dir / "_bundled_skills"


def default_skill_sources(skills_root: Path | None = None) -> list[Path]:
    root = (skills_root or default_skills_root()).resolve()
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir() and (p / "SKILL.md").is_file())


def default_skill_parent_dirs() -> list[Path]:
    home = Path.home()
    parents: list[Path] = [home / ".agents" / "skills"]
    for parent in (
        home / ".gemini" / "config" / "skills",
        home / ".claude" / "skills",
    ):
        if parent.is_dir():
            parents.append(parent)
    return parents


def _paths_overlap(src: Path, dest: Path) -> bool:
    src_r = src.resolve()
    dest_r = dest.resolve()
    return src_r == dest_r or src_r in dest_r.parents or dest_r in src_r.parents


def _copy_skill_dir(src: Path, dest: Path) -> dict:
    src_r = src.resolve()
    dest_r = dest.resolve()
    if _paths_overlap(src_r, dest_r):
        raise ValueError(f"ERR_FFQA_SKILL_PATH_CONFLICT: source={src_r} dest={dest_r}")
    if dest_r.exists():
        if not dest_r.is_dir():
            raise ValueError(f"ERR_FFQA_SKILL_DEST_UNSAFE: destination is not a directory: {dest_r}")
        if any(dest_r.iterdir()) and not (dest_r / "SKILL.md").is_file():
            raise ValueError(
                f"ERR_FFQA_SKILL_DEST_UNSAFE: refusing to replace non-skill directory: {dest_r}"
            )

    parent = dest_r.parent
    parent.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex[:8]
    stage = parent / f".ffqa_stage_{src_r.name}_{token}"
    backup = parent / f".ffqa_bak_{src_r.name}_{token}"

    try:
        shutil.copytree(src_r, stage, ignore=_IGNORE_PATTERNS)
        moved_existing = False
        if dest_r.exists():
            dest_r.rename(backup)
            moved_existing = True
        try:
            stage.rename(dest_r)
        except Exception:
            if moved_existing and backup.exists() and not dest_r.exists():
                backup.rename(dest_r)
            raise
        if moved_existing and backup.exists():
            shutil.rmtree(backup)
    finally:
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)

    files: list[dict] = []
    for fpath in sorted(p for p in dest_r.rglob("*") if p.is_file()):
        digest = hashlib.sha256(fpath.read_bytes()).hexdigest()[:16]
        files.append({"rel": fpath.relative_to(dest_r).as_posix(), "sha256_16": digest})
    return {"skill": src_r.name, "target": str(dest_r), "file_count": len(files), "files": files}


def install_skill(
    source_dir: Path | None = None,
    targets: list[Path] | None = None,
    skills: list[str] | None = None,
) -> dict:
    """Copy one or all bundled skills into target parent skill directories with SHA-256 receipts.

    `targets` always denotes parent skill directories (e.g., `~/.agents/skills`),
    even when `source_dir` is specified; each skill is installed to `<target>/<skill_name>`.
    """
    if source_dir is not None and skills:
        raise ValueError("ERR_FFQA_SKILL_ARGS_CONFLICT: cannot combine --source with --skill")

    if source_dir is not None:
        src = Path(source_dir).resolve()
        if not src.is_dir() or not (src / "SKILL.md").is_file():
            raise FileNotFoundError(f"ERR_FFQA_SKILL_SOURCE_MISSING: {src}")
        selected_sources = [src]
    else:
        all_sources = default_skill_sources()
        if not all_sources:
            raise FileNotFoundError(f"ERR_FFQA_SKILL_SOURCE_MISSING: {default_skills_root()}")
        if skills:
            wanted = {s.strip() for s in skills if s.strip()}
            selected_sources = [s for s in all_sources if s.name in wanted]
            missing = sorted(wanted - {s.name for s in selected_sources})
            if missing:
                raise ValueError(f"ERR_FFQA_SKILL_UNKNOWN: {missing}")
        else:
            selected_sources = all_sources

    parent_dirs = [Path(t).resolve() for t in targets] if targets else default_skill_parent_dirs()
    installed: list[dict] = []
    for src in selected_sources:
        for parent in parent_dirs:
            dest = parent / src.name
            installed.append(_copy_skill_dir(src, dest))

    warnings: list[str] = []
    selected_names = {s.name for s in selected_sources}
    if ROUTER_SKILL_NAME not in selected_names:
        for parent in parent_dirs:
            if not (parent / ROUTER_SKILL_NAME / "SKILL.md").is_file():
                warnings.append(
                    f"shared router skill '{ROUTER_SKILL_NAME}' is missing under {parent}; "
                    "relative links and bootstrap.py references require it"
                )

    result: dict = {
        "ok": True,
        "sources": [str(s) for s in selected_sources],
        "installed": installed,
    }
    if warnings:
        result["warnings"] = warnings
    return result
