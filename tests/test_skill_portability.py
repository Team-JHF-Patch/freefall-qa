from __future__ import annotations

import py_compile
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_LOCAL_PATTERNS = (
    re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:(?:\\+|/)[^\s\\/:*?\"<>|'`]", re.I),
    re.compile(r"(?<![A-Za-z0-9_<*>:/\\])/(?:Users|home)/[A-Za-z0-9_.-]+"),
)


def test_skill_and_readme_have_no_hardcoded_machine_paths():
    targets: list[Path] = [REPO_ROOT / "README.md"]
    skills_root = REPO_ROOT / "skills"
    targets.extend(
        sorted(
            p
            for p in skills_root.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts and p.suffix.lower() not in {".pyc", ".pyo"}
        )
    )

    violations: list[str] = []
    for path in targets:
        text = path.read_text(encoding="utf-8")
        for pat in FORBIDDEN_LOCAL_PATTERNS:
            for match in pat.finditer(text):
                violations.append(f"{path.relative_to(REPO_ROOT)}: matched {match.group(0)!r}")
    assert violations == [], "Hardcoded local paths found:\n" + "\n".join(violations)


def test_skill_bootstrap_script_present_and_compiles(tmp_path: Path):
    for name in ("freefall-qa", "freefall-qa-setup", "freefall-qa-adapter", "freefall-qa-run"):
        assert (REPO_ROOT / "skills" / name / "SKILL.md").is_file()
    bootstrap_py = REPO_ROOT / "skills" / "freefall-qa" / "scripts" / "bootstrap.py"
    assert bootstrap_py.is_file()
    compiled = py_compile.compile(str(bootstrap_py), cfile=str(tmp_path / "bootstrap.pyc"), doraise=True)
    assert Path(compiled).is_file()


def test_validate_skill_repo_passes():
    validator = REPO_ROOT / "scripts" / "validate_skill_repo.py"
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(validator)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, f"validate_skill_repo failed:\n{proc.stdout}\n{proc.stderr}"
