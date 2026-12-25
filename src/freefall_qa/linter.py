"""Configurable text layout and localization QA linter."""

from __future__ import annotations

import re
from collections.abc import Sequence

from .profile import LintConfig


def display_width(text: str) -> int:
    """Estimate monospace cell width (ASCII = 1, non-ASCII = 2)."""
    return sum(1 if ord(ch) < 128 else 2 for ch in text)


def filter_texts(texts: list[str], lint_cfg: LintConfig) -> list[str]:
    """Strip empty tokens, placeholders, exact noise strings, and noise regex matches."""
    placeholder_re = re.compile(lint_cfg.placeholder_regex) if lint_cfg.placeholder_regex else None
    noise_exact = set(lint_cfg.noise_texts)
    noise_res = [re.compile(p) for p in lint_cfg.noise_regexes if p]
    out: list[str] = []
    for raw in texts:
        t = str(raw or "")
        stripped = t.strip()
        if not stripped:
            continue
        if placeholder_re is not None and placeholder_re.match(stripped):
            continue
        if stripped in noise_exact:
            continue
        if any(rx.search(stripped) for rx in noise_res):
            continue
        out.append(t)
    return out


def lint_texts(
    texts: list[str],
    lint_cfg: LintConfig,
    *,
    unknown_flags: Sequence[bool] | None = None,
) -> list[dict]:
    """Check raw text lines for unknown codes before filtering, then untranslated/width/line rules."""
    if not lint_cfg.enabled:
        return []

    unknown_re = re.compile(lint_cfg.unknown_code_regex) if lint_cfg.unknown_code_regex else None
    untrans_re = re.compile(lint_cfg.untranslated_regex) if lint_cfg.untranslated_regex else None
    flags: list[dict] = []

    # Check unknown codes prior to placeholder filtering so standalone "<ff>" or "<eabc>" is never hidden.
    for idx, raw in enumerate(texts):
        t = str(raw or "")
        flagged_by_decoder = bool(unknown_flags and idx < len(unknown_flags) and unknown_flags[idx])
        if flagged_by_decoder or (unknown_re is not None and unknown_re.search(t)):
            flags.append({"code": "unknown_code", "text": t})

    filtered = filter_texts(texts, lint_cfg)
    for t in filtered:
        if untrans_re is not None and untrans_re.search(t):
            flags.append(
                {
                    "code": "untranslated",
                    "pattern": lint_cfg.untranslated_regex,
                    "text": t,
                }
            )
        w = display_width(t)
        if w > lint_cfg.max_display_width:
            flags.append(
                {
                    "code": "line_width_overflow",
                    "width": w,
                    "limit": lint_cfg.max_display_width,
                    "text": t,
                }
            )

    if len(filtered) > lint_cfg.max_lines:
        flags.append(
            {
                "code": "too_many_lines",
                "count": len(filtered),
                "limit": lint_cfg.max_lines,
            }
        )
    return flags
