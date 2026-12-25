from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from freefall_qa.capture import (
    build_contact_sheet,
    build_contact_sheets,
    capture_window_d3d9,
    frame_signature,
    image_stats,
    mean_image_diff,
    roi_changed_px,
    save_roi_png,
    to_freefall_jpeg,
)


def _sample_image(color=(40, 80, 120), rect=(100, 100, 300, 260), rect_color=(240, 220, 80)):
    im = Image.new("RGB", (800, 600), color)
    draw = ImageDraw.Draw(im)
    draw.rectangle(rect, fill=rect_color)
    return im


def test_frame_signature_noise_tolerance_and_change():
    im1 = _sample_image()
    im2 = _sample_image(color=(41, 81, 121))  # minor noise inside same quantization bucket
    im3 = _sample_image(color=(220, 20, 20), rect=(400, 300, 750, 550))
    assert frame_signature(im1) == frame_signature(im2)
    assert frame_signature(im1) != frame_signature(im3)


def test_image_stats_and_diffs():
    black = Image.new("RGB", (100, 100), (0, 0, 0))
    st = image_stats(black)
    assert st["mean"] == 0.0
    assert st["non_black_ratio"] == 0.0

    im_a = _sample_image()
    im_b = _sample_image(rect=(100, 480, 600, 560), rect_color=(255, 255, 255))
    assert mean_image_diff(im_a, im_a) == 0.0
    assert mean_image_diff(im_a, im_b) > 10.0
    changed = roi_changed_px(im_a, im_b, ((0.09, 0.78, 0.87, 0.94),))
    assert changed > 0
    unchanged = roi_changed_px(im_a, im_a, ((0.09, 0.78, 0.87, 0.94),))
    assert unchanged == 0


def test_to_freefall_jpeg_and_save_roi_mapping(tmp_path: Path):
    im = Image.new("RGB", (1600, 1200), (10, 20, 30))
    jpeg_bytes = to_freefall_jpeg(im, size=(800, 600), quality=70)
    with Image.open(BytesIO(jpeg_bytes)) as decoded:
        assert decoded.size == (800, 600)

    out_png = tmp_path / "roi.png"
    meta = save_roi_png(im, 100, 150, 200, 100, out_png, logical_size=(800, 600))
    assert meta["native_box"] == [200, 300, 600, 500]
    assert meta["size"] == [400, 200]
    assert out_png.is_file()


def test_contact_sheet_builders(tmp_path: Path):
    paths: list[Path] = []
    for i in range(1, 10):
        p = tmp_path / f"scene_{i:02d}.png"
        _sample_image(color=(20 * i, 60, 120)).save(p, format="PNG")
        paths.append(p)

    single = tmp_path / "single.png"
    meta = build_contact_sheet(paths[:3], single, cols=2, thumb_w=200)
    assert meta["size"] == [400, 300]
    assert meta["rows"] == 2
    assert single.is_file()

    with pytest.raises(ValueError, match="ERR_FFQA_SHEET_EMPTY"):
        build_contact_sheet([], tmp_path / "empty.png")

    sheets = build_contact_sheets(
        [(idx, p) for idx, p in enumerate(paths, 1)],
        tmp_path / "sheets",
        label="demo",
        per_sheet=4,
        cols=2,
        thumb_w=240,
        file_prefix="ffqa_test",
    )
    assert len(sheets) == 3
    assert sheets[0]["scene_range"] == [1, 4]
    assert sheets[2]["scene_range"] == [9, 9]
    assert Path(sheets[0]["path"]).is_file()


def test_capture_window_d3d9_timeout_cancels_pending_request(tmp_path: Path):
    cancelled: list[int] = []

    class _FakeExports:
        @staticmethod
        def request_frame_capture(_out_path: str):
            return {"ok": True, "busy": False, "seq": 24}

        @staticmethod
        def poll_frame_capture():
            return {"seq": 24, "done": False, "pending": True, "inFlight": False, "error": None}

        @staticmethod
        def cancel_frame_capture(seq: int):
            cancelled.append(seq)
            return {"ok": True, "cleared": True, "seq": seq}

    class _FakeScript:
        exports_sync = _FakeExports()

    with pytest.raises(RuntimeError, match=r"ERR_FFQA_D3D9_CAPTURE_TIMEOUT: seq=24 .*pending=True inFlight=False"):
        capture_window_d3d9(_FakeScript(), tmp_path / "live.raw", timeout_s=0.05)
    assert cancelled == [24]
