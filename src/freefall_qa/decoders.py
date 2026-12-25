"""Hex string decoders for standard encodings and custom 2-byte glyph registries."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .profile import TextConfig

DEFAULT_CJK_HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def load_glyph_map(path: Path | None) -> dict[bytes, str]:
    """Load a 2-byte glyph registry JSON file with entries: [{code_hex, char}]."""
    if path is None:
        return {}
    try:
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = data.get("entries") or []
        return {
            bytes.fromhex(str(e["code_hex"])): str(e["char"])
            for e in entries
            if e.get("code_hex") and e.get("char") is not None
        }
    except Exception:
        return {}


def _decode_standard_bytes(raw: bytes, encoding: str) -> tuple[str, bool]:
    """Decode raw bytes with `encoding`, rendering invalid spans as <hex> tokens."""
    out: list[str] = []
    has_unknown = False
    pos = 0
    n = len(raw)
    while pos < n:
        try:
            out.append(raw[pos:].decode(encoding, errors="strict"))
            break
        except UnicodeDecodeError as exc:
            if exc.start > 0:
                out.append(raw[pos : pos + exc.start].decode(encoding, errors="strict"))
            bad = raw[pos + exc.start : pos + exc.end]
            if not bad:
                bad = raw[pos + exc.start : pos + exc.start + 1]
                pos = pos + exc.start + 1
            else:
                pos = pos + exc.end
            out.append(f"<{bad.hex()}>")
            has_unknown = True
    return "".join(out), has_unknown


def _decode_glyph_registry(
    raw: bytes,
    glyph_map: dict[bytes, str],
    fallback_encoding: str,
) -> tuple[str, bool]:
    """Decode 2-byte custom glyph codes with fallback encoding and ASCII passthrough."""
    out: list[str] = []
    has_unknown = False
    i = 0
    n = len(raw)
    while i < n:
        if i + 1 < n and raw[i : i + 2] in glyph_map:
            out.append(glyph_map[raw[i : i + 2]])
            i += 2
        elif raw[i] >= 0x81 and i + 1 < n:
            pair = raw[i : i + 2]
            try:
                out.append(pair.decode(fallback_encoding))
            except UnicodeDecodeError:
                out.append(f"<{pair.hex()}>")
                has_unknown = True
            i += 2
        else:
            b = raw[i]
            out.append(chr(b) if 0x20 <= b < 0x7F else f"\\x{b:02x}")
            i += 1
    return "".join(out), has_unknown


def decode_hex(
    hex_str: str,
    text_cfg: TextConfig,
    glyph_map: dict[bytes, str] | None = None,
    untranslated_re: re.Pattern[str] | None = None,
) -> dict:
    """Decode a captured hex C-string according to `text_cfg`."""
    try:
        raw = bytes.fromhex(hex_str) if hex_str else b""
    except ValueError:
        return {
            "text": "",
            "has_cjk_han": False,
            "has_untranslated": False,
            "has_unknown_code": True,
        }

    decoder = (text_cfg.decoder or "cp949").strip().lower()
    if decoder == "glyph_registry":
        decoded, has_unknown = _decode_glyph_registry(
            raw,
            glyph_map or {},
            text_cfg.fallback_encoding or "cp950",
        )
    else:
        enc_map = {
            "utf8": "utf-8",
            "cp949": "cp949",
            "cp950": "cp950",
            "shift_jis": "shift_jis",
        }
        encoding = enc_map.get(decoder)
        if encoding is None:
            raise ValueError(f"ERR_FFQA_UNSUPPORTED_DECODER: {decoder}")
        decoded, has_unknown = _decode_standard_bytes(raw, encoding)

    has_cjk = bool(DEFAULT_CJK_HAN_RE.search(decoded))
    untrans_pat = untranslated_re if untranslated_re is not None else DEFAULT_CJK_HAN_RE
    has_untranslated = bool(untrans_pat.search(decoded))
    return {
        "text": decoded,
        "has_cjk_han": has_cjk,
        "has_untranslated": has_untranslated,
        "has_unknown_code": has_unknown,
    }
