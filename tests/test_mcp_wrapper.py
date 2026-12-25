from __future__ import annotations

import asyncio
import json
import os
import sys
import types
from dataclasses import dataclass, replace
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from freefall_qa import mcp_server
from freefall_qa.mcp_server import (
    TargetOnlyBridge,
    make_stale_checker,
    register_profile_tools,
    sanitized_client_env,
)
from freefall_qa.profile import default_generic_profile


class _FakeMCP:
    def __init__(self) -> None:
        self.tools: dict[str, object] = {}

    def tool(self, name: str | None = None):
        def decorator(fn):
            self.tools[name or fn.__name__] = fn
            return fn

        return decorator


class _FakeBridge:
    def __init__(self, fail_act: bool = False, deny_list: bool = False) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.fail_act = fail_act
        self.deny_list = deny_list

    async def call(self, op: str, **kwargs):
        self.calls.append((op, kwargs))
        if op == "act" and self.fail_act:
            raise ValueError("mock denied")
        if op == "act" and self.deny_list:
            return ["denied by safety policy"]
        return {"ok": True}


def _ensure_mcp_types_stub() -> None:
    try:
        __import__("mcp.types")
        return
    except ImportError:
        pass
    mcp_mod = sys.modules.setdefault("mcp", types.ModuleType("mcp"))
    types_mod = types.ModuleType("mcp.types")

    @dataclass
    class TextContent:
        type: str
        text: str

    @dataclass
    class ImageContent:
        type: str
        data: str
        mimeType: str

    types_mod.TextContent = TextContent
    types_mod.ImageContent = ImageContent
    mcp_mod.types = types_mod
    sys.modules["mcp.types"] = types_mod


def _png_jpeg(color: tuple[int, int, int]) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def test_sanitized_client_env_strips_secrets():
    env = {
        "PATH": os.defpath,
        "OPENAI_API_KEY": "sk-dummy",
        "MY_TOKEN": "tok-dummy",
        "APP_SECRET": "sec-dummy",
        "SIGNING_KEY": "key-dummy",
        "DB_PASSWORD": "pw",
        "PASSWORD": "pw",
        "TOKEN": "tk",
        "DATABASE_URL": "postgres://x",
        "PIP_INDEX_URL": "https://example.invalid/simple",
        "AWS_ACCESS_KEY_ID": "AKIA_DUMMY",
        "SAFE_VAR": "ok",
    }
    clean = sanitized_client_env(env)
    assert clean == {"PATH": os.defpath, "SAFE_VAR": "ok"}


