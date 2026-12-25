"""Standalone helper to install bundled freefall-qa skills into agent skill directories."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALLER_PATH = REPO_ROOT / "src" / "freefall_qa" / "skill_installer.py"


def _load_installer():
    # Load stdlib-only installer directly so optional runtime deps (e.g., Pillow) are not needed.
    spec = importlib.util.spec_from_file_location("ffqa_skill_installer", INSTALLER_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"ERR_FFQA_INSTALLER_LOAD_FAILED: {INSTALLER_PATH}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Install bundled freefall-qa skill packages.")
    p.add_argument("--source", default="")
    p.add_argument("--target", action="append", default=[])
    p.add_argument("--skill", action="append", default=[])
    args = p.parse_args(argv)
    installer = _load_installer()
    src = Path(args.source) if args.source else None
    targets = [Path(t) for t in args.target] if args.target else None
    skills = list(args.skill) if args.skill else None
    result = installer.install_skill(src, targets, skills=skills)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
