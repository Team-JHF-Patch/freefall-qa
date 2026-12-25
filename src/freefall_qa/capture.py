"""Background-safe capture, image diffing, ROI cropping, and contact-sheet builders."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import hashlib
import math
import os
import struct
import time
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageStat

PW_RENDERFULLCONTENT = 2

if os.name == "nt":
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def frame_signature(img: Image.Image) -> str:
    """Compute a noise-tolerant quantized thumbnail hash for stall detection."""
    small = img.convert("L").resize((16, 12), Image.Resampling.BILINEAR)
    quantized = bytes(b >> 4 for b in small.tobytes())
    return hashlib.md5(quantized).hexdigest()[:12]


def image_stats(img: Image.Image) -> dict:
    """Return dimensions, mean/stddev luminance, and non-black ratio."""
    rgb = img.convert("RGB")
    stat = ImageStat.Stat(rgb)
    mean = sum(stat.mean) / 3.0
    std = sum(stat.stddev) / 3.0
    small = rgb.resize((160, 120), Image.Resampling.BILINEAR)
    data = small.tobytes()
    total_px = len(data) // 3
    non_black = 0
    for i in range(0, len(data), 3):
        if data[i] > 5 or data[i + 1] > 5 or data[i + 2] > 5:
            non_black += 1
    return {
        "width": rgb.width,
        "height": rgb.height,
        "mean": round(mean, 2),
        "std": round(std, 2),
        "non_black_ratio": round(non_black / total_px, 4) if total_px else 0.0,
    }


def mean_image_diff(img_a: Image.Image, img_b: Image.Image) -> float:
    """Compute average per-channel absolute pixel difference between two images."""
    a = img_a.convert("RGB")
    b = img_b.convert("RGB")
    if a.size != b.size:
        b = b.resize(a.size, Image.Resampling.BILINEAR)
    diff = ImageChops.difference(a, b)
    stat = ImageStat.Stat(diff)
    return float(sum(stat.mean) / 3.0)


def roi_changed_px(
    img_a: Image.Image,
    img_b: Image.Image,
    roi_boxes: tuple[tuple[float, float, float, float], ...] | list[tuple[float, float, float, float]],
    thresh: int = 30,
) -> int:
    """Count changed pixels across normalized (x0, y0, x1, y1) ROI boxes."""
    a = img_a.convert("RGB")
    b = img_b.convert("RGB")
    if a.size != b.size:
        b = b.resize(a.size, Image.Resampling.BILINEAR)
    w, h = a.size
    total = 0
    for x0f, y0f, x1f, y1f in roi_boxes:
        box = (round(w * x0f), round(h * y0f), round(w * x1f), round(h * y1f))
        if box[2] <= box[0] or box[3] <= box[1]:
            continue
        diff = ImageChops.difference(a.crop(box), b.crop(box)).convert("L")
        hist = diff.point(lambda v: 255 if v > thresh else 0).histogram()
        total += int(hist[255])
    return total


def _get_dpi_scale(u32, hwnd: int) -> tuple[float, int, int]:
    """Compute monitor-to-window DPI ratio for DPI-unaware PrintWindow surfaces."""
    win_dpi = 96
    mon_dpi = 96
    try:
        u32.GetDpiForWindow.argtypes = [wt.HWND]
        u32.GetDpiForWindow.restype = wt.UINT
        win_dpi = int(u32.GetDpiForWindow(wt.HWND(hwnd))) or 96
    except Exception:
        win_dpi = 96
    try:
        u32.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
        u32.MonitorFromWindow.restype = wt.HMONITOR
        hmon = u32.MonitorFromWindow(wt.HWND(hwnd), wt.DWORD(2))
        if hmon:
            shcore = ctypes.WinDLL("shcore", use_last_error=True)
            shcore.GetDpiForMonitor.argtypes = [
                wt.HMONITOR,
                ctypes.c_int,
                ctypes.POINTER(wt.UINT),
                ctypes.POINTER(wt.UINT),
            ]
            shcore.GetDpiForMonitor.restype = ctypes.c_long
            dx = wt.UINT(0)
            dy = wt.UINT(0)
            hr = shcore.GetDpiForMonitor(wt.HMONITOR(hmon), 0, ctypes.byref(dx), ctypes.byref(dy))
            if hr == 0 and dx.value > 0:
                mon_dpi = int(dx.value)
    except Exception:
        mon_dpi = win_dpi
    scale = (mon_dpi / win_dpi) if (win_dpi > 0 and mon_dpi > win_dpi) else 1.0
    return scale, win_dpi, mon_dpi


def capture_window_pw(hwnd: int, pw_flag: int = PW_RENDERFULLCONTENT) -> tuple[Image.Image, dict]:
    """Capture the client area of `hwnd` even when occluded by other windows."""
    if os.name != "nt":
        raise RuntimeError("ERR_FFQA_CAP_PLATFORM: PrintWindow capture requires Windows")
    import win32gui
    import win32ui

    u32 = ctypes.WinDLL("user32", use_last_error=True)
    u32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    u32.GetWindowRect.restype = wt.BOOL
    u32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    u32.GetClientRect.restype = wt.BOOL
    u32.ClientToScreen.argtypes = [wt.HWND, ctypes.POINTER(wt.POINT)]
    u32.ClientToScreen.restype = wt.BOOL
    u32.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
    u32.PrintWindow.restype = wt.BOOL

    wrect = wt.RECT()
    crect = wt.RECT()
    if not u32.GetWindowRect(wt.HWND(hwnd), ctypes.byref(wrect)):
        raise RuntimeError(f"ERR_FFQA_CAP_WRECT: hwnd={hwnd} err={ctypes.get_last_error()}")
    if not u32.GetClientRect(wt.HWND(hwnd), ctypes.byref(crect)):
        raise RuntimeError(f"ERR_FFQA_CAP_CRECT: hwnd={hwnd} err={ctypes.get_last_error()}")

    ww, wh = wrect.right - wrect.left, wrect.bottom - wrect.top
    cw, ch = crect.right - crect.left, crect.bottom - crect.top
    if ww <= 0 or wh <= 0 or cw <= 0 or ch <= 0:
        raise RuntimeError(f"ERR_FFQA_CAP_SIZE: win={ww}x{wh} client={cw}x{ch}")

    flag_int = int(pw_flag)
    client_only = (flag_int & 0x1) == 1
    cap_w, cap_h = (cw, ch) if client_only else (ww, wh)

    scale, win_dpi, mon_dpi = _get_dpi_scale(u32, hwnd)
    if client_only:
        dx, dy = 0, 0
    else:
        pt = wt.POINT(0, 0)
        u32.ClientToScreen(wt.HWND(hwnd), ctypes.byref(pt))
        dx = max(0, pt.x - wrect.left)
        dy = max(0, pt.y - wrect.top)

    hwnd_dc = None
    mfc_dc = None
    save_dc = None
    bmp = None
    old_bmp = None
    try:
        hwnd_dc = win32gui.GetWindowDC(hwnd)
        mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
        save_dc = mfc_dc.CreateCompatibleDC()
        bmp = win32ui.CreateBitmap()
        bmp.CreateCompatibleBitmap(mfc_dc, cap_w, cap_h)
        old_bmp = save_dc.SelectObject(bmp)
        res = u32.PrintWindow(wt.HWND(hwnd), wt.HDC(save_dc.GetSafeHdc()), wt.UINT(flag_int))
        if not res:
            raise RuntimeError(f"ERR_FFQA_PRINTWINDOW_FAILED: hwnd={hwnd} err={ctypes.get_last_error()}")
        bmp_info = bmp.GetInfo()
        bmp_bits = bmp.GetBitmapBits(True)
        full_img = Image.frombuffer(
            "RGB",
            (bmp_info["bmWidth"], bmp_info["bmHeight"]),
            bmp_bits,
            "raw",
            "BGRX",
            0,
            1,
        ).copy()
    finally:
        if save_dc is not None and old_bmp is not None:
            try:
                save_dc.SelectObject(old_bmp)
            except Exception:
                pass
        if bmp is not None:
            try:
                win32gui.DeleteObject(bmp.GetHandle())
            except Exception:
                pass
        if save_dc is not None:
            try:
                save_dc.DeleteDC()
            except Exception:
                pass
        if mfc_dc is not None:
            try:
                mfc_dc.DeleteDC()
            except Exception:
                pass
        if hwnd_dc is not None:
            try:
                win32gui.ReleaseDC(hwnd, hwnd_dc)
            except Exception:
                pass

    x0 = max(0, min(round(dx / scale), full_img.width - 1))
    y0 = max(0, min(round(dy / scale), full_img.height - 1))
    x1 = max(x0 + 1, min(round((dx + cw) / scale), full_img.width))
    y1 = max(y0 + 1, min(round((dy + ch) / scale), full_img.height))
    client_img = full_img.crop((x0, y0, x1, y1))
    meta = {
        "source": "printwindow",
        "pw_flag": flag_int,
        "client_only": client_only,
        "raw_window_size": [ww, wh],
        "client_size": [cw, ch],
        "dpi_scale": round(scale, 3),
        "win_dpi": win_dpi,
        "mon_dpi": mon_dpi,
        "crop_box": [x0, y0, x1, y1],
        **image_stats(client_img),
    }
    return client_img, meta


def capture_window_d3d9(frida_script, raw_path: Path, timeout_s: float = 2.0) -> tuple[Image.Image, dict]:
    """Capture the D3D9 backbuffer directly via the Frida main-thread capture hook."""
    raw_path = Path(raw_path).resolve()
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    req = frida_script.exports_sync.request_frame_capture(str(raw_path))
    if isinstance(req, dict) and req.get("busy"):
        raise RuntimeError(f"ERR_FFQA_D3D9_CAPTURE_BUSY: seq={req.get('seq')}")
    target_seq = int(req.get("seq") or 0)
    deadline = time.monotonic() + float(timeout_s)
    res = None
    last_polled = None
    while time.monotonic() < deadline:
        polled = frida_script.exports_sync.poll_frame_capture()
        last_polled = polled
        if polled and int(polled.get("seq") or 0) == target_seq and polled.get("done"):
            res = polled
            break
        time.sleep(0.015)
    if res is None:
        # Clear pending requests on timeout so subsequent frames do not stick at CAPTURE_BUSY.
        cancel_fn = getattr(frida_script.exports_sync, "cancel_frame_capture", None)
        if callable(cancel_fn):
            try:
                cancel_fn(target_seq)
            except Exception:
                pass
        lp = last_polled if isinstance(last_polled, dict) else {}
        raise RuntimeError(
            f"ERR_FFQA_D3D9_CAPTURE_TIMEOUT: seq={target_seq} "
            f"pending={lp.get('pending')} inFlight={lp.get('inFlight')} err={lp.get('error')}"
        )
    if not res.get("ok"):
        raise RuntimeError(f"ERR_FFQA_D3D9_CAPTURE_FAILED: {res.get('error')}")

    data = raw_path.read_bytes()
    if len(data) < 16:
        raise RuntimeError(f"ERR_FFQA_D3D9_CAPTURE_TRUNCATED: size={len(data)}")
    w, h, fmt, pitch = struct.unpack("<4I", data[:16])
    expected_len = 16 + pitch * h
    if len(data) < expected_len:
        raise RuntimeError(f"ERR_FFQA_D3D9_CAPTURE_TRUNCATED: got={len(data)} need={expected_len}")
    pixels = data[16:expected_len]

    if fmt in (21, 22):  # D3DFMT_A8R8G8B8 / D3DFMT_X8R8G8B8
        img = Image.frombytes("RGB", (w, h), pixels, "raw", "BGRX", pitch, 1)
    elif fmt == 20:  # D3DFMT_R8G8B8
        img = Image.frombytes("RGB", (w, h), pixels, "raw", "BGR", pitch, 1)
    elif fmt == 23:  # D3DFMT_R5G6B5
        out = bytearray(w * h * 3)
        di = 0
        for row in range(h):
            row_start = row * pitch
            for col in range(w):
                px = pixels[row_start + col * 2] | (pixels[row_start + col * 2 + 1] << 8)
                out[di] = ((px >> 11) & 0x1F) * 255 // 31
                out[di + 1] = ((px >> 5) & 0x3F) * 255 // 63
                out[di + 2] = (px & 0x1F) * 255 // 31
                di += 3
        img = Image.frombytes("RGB", (w, h), bytes(out))
    else:
        raise RuntimeError(f"ERR_FFQA_D3D9_UNSUPPORTED_FMT: {fmt}")

    meta = {
        "source": "d3d9_backbuffer",
        "method": res.get("method", ""),
        "d3d_format": fmt,
        "pitch": pitch,
        "raw_size": [w, h],
        **image_stats(img),
    }
    return img, meta


def probe_capture_modes(hwnd: int) -> dict:
    """Probe PrintWindow flags 2, 1, and 0 for blank-surface diagnostics."""
    results: dict = {}
    for flag in (2, 1, 0):
        key = f"pw{flag}"
        try:
            _img, meta = capture_window_pw(hwnd, pw_flag=flag)
            results[key] = meta
        except Exception as exc:
            results[key] = {"pw_flag": flag, "error": f"{type(exc).__name__}: {exc}"}
    return results


def to_freefall_jpeg(
    img: Image.Image,
    size: tuple[int, int] = (800, 600),
    quality: int = 75,
) -> bytes:
    """Resize if needed and encode image as JPEG bytes for Freefall v1 streaming."""
    resized = img if img.size == size else img.resize(size, Image.Resampling.BILINEAR)
    buf = BytesIO()
    resized.convert("RGB").save(buf, format="JPEG", quality=int(quality))
    return buf.getvalue()


def save_roi_png(
    img: Image.Image,
    x: int,
    y: int,
    w: int,
    h: int,
    out_path: Path,
    logical_size: tuple[int, int] | None = (800, 600),
) -> dict:
    """Crop an ROI mapped from `logical_size` to native image coordinates and save PNG."""
    req_w = max(1, int(w))
    req_h = max(1, int(h))
    req_x = int(x)
    req_y = int(y)
    if logical_size is not None and logical_size[0] > 0 and logical_size[1] > 0:
        sx = img.width / float(logical_size[0])
        sy = img.height / float(logical_size[1])
        x0 = round(req_x * sx)
        y0 = round(req_y * sy)
        x1 = round((req_x + req_w) * sx)
        y1 = round((req_y + req_h) * sy)
    else:
        x0 = req_x
        y0 = req_y
        x1 = req_x + req_w
        y1 = req_y + req_h
    x0 = max(0, min(x0, img.width - 1))
    y0 = max(0, min(y0, img.height - 1))
    x1 = max(x0 + 1, min(x1, img.width))
    y1 = max(y0 + 1, min(y1, img.height))
    crop = img.crop((x0, y0, x1, y1))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    crop.save(out_path, format="PNG")
    return {
        "path": str(out_path),
        "logical_box": [req_x, req_y, req_x + req_w, req_y + req_h],
        "native_box": [x0, y0, x1, y1],
        "source_size": [img.width, img.height],
        "size": [crop.width, crop.height],
    }


def build_contact_sheet(
    paths: list[Path],
    out_path: Path,
    cols: int = 2,
    thumb_w: int = 400,
) -> dict:
    """Combine step ROI PNGs into a numbered grid PNG for single-turn VLM review."""
    if not paths:
        raise ValueError("ERR_FFQA_SHEET_EMPTY: no image paths supplied")
    thumbs: list[Image.Image] = []
    for idx, p in enumerate(paths, 1):
        with Image.open(p) as opened:
            im = opened.convert("RGB")
            ratio = thumb_w / float(max(1, im.width))
            th = max(1, round(im.height * ratio))
            resized = im.resize((thumb_w, th), Image.Resampling.BILINEAR)
        draw = ImageDraw.Draw(resized)
        badge = f"[#{idx}]"
        bw = 10 + 7 * len(badge)
        draw.rectangle([0, 0, bw, 18], fill=(0, 0, 0))
        draw.text((4, 3), badge, fill=(255, 224, 64))
        thumbs.append(resized)

    cols = max(1, int(cols))
    rows = math.ceil(len(thumbs) / cols)
    cell_h = max(t.height for t in thumbs)
    sheet = Image.new("RGB", (cols * thumb_w, rows * cell_h), (16, 16, 20))
    for i, t in enumerate(thumbs):
        r, c = divmod(i, cols)
        sheet.paste(t, (c * thumb_w, r * cell_h))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, format="PNG")
    return {"path": str(out_path), "size": [sheet.width, sheet.height], "cols": cols, "rows": rows}


def build_contact_sheets(
    scene_items: list[tuple[int, Path]],
    output_dir: Path,
    label: str,
    per_sheet: int = 8,
    cols: int = 2,
    thumb_w: int = 640,
    prefix: str = "sheet",
    file_prefix: str = "ffqa_crawl",
) -> list[dict]:
    """Build chunked high-resolution numbered contact sheets using LANCZOS."""
    if not scene_items:
        return []
    output_dir.mkdir(parents=True, exist_ok=True)
    per_sheet = max(1, int(per_sheet))
    cols = max(1, int(cols))
    sheets: list[dict] = []

    for sheet_idx, start in enumerate(range(0, len(scene_items), per_sheet), 1):
        chunk = scene_items[start : start + per_sheet]
        thumbs: list[Image.Image] = []
        for scene_num, path in chunk:
            with Image.open(path) as opened:
                im = opened.convert("RGB")
                ratio = thumb_w / float(max(1, im.width))
                th = max(1, round(im.height * ratio))
                resized = im.resize((thumb_w, th), Image.Resampling.LANCZOS)
            draw = ImageDraw.Draw(resized)
            badge = f"[#{scene_num:02d}]"
            bw = 12 + 7 * len(badge)
            draw.rectangle([0, 0, bw, 20], fill=(0, 0, 0))
            draw.text((5, 4), badge, fill=(255, 224, 64))
            thumbs.append(resized)

        rows = math.ceil(len(thumbs) / cols)
        cell_h = max(t.height for t in thumbs)
        sheet = Image.new("RGB", (cols * thumb_w, rows * cell_h), (16, 16, 20))
        for i, thumb in enumerate(thumbs):
            r, c = divmod(i, cols)
            sheet.paste(thumb, (c * thumb_w, r * cell_h))
        out_path = output_dir / f"{file_prefix}_{label}_{prefix}_{sheet_idx:02d}.png"
        sheet.save(out_path, format="PNG")
        sheets.append(
            {
                "path": str(out_path),
                "size": [sheet.width, sheet.height],
                "cols": cols,
                "rows": rows,
                "scene_range": [chunk[0][0], chunk[-1][0]],
            }
        )
    return sheets
