from __future__ import annotations

import importlib
import importlib.util
import tomllib
from pathlib import Path

import pytest

from freefall_qa import upstream
from freefall_qa.upstream import (
    DEFAULT_FREEFALL_QA_REPO,
    UPSTREAM_FREEFALL_COMMIT,
    UPSTREAM_FREEFALL_REPO,
    UPSTREAM_FREEFALL_TAG,
    assert_upstream_compat,
    check_upstream_compat,
    generate_mcp_config,
    upstream_freefall_spec,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_bootstrap_module():
    path = REPO_ROOT / "skills" / "freefall-qa" / "scripts" / "bootstrap.py"
    spec = importlib.util.spec_from_file_location("ffqa_skill_bootstrap", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_upstream_spec_and_pyproject_dependencies():
    default_spec = upstream_freefall_spec()
    assert default_spec == f"freefall @ git+{UPSTREAM_FREEFALL_REPO}@{UPSTREAM_FREEFALL_COMMIT}"
    assert upstream_freefall_spec("v0.3.1").endswith("@v0.3.1")

    with (REPO_ROOT / "pyproject.toml").open("rb") as fh:
        pyproject = tomllib.load(fh)
    deps = pyproject["project"]["dependencies"]
    assert default_spec in deps
    for req_prefix in ("frida", "mcp", "pillow", "websockets", "pywin32"):
        assert any(d.lower().startswith(req_prefix) for d in deps), f"missing dep: {req_prefix}"


def test_bootstrap_script_pins_ref_and_redaction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    boot = _load_bootstrap_module()
    assert boot.DEFAULT_FREEFALL_QA_REPO == DEFAULT_FREEFALL_QA_REPO
    assert boot.UPSTREAM_FREEFALL_REPO == UPSTREAM_FREEFALL_REPO
    assert boot.UPSTREAM_FREEFALL_TAG == UPSTREAM_FREEFALL_TAG
    assert boot.UPSTREAM_FREEFALL_COMMIT == UPSTREAM_FREEFALL_COMMIT

    monkeypatch.delenv("FREEFALL_QA_REPO", raising=False)
    monkeypatch.chdir(tmp_path)
    fake_script = tmp_path / "skills" / "freefall-qa" / "scripts" / "bootstrap.py"
    monkeypatch.setattr(boot, "__file__", str(fake_script))
    assert boot._resolve_repo_source("") == DEFAULT_FREEFALL_QA_REPO
    assert boot._resolve_repo_source("", "v0.1.0") == DEFAULT_FREEFALL_QA_REPO
    assert boot._format_remote_repo_spec(DEFAULT_FREEFALL_QA_REPO, "v0.1.0").endswith("@v0.1.0")
    sample_url = "https://user:" + "secret" + chr(64) + "example.invalid/repo.git"
    assert "secret" not in boot._redact_text(sample_url)
    assert "<redacted>" + chr(64) in boot._redact_text(sample_url)


def test_check_upstream_compat_detects_missing_symbol(monkeypatch: pytest.MonkeyPatch):
    orig_import = importlib.import_module

    def fake_import(name: str, package=None):
        if name == "freefall.server.dispatch":
            raise ImportError("simulated missing dispatch module")
        return orig_import(name, package)

    monkeypatch.setattr(upstream.importlib, "import_module", fake_import)
    report = check_upstream_compat()
    assert report["ok"] is False
    assert "freefall.server.dispatch" in report["missing"]
    with pytest.raises(RuntimeError, match="ERR_FFQA_UPSTREAM_COMPAT"):
        assert_upstream_compat()


def test_check_upstream_compat_passes_when_freefall_installed():
    try:
        importlib.import_module("freefall")
    except ImportError:
        pytest.skip("freefall not installed in this Python environment")
    report = check_upstream_compat()
    assert report["ok"] is True
    assert report["missing"] == []
    assert all(info["ok"] for info in report["checks"].values())


def test_generate_mcp_config_skips_comments_and_optional_client_python(tmp_path: Path):
    fake_python = tmp_path / "venv" / "python"
    cfg = generate_mcp_config(
        REPO_ROOT / "profiles" / "examples" / "d3d9_game.toml",
        python_exe=fake_python,
        server_name="custom_d3d9",
    )
    assert cfg["server_name"] == "custom_d3d9"
    assert cfg["tool_prefix"] == "d3d9_sample"
    entry = cfg["mcpServers"]["custom_d3d9"]
    assert entry["args"][:3] == ["-m", "freefall_qa", "mcp"]
    assert entry["args"][3] == "--profile"
    assert "ENV_VAR" not in entry["env"]
    assert "SAMPLE_GAME_DIR" in entry["env"]
    assert entry["env"]["SAMPLE_GAME_DIR"].startswith("<set ")
    assert entry["env"]["SAMPLE_CLIENT_PYTHON"] == ""
