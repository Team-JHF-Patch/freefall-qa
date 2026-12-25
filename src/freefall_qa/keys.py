"""Keyboard mapping and Freefall action command parser."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

# Key mapping: lowercase name -> (DirectInput DIK scan code, [Win32 VK codes])
KEY_MAP: dict[str, tuple[int, list[int]]] = {
    "ctrl": (0x1D, [0x11, 0xA2]),
    "control": (0x1D, [0x11, 0xA2]),
    "lctrl": (0x1D, [0x11, 0xA2]),
    "rctrl": (0x9D, [0x11, 0xA3]),
    "shift": (0x2A, [0x10, 0xA0]),
    "lshift": (0x2A, [0x10, 0xA0]),
    "rshift": (0x36, [0x10, 0xA1]),
    "alt": (0x38, [0x12, 0xA4]),
    "lalt": (0x38, [0x12, 0xA4]),
    "ralt": (0xB8, [0x12, 0xA5]),
    "esc": (0x01, [0x1B]),
    "escape": (0x01, [0x1B]),
    "enter": (0x1C, [0x0D]),
    "return": (0x1C, [0x0D]),
    "space": (0x39, [0x20]),
    "tab": (0x0F, [0x09]),
    "backspace": (0x0E, [0x08]),
    "/": (0x35, [0xBF]),
    "slash": (0x35, [0xBF]),
    "up": (0xC8, [0x26]),
    "down": (0xD0, [0x28]),
    "left": (0xCB, [0x25]),
    "right": (0xCD, [0x27]),
    "home": (0xC7, [0x24]),
    "end": (0xCF, [0x23]),
    "pageup": (0xC9, [0x21]),
    "pagedown": (0xD1, [0x22]),
    "insert": (0xD2, [0x2D]),
    "delete": (0xD3, [0x2E]),
    "f1": (0x3B, [0x70]),
    "f2": (0x3C, [0x71]),
    "f3": (0x3D, [0x72]),
    "f4": (0x3E, [0x73]),
    "f5": (0x3F, [0x74]),
    "f6": (0x40, [0x75]),
    "f7": (0x41, [0x76]),
    "f8": (0x42, [0x77]),
    "f9": (0x43, [0x78]),
    "f10": (0x44, [0x79]),
    "f11": (0x57, [0x7A]),
    "f12": (0x58, [0x7B]),
}

_LETTERS = "abcdefghijklmnopqrstuvwxyz"
_LETTER_DIKS = [
    0x1E, 0x30, 0x2E, 0x20, 0x12, 0x21, 0x22, 0x23, 0x17, 0x24, 0x25, 0x26, 0x32,
    0x31, 0x18, 0x19, 0x10, 0x13, 0x1F, 0x14, 0x16, 0x2F, 0x11, 0x2D, 0x15, 0x2C,
]
for _ch, _dik in zip(_LETTERS, _LETTER_DIKS):
    KEY_MAP[_ch] = (_dik, [ord(_ch.upper())])

for _d, _dik in zip("1234567890", [0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0A, 0x0B]):
    KEY_MAP[_d] = (_dik, [ord(_d)])

CLICK_RE = re.compile(r"^\s*(click|double)\s+(\d+)\s+(\d+)(?:\s+(left|right))?\s*$", re.I)
MOVE_RE = re.compile(r"^\s*move\s+(\d+)\s+(\d+)\s*$", re.I)
PRESS_RE = re.compile(r"^\s*press\s+(.+?)\s*$", re.I)
WAIT_RE = re.compile(r"^\s*wait\s+(\d+(?:\.\d+)?)\s*(ms|s)?\s*$", re.I)

CommandKind = Literal["click", "double", "move", "press", "wait", "meta", "unknown"]


@dataclass(frozen=True)
class ParsedCommand:
    kind: CommandKind
    raw: str
    x: float | None = None
    y: float | None = None
    button: str = "left"
    key_name: str | None = None
    dik: int | None = None
    diks: tuple[int, ...] = ()
    vks: tuple[int, ...] = ()
    wait_s: float = 0.0


def parse_command(line: str, target: dict | None = None) -> ParsedCommand:
    """Parse one Freefall action command line with optional target coordinate override."""
    raw = str(line or "").strip()
    if (m := CLICK_RE.match(raw)) is not None:
        verb = m.group(1).lower()
        x = float(target["x"]) if isinstance(target, dict) and "x" in target else float(m.group(2))
        y = float(target["y"]) if isinstance(target, dict) and "y" in target else float(m.group(3))
        button = (m.group(4) or "left").lower()
        return ParsedCommand(kind="double" if verb == "double" else "click", raw=raw, x=x, y=y, button=button)

    if (m := MOVE_RE.match(raw)) is not None:
        x = float(target["x"]) if isinstance(target, dict) and "x" in target else float(m.group(1))
        y = float(target["y"]) if isinstance(target, dict) and "y" in target else float(m.group(2))
        return ParsedCommand(kind="move", raw=raw, x=x, y=y)

    if (m := PRESS_RE.match(raw)) is not None:
        raw_key = m.group(1).strip().strip('"').strip("'").lower()
        tokens = [tok.strip() for tok in raw_key.split("+") if tok.strip()]
        if not tokens:
            return ParsedCommand(kind="press", raw=raw, key_name=raw_key, dik=None, diks=(), vks=())
        diks: list[int] = []
        vks: list[int] = []
        for tok in tokens:
            mapped = KEY_MAP.get(tok)
            if mapped is None:
                return ParsedCommand(kind="press", raw=raw, key_name=raw_key, dik=None, diks=(), vks=())
            tok_dik, tok_vks = mapped
            if tok_dik not in diks:
                diks.append(tok_dik)
            for vk in tok_vks:
                if vk not in vks:
                    vks.append(vk)
        primary_dik = KEY_MAP[tokens[-1]][0]
        norm_name = "+".join(tokens)
        return ParsedCommand(
            kind="press",
            raw=raw,
            key_name=norm_name,
            dik=primary_dik,
            diks=tuple(diks),
            vks=tuple(vks),
        )

    if (m := WAIT_RE.match(raw)) is not None:
        val = float(m.group(1))
        unit = (m.group(2) or "ms").lower()
        wait_s = val / 1000.0 if unit == "ms" else val
        return ParsedCommand(kind="wait", raw=raw, wait_s=min(wait_s, 10.0))

    low = raw.lower()
    if low.startswith(("done ", "say ", "note ", "inspect ")) or low in ("done", "wait"):
        return ParsedCommand(kind="meta", raw=raw)

    return ParsedCommand(kind="unknown", raw=raw)
