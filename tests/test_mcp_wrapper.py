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


def test_burst_capture_non_overwrite_and_d3d9_seq_wait(tmp_path: Path):
    import time

    _ensure_mcp_types_stub()
    profile_path = tmp_path / "demo.toml"
    profile_path.write_text("", encoding="utf-8")
    base = default_generic_profile()
    profile = replace(
        base,
        target=replace(base.target, name="Demo", tool_prefix="demo", exe_name="Demo.exe"),
        freefall=replace(base.freefall, scratch_dir=str(tmp_path)),
        source_path=profile_path,
    )

    step = {"n": 0}

    def fake_capture(_hwnd: int):
        step["n"] += 1
        return Image.new("RGB", (64, 64), (step["n"] * 50, 80, 120)), {"source": "fake"}

    server = _FakeMCP()
    register_profile_tools(server, profile, _FakeBridge(), capture_fn=fake_capture)
    r1 = asyncio.run(
        server.tools["demo_burst_capture"](steps=1, skip_flash=False, label="dup")
    )
    r2 = asyncio.run(
        server.tools["demo_burst_capture"](steps=1, skip_flash=False, label="dup")
    )
    m1 = json.loads(r1[0].text)
    m2 = json.loads(r2[0].text)
    assert m1["burst_id"] != m2["burst_id"]
    assert m1["sheet_path"] != m2["sheet_path"]
    assert Path(m1["sheet_path"]).is_file()
    assert Path(m2["sheet_path"]).is_file()
    assert "frame_seq" in m1["records"][0]
    assert m1["records"][0]["frame_seq"] is None
    assert m1["records"][0]["capture_source"] == "injected_capture"

    r_ov = asyncio.run(
        server.tools["demo_burst_capture"](steps=1, skip_flash=False, label="fixed", overwrite=True)
    )
    m_ov = json.loads(r_ov[0].text)
    assert Path(m_ov["sheet_path"]).name == "demo_burst_fixed_sheet.png"

    # D3D9 burst waits for latest_native_seq to advance past the pre-action sequence.
    d3d_dir = tmp_path / "d3d"
    d3d_dir.mkdir()
    d3d_profile = replace(
        profile,
        freefall=replace(profile.freefall, scratch_dir=str(d3d_dir)),
        capture=replace(profile.capture, mode="d3d9"),
    )
    status_path = d3d_dir / "demo_client_status.json"
    native_path = d3d_dir / "demo_latest_native.png"
    Image.new("RGB", (64, 64), (10, 20, 200)).save(native_path, format="PNG")
    status_path.write_text(
        json.dumps(
            {
                "state": "streaming",
                "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "use_d3d9_capture": True,
                "frame_seq": 1,
                "latest_native_seq": 1,
                "window": {"hwnd": 1234},
            }
        ),
        encoding="utf-8",
    )

    class _SeqBridge:
        def __init__(self) -> None:
            self._bg: list[asyncio.Task] = []

        async def call(self, op: str, **_kwargs):
            if op == "act":

                async def _bump() -> None:
                    await asyncio.sleep(0.09)
                    tmp_png = d3d_dir / "demo_latest_native.tmp.png"
                    Image.new("RGB", (64, 64), (220, 20, 10)).save(tmp_png, format="PNG")
                    os.replace(tmp_png, native_path)
                    status_path.write_text(
                        json.dumps(
                            {
                                "state": "streaming",
                                "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                "use_d3d9_capture": True,
                                "frame_seq": 2,
                                "latest_native_seq": 2,
                                "window": {"hwnd": 1234},
                            }
                        ),
                        encoding="utf-8",
                    )

                self._bg.append(asyncio.create_task(_bump()))
            return {"ok": True}

    server_d3d = _FakeMCP()
    register_profile_tools(server_d3d, d3d_profile, _SeqBridge())
    res_d3d = asyncio.run(
        server_d3d.tools["demo_burst_capture"](
            steps=2,
            advance_cmd="click 10 10 left",
            complete_typing=False,
            skip_flash=False,
            settle_max_ms=1000,
            min_wait_ms=80,
            label="d3dseq",
        )
    )
    meta_d3d = json.loads(res_d3d[0].text)
    assert meta_d3d["ok"] is True
    assert meta_d3d["steps_captured"] == 2
    assert meta_d3d["records"][0]["frame_seq"] == 1
    assert meta_d3d["records"][1]["frame_seq"] == 2
    assert meta_d3d["records"][0]["capture_source"] == "d3d9_latest_native"
    assert meta_d3d["records"][1]["capture_source"] == "d3d9_latest_native"
    assert meta_d3d["records"][0]["frame_sig"] != meta_d3d["records"][1]["frame_sig"]


