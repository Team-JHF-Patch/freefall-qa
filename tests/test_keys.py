from __future__ import annotations

from freefall_qa.keys import KEY_MAP, parse_command


def test_keymap_contains_common_and_extended_keys():
    for key in ("ctrl", "esc", "enter", "space", "f3", "f4", "a", "z", "0", "9", "shift", "home", "delete"):
        assert key in KEY_MAP


def test_parse_click_double_move_with_override():
    c = parse_command("click 100 200 right")
    assert (c.kind, c.x, c.y, c.button) == ("click", 100.0, 200.0, "right")

    d = parse_command("double 10 20", target={"x": 400, "y": 500})
    assert (d.kind, d.x, d.y, d.button) == ("double", 400.0, 500.0, "left")

    m = parse_command("move 320 240")
    assert (m.kind, m.x, m.y) == ("move", 320.0, 240.0)


def test_parse_press_combo_wait_meta_unknown():
    p = parse_command("press Ctrl+F4")
    assert p.kind == "press"
    assert p.key_name == "ctrl+f4"
    assert p.dik == KEY_MAP["f4"][0]
    assert p.diks == (KEY_MAP["ctrl"][0], KEY_MAP["f4"][0])
    assert set(KEY_MAP["ctrl"][1]).issubset(set(p.vks))
    assert set(KEY_MAP["f4"][1]).issubset(set(p.vks))

    p_bad_combo = parse_command("press ctrl+nonexistentkey")
    assert p_bad_combo.kind == "press"
    assert p_bad_combo.dik is None
    assert p_bad_combo.diks == ()
    assert p_bad_combo.vks == ()

    assert parse_command("wait 250ms").wait_s == 0.25
    assert parse_command("wait 99s").wait_s == 10.0
    assert parse_command("done finished").kind == "meta"
    assert parse_command("teleport 1 2").kind == "unknown"
