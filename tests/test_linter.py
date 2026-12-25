from __future__ import annotations

from freefall_qa.linter import display_width, filter_texts, lint_texts
from freefall_qa.profile import LintConfig


def test_display_width():
    assert display_width("abc") == 3
    assert display_width("한글") == 4
    assert display_width("HP 10/20") == 8
    assert display_width("HP 최대") == 7


def test_filter_and_lint_rules():
    cfg = LintConfig(
        enabled=True,
        max_display_width=10,
        max_lines=3,
        noise_texts=("시스템 메뉴",),
        noise_regexes=(r"^턴\s*\d+$",),
    )
    raw = ["  ", "<player_name>", "시스템 메뉴", "턴 01", "漢字", "abc<81ff>", "12345678901"]
    filtered = filter_texts(raw, cfg)
    assert filtered == ["漢字", "abc<81ff>", "12345678901"]

    # Exactly max_lines (3) must NOT trigger too_many_lines.
    flags = lint_texts(raw, cfg)
    codes = {f["code"] for f in flags}
    assert codes == {"untranslated", "unknown_code", "line_width_overflow"}

    flags_over = lint_texts(raw + ["추가 줄"], cfg)
    assert "too_many_lines" in {f["code"] for f in flags_over}


def test_unknown_code_detected_before_placeholder_filter():
    cfg = LintConfig(enabled=True)
    for token in ("<ff>", "a<ff>b", "<eabc>"):
        flags = lint_texts([token], cfg)
        assert any(f["code"] == "unknown_code" for f in flags), f"missed unknown_code for {token!r}"

    # Explicit decoder unknown flag must still trigger even if text has no angle tokens.
    flags_dec = lint_texts(["정상 텍스트"], cfg, unknown_flags=[True])
    assert any(f["code"] == "unknown_code" for f in flags_dec)


def test_lint_disabled():
    cfg = LintConfig(enabled=False)
    assert lint_texts(["漢字<ffff>", "x" * 100], cfg) == []
