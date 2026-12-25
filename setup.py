"""Build hook that bundles top-level skills/ into wheel package data."""

from __future__ import annotations

import shutil
from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py


class _BuildPyWithSkills(build_py):
    def run(self) -> None:
        super().run()
        repo_root = Path(__file__).resolve().parent
        skills_src = repo_root / "skills"
        if not skills_src.is_dir():
            return
        dest = Path(self.build_lib) / "freefall_qa" / "_bundled_skills"
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(
            skills_src,
            dest,
            ignore=shutil.ignore_patterns("__pycache__", "*.py[cod]"),
        )


setup(cmdclass={"build_py": _BuildPyWithSkills})
