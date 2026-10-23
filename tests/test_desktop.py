"""Keyboard handling of the Mac-control tools, against a fake Quartz (the real one only exists on macOS)."""

import pytest

from jarvis import desktop


@pytest.mark.parametrize(("text", "limit", "chunks"), [
    ("", 16, []),
    ("bonjour", 16, ["bonjour"]),
    ("abcdefghij", 4, ["abcd", "efgh", "ij"]),
    ("é" * 5, 2, ["éé", "éé", "é"]),
])
def test_text_is_cut_into_small_keyboard_events(text, limit, chunks):
    assert list(desktop._utf16_chunks(text, limit)) == chunks


def test_an_emoji_counts_for_two_utf16_units_and_is_never_split():
    text = "😀" * 9  # 18 UTF-16 units
    chunks = list(desktop._utf16_chunks(text))
    assert chunks == ["😀" * 8, "😀"]
    assert all(len(c.encode("utf-16-le")) // 2 <= 16 for c in chunks)


def test_mixed_text_is_rebuilt_exactly_from_its_chunks():
    text = "Ça marche très bien 🎉 — 日本語 ✓ 👨‍👩‍👧 fin"
    chunks = list(desktop._utf16_chunks(text, 5))
    assert "".join(chunks) == text
    assert all(len(c.encode("utf-16-le")) // 2 <= 5 for c in chunks)


def test_typing_sends_a_key_down_and_up_per_chunk_with_the_utf16_length(quartz):
    desktop._type("Ça va 😀 bien, merci beaucoup !")
    events = quartz.posted
    assert len(events) % 2 == 0
    assert [e["down"] for e in events] == [True, False] * (len(events) // 2)
    assert "".join(e["text"] for e in events[::2]) == "Ça va 😀 bien, merci beaucoup !"
    assert all(e["length"] == len(e["text"].encode("utf-16-le")) // 2 <= 16 for e in events)
    assert all(e["tap"] == "session" for e in events)  # the session tap, the only one that delivers on recent macOS


def test_the_event_source_is_created_once(quartz):
    desktop._type("a" * 40)
    desktop._press("enter")
    assert quartz.sources_created == 1


def test_key_codes_match_the_us_keyboard_layout():
    expected = {"a": 0, "s": 1, "z": 6, "v": 9, "q": 12, "1": 18, "0": 29, "o": 31, "p": 35, "l": 37, "m": 46, ".": 47,
                "return": 36, "enter": 76, "tab": 48, "space": 49, "backspace": 51, "escape": 53, "esc": 53, "left": 123, "up": 126, "f1": 122, "f12": 111}
    assert {key: desktop.KEYCODES[key] for key in expected} == expected


def test_every_letter_and_digit_has_a_key_code():
    for key in "abcdefghijklmnopqrstuvwxyz0123456789":
        assert key in desktop.KEYCODES, key


@pytest.mark.parametrize(("combo", "code", "modifiers"), [
    ("enter", 76, ()),
    ("Return", 36, ()),
    ("cmd+v", 9, ("command",)),
    ("CMD + V", 9, ("command",)),
    ("shift+tab", 48, ("shift",)),
    ("cmd+shift+4", 21, ("command", "shift")),
    ("cmd-shift-4", 21, ("command", "shift")),  # a dash works as a separator too
    ("option+left", 123, ("alternate",)),
    ("ctrl+alt+delete", 117, ("control", "alternate")),
])
def test_a_key_combination_is_parsed_into_a_key_and_modifier_flags(quartz, combo, code, modifiers):
    desktop._press(combo)
    flags = {"command": quartz.kCGEventFlagMaskCommand, "shift": quartz.kCGEventFlagMaskShift,
             "alternate": quartz.kCGEventFlagMaskAlternate, "control": quartz.kCGEventFlagMaskControl}
    expected = sum(flags[m] for m in modifiers)
    assert [(e["keycode"], e["down"], e["flags"]) for e in quartz.posted] == [(code, True, expected), (code, False, expected)]


@pytest.mark.parametrize("combo", ["", "cmd", "cmd+", "cmd+nonsense", "a+b", "banana"])
def test_an_unusable_combination_is_refused_before_anything_is_sent(quartz, combo):
    with pytest.raises(ValueError, match="Touche inconnue"):
        desktop._press(combo)
    assert quartz.posted == []


def test_clicks_are_scaled_back_from_the_screenshot_to_the_screen(monkeypatch):
    monkeypatch.setitem(desktop._state, "scale", 2.0)
    assert desktop._to_screen(700, 400) == (1400.0, 800.0)


def test_the_tools_explain_when_the_mac_cannot_be_controlled(monkeypatch):
    monkeypatch.setattr(desktop, "AVAILABLE", False)
    answer = desktop._unavailable()
    assert answer["is_error"] is True
    assert "macOS" in answer["content"][0]["text"]


def test_the_tools_are_available_when_quartz_is(monkeypatch):
    monkeypatch.setattr(desktop, "AVAILABLE", True)
    assert desktop._unavailable() is None
