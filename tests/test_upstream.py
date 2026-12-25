from __future__ import annotations

import importlib
import importlib.util
import json
import subprocess
import sys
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
    format_mcp_registration,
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
    assert DEFAULT_FREEFALL_QA_REPO == "git+https://github.com/Team-JHF-Patch/jhf-freefall-qa.git"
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


def test_generate_mcp_config_env_binding_and_secret_guard(tmp_path: Path):
    fake_python = tmp_path / "venv" / "python"
    profile_path = REPO_ROOT / "profiles" / "examples" / "d3d9_game.toml"

    cfg = generate_mcp_config(
        profile_path,
        python_exe=fake_python,
        server_name="sample_srv",
        env_values={
            "SAMPLE_GAME_DIR": "<game-dir>",
            "OPENAI_API_KEY": "${OPENAI_API_KEY}",
        },
    )
    entry = cfg["mcpServers"]["sample_srv"]
    assert entry["env"]["SAMPLE_GAME_DIR"] == "<game-dir>"
    assert entry["env"]["OPENAI_API_KEY"] == "${OPENAI_API_KEY}"

    with pytest.raises(ValueError, match="ERR_FFQA_MCP_SECRET_LITERAL"):
        generate_mcp_config(
            profile_path,
            python_exe=fake_python,
            env_values={"OPENAI_API_KEY": "plain-not-a-ref"},
        )


def test_format_mcp_registration_all_harnesses_and_cli(tmp_path: Path):
    fake_python = tmp_path / "venv" / "python"
    profile_path = REPO_ROOT / "profiles" / "examples" / "d3d9_game.toml"
    cfg = generate_mcp_config(
        profile_path,
        python_exe=fake_python,
        server_name="sample_srv",
        env_values={"SAMPLE_GAME_DIR": "<game-dir>"},
    )

    assert format_mcp_registration(cfg, "json") == cfg

    t3 = format_mcp_registration(cfg, "t3", project_id="proj_123")
    assert t3["tool"] == "t3_mcp_server_update"
    assert t3["arguments"]["projectId"] == "proj_123"
    assert t3["arguments"]["server"]["enabled"] is True
    assert t3["arguments"]["server"]["env"]["SAMPLE_GAME_DIR"] == "<game-dir>"
    assert t3["remove_arguments"] == {"name": "sample_srv", "server": None, "projectId": "proj_123"}

    claude = format_mcp_registration(cfg, "claude")
    assert claude["argv"][:6] == ["claude", "mcp", "add", "--scope", "local", "sample_srv"]
    assert "-e" in claude["argv"]
    assert "SAMPLE_GAME_DIR=<game-dir>" in claude["argv"]
    assert claude["remove_argv"] == ["claude", "mcp", "remove", "--scope", "local", "sample_srv"]

    codex = format_mcp_registration(cfg, "codex")
    assert codex["argv"][:4] == ["codex", "mcp", "add", "sample_srv"]
    assert "--env" in codex["argv"]
    assert "SAMPLE_GAME_DIR=<game-dir>" in codex["argv"]
    assert codex["remove_argv"] == ["codex", "mcp", "remove", "sample_srv"]

    with pytest.raises(ValueError, match="ERR_FFQA_MCP_UNSUPPORTED_FORMAT"):
        format_mcp_registration(cfg, "unknown")

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "freefall_qa",
            "mcp-config",
            "--profile",
            str(profile_path),
            "--format",
            "t3",
            "--name",
            "cli_srv",
            "--env",
            "SAMPLE_GAME_DIR=<game-dir>",
            "--env",
            "SAMPLE_CLIENT_PYTHON=",
            "--project-id",
            "proj_cli",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    cli_out = json.loads(proc.stdout)
    assert cli_out["format"] == "t3"
    assert cli_out["server_name"] == "cli_srv"
    assert cli_out["arguments"]["projectId"] == "proj_cli"
    assert cli_out["arguments"]["server"]["env"]["SAMPLE_GAME_DIR"] == "<game-dir>"
    assert cli_out["arguments"]["server"]["env"]["SAMPLE_CLIENT_PYTHON"] == ""