def test_target_only_bridge_refuses_without_active_session_or_control(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(mcp_server, "control_file_for", lambda port: tmp_path / f"control-{port}.json")

    bridge_inactive = TargetOnlyBridge(port=9999, session_active_fn=lambda: False)
    with pytest.raises(ValueError, match="ERR_FFQA_TARGET_SESSION_UNAVAILABLE"):
        asyncio.run(bridge_inactive.call("observe"))

    bridge_missing = TargetOnlyBridge(port=9999, session_active_fn=lambda: True)
    with pytest.raises(ValueError, match="ERR_FFQA_TARGET_SESSION_UNAVAILABLE"):
        asyncio.run(bridge_missing.call("observe"))


def test_make_stale_checker_grace_and_diff():
    class _Dispatch:
        ELEMENT_REF_VERBS = {"click_ref"}
        READS_ITS_FRAME = {"read"}

        @staticmethod
        def target(cmd, frame):
            return {"x": 32, "y": 32}

    @dataclass
    class _Cmd:
        verb: str
        args: dict

    @dataclass
    class _Frame:
        width: int
        height: int
        meta: dict
        t: float
        jpeg: bytes

    stale = make_stale_checker(grace_s=6.0, mean_diff_limit=14.0, dispatch_mod=_Dispatch)
    f_old = _Frame(64, 64, {"display": 0}, 0.0, _png_jpeg((10, 10, 10)))
    f_same = _Frame(64, 64, {"display": 0}, 10.0, _png_jpeg((10, 10, 10)))
    f_slight = _Frame(64, 64, {"display": 0}, 10.0, _png_jpeg((15, 15, 15)))
    f_big = _Frame(64, 64, {"display": 0}, 10.0, _png_jpeg((220, 220, 220)))

    cmd = _Cmd("click", {})
    assert stale(cmd, f_old, f_big, now=3.0) is False
    assert stale(cmd, f_old, f_same, now=10.0) is False
    assert stale(cmd, f_old, f_slight, now=10.0) is False
    assert stale(cmd, f_old, f_big, now=10.0) is True


def test_register_profile_tools_and_safety_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _ensure_mcp_types_stub()
    killed_calls: list = []
    monkeypatch.setattr(mcp_server, "kill_owned_pids", lambda owned: killed_calls.append(owned) or [])
    monkeypatch.setattr(mcp_server, "list_pids_by_name", lambda _exe: [99999])

    profile_path = tmp_path / "demo.toml"
    profile_path.write_text("", encoding="utf-8")
    base = default_generic_profile()
    profile = replace(
        base,
        target=replace(base.target, name="Demo", tool_prefix="demo", exe_name="Demo.exe"),
        freefall=replace(base.freefall, scratch_dir=str(tmp_path)),
        source_path=profile_path,
    )
    server = _FakeMCP()
    bridge = _FakeBridge()
    step = {"n": 0}

    def fake_capture(_hwnd: int):
        step["n"] += 1
        color = (20 + step["n"] * 40, 80, 120)
        return Image.new("RGB", (800, 600), color), {"source": "fake"}

    names = register_profile_tools(server, profile, bridge, capture_fn=fake_capture)
    assert len(names) == 10

    # stop_client with no owned session must never kill unrelated external PIDs.
    stop_res = server.tools["demo_stop_client"]()
    assert stop_res["killed_pids"] == []
    assert killed_calls == []

    # start_crawl refuses overriding reserved flags via extra_args.
    monkeypatch.setattr(mcp_server, "list_pids_by_name", lambda _exe: [])
    crawl_res = server.tools["demo_start_crawl"](extra_args="--output-dir bad_dir")
    assert crawl_res["ok"] is False
    assert "ERR_FFQA_RESERVED_ARG_OVERRIDE" in crawl_res["error"]
    monkeypatch.setattr(mcp_server, "list_pids_by_name", lambda _exe: [99999])

    td_path = tmp_path / "demo_textdraw_recent.json"
    td_path.write_text(
        json.dumps(
            {
                "updated_at": "2026-12-25 23:00:00",
                "hooks": {"textDraw": True},
                "count": 1,
                "items": [{"t": 1000, "text": "테스트 대사", "has_unknown_code": False}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    td_res = server.tools["demo_recent_textdraw"](10)
    assert td_res["ok"] is True
    assert td_res["items"][0]["text"] == "테스트 대사"

    find_res = server.tools["demo_log_finding"]("intro", "ok", "info", "테스트 대사", "looks good")
    assert find_res["ok"] is True
    assert find_res["record"]["textdraw_top5"] == ["테스트 대사"]

    # Stale updated_at must flag stalled even when watchdog dict is otherwise empty.
    status_path = tmp_path / "demo_client_status.json"
    status_path.write_text(
        json.dumps({"state": "streaming", "updated_at": "2020-01-01 00:00:00", "watchdog": {"same_frame_s": 0.0}}),
        encoding="utf-8",
    )
    wd = server.tools["demo_watchdog_check"]()
    assert wd["stalled"] is True

    roi_res = server.tools["demo_save_roi"](0, 0, 400, 300, "corner")
    roi_meta = json.loads(roi_res[0].text)
    assert roi_meta["ok"] is True
    assert roi_meta["size"] == [400, 300]
    assert roi_res[1].mimeType == "image/png"

    burst_res = asyncio.run(
        server.tools["demo_burst_capture"](
            steps=3,
            advance_cmd="click 400 500 left",
            complete_typing=False,
            skip_flash=False,
            label="t1",
        )
    )
    burst_meta = json.loads(burst_res[0].text)
    assert burst_meta["ok"] is True
    assert burst_meta["status"] == "completed"
    assert burst_meta["steps_captured"] == 3
    assert len(bridge.calls) == 2

    # Failing/denied act must return ok=False and status=partial.
    server_fail = _FakeMCP()
    register_profile_tools(server_fail, profile, _FakeBridge(fail_act=True), capture_fn=fake_capture)
    res_fail = asyncio.run(
        server_fail.tools["demo_burst_capture"](steps=3, complete_typing=False, skip_flash=False, label="f1")
    )
    meta_fail = json.loads(res_fail[0].text)
    assert meta_fail["ok"] is False
    assert meta_fail["status"] == "partial"

    server_deny = _FakeMCP()
    register_profile_tools(server_deny, profile, _FakeBridge(deny_list=True), capture_fn=fake_capture)
    res_deny = asyncio.run(
        server_deny.tools["demo_burst_capture"](steps=3, complete_typing=False, skip_flash=False, label="d1")
    )
    meta_deny = json.loads(res_deny[0].text)
    assert meta_deny["ok"] is False
    assert meta_deny["stopped_reason"].startswith("act_denied:")