def test_burst_capture_collision_retry_typing_stale_and_legacy_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import time

    _ensure_mcp_types_stub()
    profile_path = tmp_path / "demo.toml"
    profile_path.write_text("", encoding="utf-8")
    base = default_generic_profile()
    profile = replace(
        base,
        target=replace(base.target, name="Demo", tool_prefix="demo", exe_name="Demo.exe"),
        freefall=replace(base.freefall, scratch_dir=str(tmp_path)),
        source_path=profile_path,
    )

    # 1) overwrite=False retries burst_id on collision instead of overwriting existing proof.
    col_dir = tmp_path / "col"
    col_dir.mkdir()
    col_profile = replace(profile, freefall=replace(profile.freefall, scratch_dir=str(col_dir)))
    fixed_ts = "20261226T070000"
    monkeypatch.setattr(mcp_server.time, "strftime", lambda fmt, *_a: fixed_ts if fmt == "%Y%m%dT%H%M%S" else "2026-12-26 07:00:00")

    class _FakeUUID:
        def __init__(self, hx: str) -> None:
            self.hex = hx

    uuids = iter([_FakeUUID("aaaaaa111111"), _FakeUUID("bbbbbb222222")])
    monkeypatch.setattr(mcp_server.uuid, "uuid4", lambda: next(uuids))
    # Simulate only a lingering _02.png for the first candidate (no _01.png or _sheet.png).
    existing_second = col_dir / f"demo_burst_dup_{fixed_ts}_aaaaaa_02.png"
    existing_second.write_bytes(b"original-proof")

    server_col = _FakeMCP()
    register_profile_tools(
        server_col,
        col_profile,
        _FakeBridge(),
        capture_fn=lambda _hwnd: (Image.new("RGB", (64, 64), (10, 40, 90)), {"source": "fake"}),
    )
    res_col = asyncio.run(server_col.tools["demo_burst_capture"](steps=1, skip_flash=False, label="dup"))
    meta_col = json.loads(res_col[0].text)
    assert meta_col["ok"] is True
    assert meta_col["burst_id"] == f"{fixed_ts}_bbbbbb"
    assert existing_second.read_bytes() == b"original-proof"
    monkeypatch.undo()

    def _write_status(path: Path, payload: dict) -> None:
        payload = dict(payload)
        payload["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        path.write_text(json.dumps(payload), encoding="utf-8")

    def _save_native(path: Path, color: tuple[int, int, int]) -> None:
        tmp_png = path.with_name(f".{path.name}.tmp.png")
        Image.new("RGB", (64, 64), color).save(tmp_png, format="PNG")
        os.replace(tmp_png, path)

    # 2) complete_typing=True with stale native frame must NOT send a double-click.
    stale_dir = tmp_path / "stale"
    stale_dir.mkdir()
    stale_profile = replace(
        profile,
        freefall=replace(profile.freefall, scratch_dir=str(stale_dir)),
        capture=replace(profile.capture, mode="d3d9"),
    )
    stale_status = stale_dir / "demo_client_status.json"
    stale_native = stale_dir / "demo_latest_native.png"
    _save_native(stale_native, (20, 40, 120))
    _write_status(
        stale_status,
        {
            "state": "streaming",
            "use_d3d9_capture": True,
            "latest_native_seq": 1,
            "latest_native_input_gen": 0,
            "window": {"hwnd": 1234},
        },
    )
    stale_bridge = _FakeBridge()
    server_stale = _FakeMCP()
    register_profile_tools(server_stale, stale_profile, stale_bridge)
    res_stale = asyncio.run(
        server_stale.tools["demo_burst_capture"](
            steps=2,
            advance_cmd="click 10 10 left",
            complete_typing=True,
            skip_flash=False,
            settle_max_ms=200,
            min_wait_ms=80,
            label="stale",
        )
    )
    meta_stale = json.loads(res_stale[0].text)
    assert meta_stale["ok"] is True
    assert meta_stale["stopped_reason"] == "native_frame_stale"
    assert meta_stale["completion_status"] == "native_frame_stale"
    assert meta_stale["typing_completes"] == 0
    assert len(stale_bridge.calls) == 1

    # 3) complete_typing=True with advancing input_gen and changing frames triggers the second click.
    typ_dir = tmp_path / "typing"
    typ_dir.mkdir()
    typ_profile = replace(
        profile,
        freefall=replace(profile.freefall, scratch_dir=str(typ_dir)),
        capture=replace(profile.capture, mode="d3d9"),
    )
    typ_status = typ_dir / "demo_client_status.json"
    typ_native = typ_dir / "demo_latest_native.png"
    _save_native(typ_native, (10, 10, 10))
    _write_status(
        typ_status,
        {
            "state": "streaming",
            "use_d3d9_capture": True,
            "latest_native_seq": 1,
            "latest_native_input_gen": 0,
            "window": {"hwnd": 1234},
        },
    )

    class _TypingBridge:
        def __init__(self) -> None:
            self.act_count = 0

        async def call(self, op: str, **_kwargs):
            if op == "act":
                self.act_count += 1
                if self.act_count == 1:

                    async def _step1() -> None:
                        await asyncio.sleep(0.02)
                        _save_native(typ_native, (90, 90, 90))
                        _write_status(
                            typ_status,
                            {
                                "state": "streaming",
                                "use_d3d9_capture": True,
                                "latest_native_seq": 2,
                                "latest_native_input_gen": 1,
                                "window": {"hwnd": 1234},
                            },
                        )
                        await asyncio.sleep(0.26)
                        _save_native(typ_native, (160, 160, 160))
                        _write_status(
                            typ_status,
                            {
                                "state": "streaming",
                                "use_d3d9_capture": True,
                                "latest_native_seq": 3,
                                "latest_native_input_gen": 1,
                                "window": {"hwnd": 1234},
                            },
                        )

                    asyncio.create_task(_step1())
                elif self.act_count == 2:

                    async def _step2() -> None:
                        await asyncio.sleep(0.04)
                        _save_native(typ_native, (240, 240, 240))
                        _write_status(
                            typ_status,
                            {
                                "state": "streaming",
                                "use_d3d9_capture": True,
                                "latest_native_seq": 4,
                                "latest_native_input_gen": 2,
                                "window": {"hwnd": 1234},
                            },
                        )

                    asyncio.create_task(_step2())
            return {"ok": True}

    typ_bridge = _TypingBridge()
    server_typ = _FakeMCP()
    register_profile_tools(server_typ, typ_profile, typ_bridge)
    res_typ = asyncio.run(
        server_typ.tools["demo_burst_capture"](
            steps=2,
            advance_cmd="click 10 10 left",
            complete_typing=True,
            skip_flash=False,
            settle_max_ms=1000,
            min_wait_ms=80,
            label="typing",
        )
    )
    meta_typ = json.loads(res_typ[0].text)
    assert meta_typ["ok"] is True
    assert meta_typ["typing_completes"] == 1
    assert typ_bridge.act_count == 2
    assert meta_typ["steps_captured"] == 2
    assert meta_typ["records"][1]["fresh"] is True

    # 4) Legacy status without latest_native_seq/input_gen returns immediately with fresh=None.
    leg_dir = tmp_path / "legacy"
    leg_dir.mkdir()
    leg_profile = replace(
        profile,
        freefall=replace(profile.freefall, scratch_dir=str(leg_dir)),
        capture=replace(profile.capture, mode="d3d9"),
    )
    leg_status = leg_dir / "demo_client_status.json"
    leg_native = leg_dir / "demo_latest_native.png"
    _save_native(leg_native, (50, 80, 110))
    _write_status(leg_status, {"state": "streaming", "use_d3d9_capture": True, "window": {"hwnd": 1234}})
    server_leg = _FakeMCP()
    register_profile_tools(server_leg, leg_profile, _FakeBridge())
    res_leg = asyncio.run(
        server_leg.tools["demo_burst_capture"](
            steps=2,
            advance_cmd="click 10 10 left",
            complete_typing=False,
            skip_flash=False,
            stop_on_unchanged=False,
            settle_max_ms=300,
            min_wait_ms=80,
            label="leg",
        )
    )
    meta_leg = json.loads(res_leg[0].text)
    assert meta_leg["ok"] is True
    assert meta_leg["records"][0]["fresh"] is None
    assert meta_leg["records"][1]["fresh"] is None


def test_burst_capture_r2_freshness_guards(tmp_path: Path):
    import base64
    import time

    _ensure_mcp_types_stub()
    profile_path = tmp_path / "demo.toml"
    profile_path.write_text("", encoding="utf-8")
    base = default_generic_profile()

    def _write_status(path: Path, payload: dict) -> None:
        payload = dict(payload)
        payload["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        path.write_text(json.dumps(payload), encoding="utf-8")

    def _save_native(path: Path, color: tuple[int, int, int]) -> None:
        tmp_png = path.with_name(f".{path.name}.tmp.png")
        Image.new("RGB", (64, 64), color).save(tmp_png, format="PNG")
        os.replace(tmp_png, path)

    def _make_d3d_profile(subdir: str):
        d = tmp_path / subdir
        d.mkdir()
        p = replace(
            base,
            target=replace(base.target, name="Demo", tool_prefix="demo", exe_name="Demo.exe"),
            freefall=replace(base.freefall, scratch_dir=str(d)),
            capture=replace(base.capture, mode="d3d9"),
            source_path=profile_path,
        )
        return d, p, d / "demo_client_status.json", d / "demo_latest_native.png"

    # R2-01: fresh_a=True, fresh_b=False, sig_a != sig_b must NOT send a second click.
    _, p1, st1, nat1 = _make_d3d_profile("r2_01")
    _save_native(nat1, (10, 10, 10))
    _write_status(
        st1,
        {"state": "streaming", "use_d3d9_capture": True, "latest_native_seq": 1, "latest_native_input_gen": 0, "window": {"hwnd": 1234}},
    )

    class _StaleBBridge:
        def __init__(self) -> None:
            self.act_count = 0

        async def call(self, op: str, **_kw):
            if op == "act":
                self.act_count += 1

                async def _update() -> None:
                    await asyncio.sleep(0.02)
                    _save_native(nat1, (90, 90, 90))
                    _write_status(
                        st1,
                        {"state": "streaming", "use_d3d9_capture": True, "latest_native_seq": 2, "latest_native_input_gen": 1, "window": {"hwnd": 1234}},
                    )
                    await asyncio.sleep(0.16)
                    # Replace PNG without advancing seq so img_b times out stale with a different sig.
                    _save_native(nat1, (190, 190, 190))

                asyncio.create_task(_update())
            return {"ok": True}

    b1 = _StaleBBridge()
    srv1 = _FakeMCP()
    register_profile_tools(srv1, p1, b1)
    r1 = asyncio.run(
        srv1.tools["demo_burst_capture"](
            steps=2,
            advance_cmd="click 10 10 left",
            complete_typing=True,
            skip_flash=False,
            settle_max_ms=500,
            min_wait_ms=80,
            label="r201",
        )
    )
    m1 = json.loads(r1[0].text)
    assert b1.act_count == 1
    assert m1["typing_completes"] == 0

    # R2-02: Missing or corrupt latest_native_input_gen must NOT downgrade to seq-only fresh=True.
    for tag, bad_payload in (
        ("r2_02_missing", {"state": "streaming", "use_d3d9_capture": True, "latest_native_seq": 101, "window": {"hwnd": 1234}}),
        ("r2_02_corrupt", {"state": "streaming", "use_d3d9_capture": True, "latest_native_seq": 101, "latest_native_input_gen": "bad", "window": {"hwnd": 1234}}),
    ):
        _, p2, st2, nat2 = _make_d3d_profile(tag)
        _save_native(nat2, (20, 40, 80))
        _write_status(
            st2,
            {"state": "streaming", "use_d3d9_capture": True, "latest_native_seq": 100, "latest_native_input_gen": 7, "window": {"hwnd": 1234}},
        )

        class _DropGenBridge:
            def __init__(self, target_st: Path, target_nat: Path, payload: dict) -> None:
                self._st = target_st
                self._nat = target_nat
                self._payload = payload

            async def call(self, op: str, **_kw):
                if op == "act":

                    async def _upd() -> None:
                        await asyncio.sleep(0.02)
                        _save_native(self._nat, (220, 40, 80))
                        _write_status(self._st, self._payload)

                    asyncio.create_task(_upd())
                return {"ok": True}

        srv2 = _FakeMCP()
        register_profile_tools(srv2, p2, _DropGenBridge(st2, nat2, bad_payload))
        r2 = asyncio.run(
            srv2.tools["demo_burst_capture"](
                steps=2,
                advance_cmd="click 10 10 left",
                complete_typing=False,
                skip_flash=False,
                settle_max_ms=250,
                min_wait_ms=80,
                label=tag,
            )
        )
        m2 = json.loads(r2[0].text)
        assert m2["stopped_reason"] == "native_frame_stale"
        assert m2["completion_status"] == "native_frame_stale"

    # Opus N-2: Non-input advance_cmd ("wait 50") verifies seq advance without requiring input_gen bump.
    _, p3, st3, nat3 = _make_d3d_profile("n2_wait")
    _save_native(nat3, (30, 60, 90))
    _write_status(
        st3,
        {"state": "streaming", "use_d3d9_capture": True, "latest_native_seq": 1, "latest_native_input_gen": 3, "window": {"hwnd": 1234}},
    )

    class _WaitBridge:
        async def call(self, op: str, **_kw):
            if op == "act":

                async def _upd() -> None:
                    await asyncio.sleep(0.02)
                    _save_native(nat3, (210, 120, 30))
                    _write_status(
                        st3,
                        {"state": "streaming", "use_d3d9_capture": True, "latest_native_seq": 2, "latest_native_input_gen": 3, "window": {"hwnd": 1234}},
                    )

                asyncio.create_task(_upd())
            return {"ok": True}

    srv3 = _FakeMCP()
    register_profile_tools(srv3, p3, _WaitBridge())
    r3 = asyncio.run(
        srv3.tools["demo_burst_capture"](
            steps=2,
            advance_cmd="wait 50",
            complete_typing=False,
            skip_flash=False,
            settle_max_ms=400,
            min_wait_ms=80,
            label="waitseq",
        )
    )
    m3 = json.loads(r3[0].text)
    assert m3["ok"] is True
    assert m3["steps_captured"] == 2
    assert m3["records"][1]["fresh"] is True

    # R2-03: skip_flash re-capture falling back to freefall_observe clears frame_seq and fresh.
    _, p4, st4, nat4 = _make_d3d_profile("r2_03")
    _save_native(nat4, (128, 128, 128))
    _write_status(
        st4,
        {"state": "streaming", "use_d3d9_capture": True, "latest_native_seq": 5, "latest_native_input_gen": 2, "window": {"hwnd": 1234}},
    )
    obs_jpeg_b64 = base64.b64encode(_png_jpeg((20, 200, 40))).decode("ascii")

    class _ObserveBridge:
        async def call(self, op: str, **_kw):
            if op == "observe":
                return {"jpeg": obs_jpeg_b64}
            return {"ok": True}

    async def _run_flash_fallback():
        async def _drop_native() -> None:
            await asyncio.sleep(0.10)
            nat4.unlink(missing_ok=True)

        asyncio.create_task(_drop_native())
        return await srv4.tools["demo_burst_capture"](steps=1, skip_flash=True, label="flashfb")

    srv4 = _FakeMCP()
    register_profile_tools(srv4, p4, _ObserveBridge())
    r4 = asyncio.run(_run_flash_fallback())
    m4 = json.loads(r4[0].text)
    assert m4["ok"] is True
    assert m4["records"][0]["capture_source"] == "freefall_observe"
    assert m4["records"][0]["frame_seq"] is None
    assert m4["records"][0]["fresh"] is None


def test_d3d9_degraded_save_roi_fails_closed_and_watchdog_reports_degraded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import time

    _ensure_mcp_types_stub()
    profile_path = tmp_path / "demo.toml"
    profile_path.write_text("", encoding="utf-8")
    scratch_dir = tmp_path / "scratch"
    scratch_dir.mkdir()
    status_path = scratch_dir / "demo_client_status.json"
    native_path = scratch_dir / "demo_latest_native.png"
    Image.new("RGB", (64, 64), (255, 255, 255)).save(native_path, format="PNG")

    base = default_generic_profile()
    profile = replace(
        base,
        target=replace(base.target, name="Demo", tool_prefix="demo", exe_name="Demo.exe"),
        freefall=replace(base.freefall, scratch_dir=str(scratch_dir)),
        capture=replace(base.capture, mode="auto"),
        source_path=profile_path,
    )

    cap_req = {"pending": True, "inFlight": False, "seq": 24, "done": False, "ok": False, "error": None}

    class _FakeProc:
        pid = 5555

        def __init__(self, *_a, **_kw) -> None:
            status_path.write_text(
                json.dumps(
                    {
                        "state": "streaming",
                        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "use_d3d9_capture": True,
                        "d3d9_capture_degraded": True,
                        "d3d9_last_error": "RuntimeError: ERR_FFQA_D3D9_CAPTURE_TIMEOUT: seq=24",
                        "frame_seq": 30,
                        "window": {"hwnd": 1234},
                        "watchdog": {"frame_sig": "880a816e0f62", "same_frame_s": 2.0},
                        "frida": {"counts": {"textDraw": 0}, "captureReq": cap_req},
                    }
                ),
                encoding="utf-8",
            )

        @staticmethod
        def poll():
            return None

        @staticmethod
        def terminate():
            return None

        @staticmethod
        def kill():
            return None

        @staticmethod
        def wait(timeout=None):
            return 0

    pids_calls = {"n": 0}

    def _fake_pids(_exe: str):
        pids_calls["n"] += 1
        return [] if pids_calls["n"] == 1 else [4242]

    monkeypatch.setattr(mcp_server, "list_pids_by_name", _fake_pids)
    monkeypatch.setattr(mcp_server.subprocess, "Popen", _FakeProc)

    server = _FakeMCP()
    register_profile_tools(server, profile, _FakeBridge())
    launch_res = server.tools["demo_launch_client"]("background")
    assert launch_res["ok"] is True

    # save_roi must fail closed instead of returning a fallback white image labeled d3d9_latest_native.
    roi_res = server.tools["demo_save_roi"](0, 0, 64, 64, "deg")
    roi_meta = json.loads(roi_res[0].text)
    assert roi_meta["ok"] is False
    assert roi_meta["error"] == "d3d9_capture_degraded"

    wd = server.tools["demo_watchdog_check"]()
    assert wd["health"] == "degraded"
    assert wd["stalled"] is True
    assert wd["stall_reason"] == "d3d9_capture_degraded"
    assert wd["d3d9_capture_degraded"] is True
    assert wd["capture_req"] == cap_req

    server.tools["demo_stop_client"]()
