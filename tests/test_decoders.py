from __future__ import annotations

import json
import re
from pathlib import Path

from freefall_qa.decoders import decode_hex, load_glyph_map
from freefall_qa.profile import TextConfig


def test_standard_encodings():
    for decoder, enc, text in (
        ("utf8", "utf-8", "한글 테스트"),
        ("cp949", "cp949", "전투 시작"),
        ("cp950", "cp950", "風色幻想"),
        ("shift_jis", "shift_jis", "テスト"),
    ):
        raw_hex = text.encode(enc).hex()
        res = decode_hex(raw_hex, TextConfig(decoder=decoder))
        assert res["text"] == text
        assert res["has_unknown_code"] is False

    zh_res = decode_hex("風色幻想".encode("cp950").hex(), TextConfig(decoder="cp950"))
    assert zh_res["has_cjk_han"] is True
    assert zh_res["has_untranslated"] is True

    jp_re = re.compile(r"[\u3040-\u30ff]")
    jp_res = decode_hex(
        "テスト".encode("shift_jis").hex(),
        TextConfig(decoder="shift_jis"),
        untranslated_re=jp_re,
    )
    assert jp_res["has_cjk_han"] is False
    assert jp_res["has_untranslated"] is True


def test_standard_encoding_invalid_bytes():
    res = decode_hex("fffe41", TextConfig(decoder="utf8"))
    assert "<ff>" in res["text"]
    assert res["text"].endswith("A")
    assert res["has_unknown_code"] is True


def test_glyph_registry_mode_and_fallback(tmp_path: Path):
    reg_path = tmp_path / "glyphs.json"
    reg_path.write_text(
        json.dumps({"entries": [{"code_hex": "8140", "char": "가"}, {"code_hex": "8141", "char": "나"}]}),
        encoding="utf-8",
    )
    gmap = load_glyph_map(reg_path)
    assert len(gmap) == 2

    # 8140 -> 가, A4A4 (cp950 '中') -> 中, 9999 (invalid cp950) -> <9999>, 21 -> '!'
    cfg = TextConfig(decoder="glyph_registry", fallback_encoding="cp950")
    res = decode_hex("8140a4a4999921", cfg, glyph_map=gmap)
    assert res["text"] == "가中<9999>!"
    assert res["has_cjk_han"] is True
    assert res["has_unknown_code"] is True
    assert decode_hex("zzzz", cfg, glyph_map=gmap)["has_unknown_code"] is True
