from __future__ import annotations

import json
from pathlib import Path

import pytest

from freefall_qa.profile import default_generic_profile, load_profile, profile_from_dict, validate_profile

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_load_generic_profile_valid():
    profile = load_profile(REPO_ROOT / "profiles" / "generic_win32.toml")
    assert profile.target.tool_prefix == "qa"
    assert profile.capture.mode == "auto"
    assert isinstance(validate_profile(profile), list)


def test_load_d3d9_example_profile_valid():
    profile = load_profile(REPO_ROOT / "profiles" / "examples" / "d3d9_game.toml")
    assert profile.target.tool_prefix == "d3d9_sample"
    assert profile.target.exe_name == "SampleGame.exe"
    assert profile.logical_size == (800, 600)
    assert profile.text.decoder == "glyph_registry"
    assert profile.frida.enabled is False
    assert profile.frida.extra_config["mouse_x_offset"] == 0
    assert profile.frida.extra_config["mouse_y_offset"] == 0
    assert profile.frida.extra_config["mouse_moved_offset"] == 0
    adapter = profile.resolved_adapter_path()
    assert adapter is not None and adapter.is_file()


def test_env_expansion_and_undefined_var_does_not_escape_to_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FFQA_TEST_DIR", str(tmp_path / "game"))
    monkeypatch.delenv("FFQA_UNSET_DIR", raising=False)
    cfg_path = tmp_path / "custom.json"
    cfg_path.write_text(
        json.dumps(
            {
                "target": {
                    "name": "Custom App",
                    "tool_prefix": "custom_app",
                    "exe_name": "Custom.exe",
                    "game_dir": "${FFQA_TEST_DIR}",
                    "logical_width": 1280,
                    "logical_height": 720,
                },
                "freefall": {"port": 9001, "scratch_dir": "${FFQA_UNSET_DIR}/scratch"},
                "frida": {"adapter_script": "adapters/demo.js"},
            }
        ),
        encoding="utf-8",
    )
    profile = load_profile(cfg_path)
    assert profile.resolved_game_dir() == (tmp_path / "game").resolve()
    assert profile.resolved_scratch_dir() == (tmp_path / "scratch" / "custom_app").resolve()
    assert profile.resolved_adapter_path() == (tmp_path / "adapters" / "demo.js").resolve()
    warnings = validate_profile(profile)
    assert any("adapter_script not found" in w for w in warnings)


def test_strict_frida_default_bool_and_unknown_key():
    p = profile_from_dict({"target": {"name": "Minimal", "tool_prefix": "min_app"}})
    assert p.frida.enabled is False

    with pytest.raises(ValueError, match="must be a boolean"):
        profile_from_dict(
            {"target": {"name": "BadBool", "tool_prefix": "bad"}, "frida": {"enabled": "false"}}
        )

    with pytest.raises(ValueError, match="unknown key"):
        profile_from_dict(
            {"target": {"name": "Typo", "tool_prefix": "bad"}, "frida": {"enable": False}}
        )


@pytest.mark.parametrize(
    "mutator",
    [
        lambda d: d["target"].update({"tool_prefix": "Bad-Prefix"}),
        lambda d: d["freefall"].update({"port": 80}),
        lambda d: d["capture"].update({"mode": "vulkan"}),
        lambda d: d["text"].update({"decoder": "latin99"}),
        lambda d: d["lint"].update({"untranslated_regex": "[unclosed"}),
        lambda d: d["crawler"].update({"roi_boxes": [[0.8, 0.2, 0.2, 0.8]]}),
    ],
)
def test_invalid_profile_raises(tmp_path: Path, mutator):
    data = {
        "target": {"name": "Broken", "tool_prefix": "ok"},
        "freefall": {"port": 8770},
        "capture": {"mode": "auto"},
        "text": {"decoder": "cp949"},
        "lint": {"untranslated_regex": "abc"},
        "crawler": {"roi_boxes": [[0.1, 0.1, 0.9, 0.9]]},
    }
    mutator(data)
    cfg = tmp_path / "bad.json"
    cfg.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="ERR_FFQA_PROFILE_INVALID"):
        load_profile(cfg)


def test_default_generic_profile():
    p = default_generic_profile()
    assert p.target.tool_prefix == "qa"
    assert p.frida.enabled is False
    assert validate_profile(p)
