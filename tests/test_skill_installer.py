from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from freefall_qa.skill_installer import install_skill

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_install_skill_uses_parent_dir_and_preserves_siblings(tmp_path: Path):
    parent = tmp_path / "skills_parent"
    sibling = parent / "other-skill"
    sibling.mkdir(parents=True)
    (sibling / "SKILL.md").write_text("---\nname: other-skill\ndescription: keep\n---\n", encoding="utf-8")

    src = REPO_ROOT / "skills" / "freefall-qa"
    res = install_skill(source_dir=src, targets=[parent])
    assert res["ok"] is True
    assert (parent / "freefall-qa" / "SKILL.md").is_file()
    assert (sibling / "SKILL.md").is_file()


def test_install_skill_rejects_overlap_conflict_and_unsafe_dir(tmp_path: Path):
    src = tmp_path / "my-skill"
    src.mkdir()
    (src / "SKILL.md").write_text("---\nname: my-skill\ndescription: demo\n---\n", encoding="utf-8")

    with pytest.raises(ValueError, match="ERR_FFQA_SKILL_PATH_CONFLICT"):
        install_skill(source_dir=src, targets=[tmp_path])

    with pytest.raises(ValueError, match="ERR_FFQA_SKILL_ARGS_CONFLICT"):
        install_skill(source_dir=src, skills=["freefall-qa"])

    parent = tmp_path / "dest_parent"
    unsafe = parent / "my-skill"
    unsafe.mkdir(parents=True)
    (unsafe / "notes.txt").write_text("user data", encoding="utf-8")
    with pytest.raises(ValueError, match="ERR_FFQA_SKILL_DEST_UNSAFE"):
        install_skill(source_dir=src, targets=[parent])
    assert (unsafe / "notes.txt").is_file()


def test_install_single_subskill_warns_when_router_missing(tmp_path: Path):
    parent = tmp_path / "single"
    res = install_skill(targets=[parent], skills=["freefall-qa-setup"])
    assert res["ok"] is True
    assert (parent / "freefall-qa-setup" / "SKILL.md").is_file()
    assert any("freefall-qa" in w for w in res.get("warnings", []))


def test_validator_masks_secrets_and_detects_escaped_paths():
    val_path = REPO_ROOT / "scripts" / "validate_skill_repo.py"
    spec = importlib.util.spec_from_file_location("ffqa_validator_mod", val_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    errors: list[str] = []
    fake_tok = "gh" + "p_" + "A" * 24
    escaped_win_path = chr(67) + ":" + (chr(92) * 2) + "Temp" + (chr(92) * 2) + "a"
    mod._scan_text(
        "sample.py",
        "sample.py",
        f'tok = "{fake_tok}"\np = "{escaped_win_path}"\n',
        mod.LEAK_PATTERNS,
        errors,
    )
    assert any("<redacted len=" in e for e in errors)
    assert all(fake_tok not in e for e in errors)
    assert any("windows-drive-path" in e for e in errors)

    hdr_errs: list[str] = []
    noreply_addr = "devuser" + chr(64) + "users.noreply.github.com"
    mod._scan_text(
        "history:abc:<commit-header>",
        "<commit-header>",
        f"Dev <{noreply_addr}>\n",
        mod.LEAK_PATTERNS,
        hdr_errs,
        allow_github_noreply_email=True,
    )
    assert hdr_errs == []

    hdr_bad: list[str] = []
    plain_addr = "dev" + chr(64) + "example.com"
    mod._scan_text(
        "history:abc:<commit-header>",
        "<commit-header>",
        f"Dev <{plain_addr}>\n",
        mod.LEAK_PATTERNS,
        hdr_bad,
        allow_github_noreply_email=True,
    )
    assert len(hdr_bad) == 1
