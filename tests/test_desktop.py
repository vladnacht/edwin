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


# ---------------------------------------------------------------- screens

SCREENS = desktop.number_screens([
    {"x": 1728, "y": 0, "width": 1920, "height": 1080, "main": False},
    {"x": 0, "y": 0, "width": 1728, "height": 1117, "main": True},
    {"x": -2560, "y": -154, "width": 2560, "height": 1440, "main": False},
])


def test_screens_are_numbered_main_first_then_left_to_right():
    assert [(s["number"], s["x"]) for s in SCREENS] == [(1, 0), (2, -2560), (3, 1728)]


@pytest.mark.parametrize(("point", "number"), [((10, 10), 1), ((-100, 500), 2), ((1728, 0), 3), ((1727, 1116), 1), ((9000, 0), None)])
def test_a_point_belongs_to_the_screen_that_shows_it(point, number):
    found = desktop.screen_at(SCREENS, *point)
    assert (found["number"] if found else None) == number


def test_coordinates_of_a_screenshot_of_another_screen_land_on_that_screen(monkeypatch):
    # a 2560-point screen left of the main one, shown as a 1400-pixel image
    monkeypatch.setitem(desktop._state, "scale", 2560 / 1400)
    monkeypatch.setitem(desktop._state, "origin", (-2560.0, -154.0))
    x, y = desktop._to_screen(700, 100)
    assert (round(x), round(y)) == (-1280, 29)
    assert desktop.screen_at(SCREENS, x, y)["number"] == 2


def test_the_screen_asked_for_is_the_one_captured(monkeypatch):
    monkeypatch.setattr(desktop.ax, "front_window_frame", lambda: (1800, 100, 800, 600))
    assert desktop._choose_screen(SCREENS, 2)["number"] == 2
    with pytest.raises(ValueError, match="pas d'écran 7"):
        desktop._choose_screen(SCREENS, 7)


def test_without_a_number_the_screen_showing_the_front_window_is_captured(monkeypatch):
    monkeypatch.setattr(desktop.ax, "front_window_frame", lambda: (1800, 100, 800, 600))
    assert desktop._choose_screen(SCREENS, None)["number"] == 3


def test_without_a_front_window_the_last_screen_looked_at_is_kept(monkeypatch):
    monkeypatch.setattr(desktop.ax, "front_window_frame", lambda: None)
    monkeypatch.setitem(desktop._state, "screen", 2)
    assert desktop._choose_screen(SCREENS, None)["number"] == 2
    monkeypatch.setitem(desktop._state, "screen", None)
    assert desktop._choose_screen(SCREENS, None)["number"] == 1


def test_windows_are_described_with_their_screen():
    windows = [{"app": "Discord", "title": "@Lewis - Discord", "x": 1728, "y": 0, "width": 1920, "height": 1080},
               {"app": "Claude", "title": "", "x": 0, "y": 33, "width": 1728, "height": 1084}]
    assert desktop.describe_windows(windows, SCREENS) == ("Discord — « @Lewis - Discord » · écran 3 · 1920×1080\n"
                                                         "Claude · écran 1 · 1728×1084")
    assert desktop.describe_windows([], SCREENS) == "Aucune fenêtre visible."


# ---------------------------------------------------------------- mouse

@pytest.mark.parametrize(("amount", "strokes"), [(0, []), (2, [2]), (3, [3]), (7, [3, 3, 1]), (-5, [-3, -2])])
def test_a_long_scroll_is_cut_into_small_wheel_strokes(amount, strokes):
    assert desktop._strokes(amount) == strokes


def test_a_scroll_carries_its_own_position(quartz):
    """The defect behind « he cannot scroll »: left to the pointer's position, the wheel event went to
    whatever was under the pointer before it moved."""
    quartz.pointer = (30.0, 700.0)  # parked far away
    desktop._scroll(550, 400, 7)
    wheel = quartz.of("scroll")
    assert [e["at"] for e in wheel] == [(550, 400)] * 3
    assert [e["wheels"] for e in wheel] == [[-3, 0], [-3, 0], [-1, 0]]  # down is negative for the wheel
    assert all(e["tap"] == "session" and e["units"] == "lines" for e in wheel)


def test_the_pointer_arrives_before_the_wheel_turns(quartz):
    desktop._scroll(550, 400, 1)
    kinds = [e["kind"] for e in quartz.posted]
    assert kinds.index("scroll") > max(i for i, k in enumerate(kinds) if k == "moved")
    assert quartz.of("moved")[-1]["at"] == (550, 400)


def test_scrolling_up_and_sideways(quartz):
    desktop._scroll(10, 10, -2, columns=4)
    assert [e["wheels"] for e in quartz.of("scroll")] == [[2, -3], [0, -1]]


def test_the_pointer_glides_to_its_target(quartz):
    quartz.pointer = (0.0, 0.0)
    desktop._move(600, 300)
    path = [e["at"] for e in quartz.of("moved")]
    assert len(path) == desktop.GLIDE_STEPS and path[-1] == (600, 300)
    assert path == sorted(path)  # straight there, never backwards


def test_a_click_presses_and_releases_where_it_was_asked(quartz):
    desktop._click(200, 100)
    presses = quartz.of("left-down", "left-up")
    assert [(e["kind"], e["at"], e["click-state"]) for e in presses] == [("left-down", (200, 100), 1), ("left-up", (200, 100), 1)]


def test_a_triple_click_counts_its_clicks(quartz):
    desktop._click(5, 5, count=3)
    assert [e["click-state"] for e in quartz.of("left-down")] == [1, 2, 3]


def test_a_right_click_uses_the_right_button(quartz):
    desktop._click(5, 5, button="right")
    assert [(e["kind"], e["button"]) for e in quartz.of("right-down", "right-up")] == [("right-down", "right"), ("right-up", "right")]
    assert quartz.of("left-down") == []


def test_a_click_can_hold_modifier_keys(quartz):
    desktop._click(5, 5, mods=desktop._modifiers("cmd+shift"))
    held = quartz.kCGEventFlagMaskCommand | quartz.kCGEventFlagMaskShift
    assert [e["flags"] for e in quartz.of("left-down", "left-up")] == [held, held]


@pytest.mark.parametrize(("text", "mods"), [(None, []), ("", []), ("cmd", ["cmd"]), ("Cmd + Shift", ["cmd", "shift"]), ("alt-ctrl", ["alt", "ctrl"])])
def test_modifiers_are_read_from_text(text, mods):
    assert desktop._modifiers(text) == mods


def test_a_key_that_is_not_a_modifier_is_refused():
    with pytest.raises(ValueError, match="Modificateur inconnu « a »"):
        desktop._modifiers("cmd+a")


def test_a_drag_holds_the_button_all_the_way(quartz):
    desktop._drag(100, 100, 300, 200, duration=0.2)
    kinds = [e["kind"] for e in quartz.of("left-down", "dragged", "left-up")]
    assert kinds[0] == "left-down" and kinds[-1] == "left-up" and set(kinds[1:-1]) == {"dragged"} and len(kinds) >= 12
    assert quartz.of("left-down")[0]["at"] == (100, 100)
    assert quartz.of("dragged")[-1]["at"] == (300, 200) and quartz.of("left-up")[0]["at"] == (300, 200)


def test_a_key_can_be_pressed_several_times(quartz):
    desktop._press("down", repeat=3)
    assert [(e["keycode"], e["down"]) for e in quartz.posted] == [(125, True), (125, False)] * 3


# ---------------------------------------------------------------- the journal and the tools' manners

def run(tool, args):
    import asyncio
    return asyncio.run(tool.handler(args))


@pytest.fixture
def journal(monkeypatch, tmp_path):
    path = tmp_path / "logs" / "desktop.jsonl"
    monkeypatch.setattr(desktop, "JOURNAL", path)
    return path


def read_journal(path):
    import json
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_every_action_is_written_to_the_journal(quartz, journal):
    run(desktop.type_text, {"text": "Bonjour Monsieur"})
    run(desktop.press_keys, {"keys": "cmd+s"})
    entries = read_journal(journal)
    assert [(e["tool"], e["ok"]) for e in entries] == [("type_text", True), ("press_keys", True)]
    assert entries[0]["args"] == {"text": "Bonjour Monsieur"} and entries[0]["result"] == "16 caractères tapés."
    assert entries[0]["at"][:2] == "20"  # a date


def test_the_journal_keeps_long_text_short(quartz, journal):
    run(desktop.type_text, {"text": "a" * 5000})
    assert len(read_journal(journal)[0]["args"]["text"]) == 200


def test_a_refused_action_is_journalled_as_failed(quartz, journal):
    answer = run(desktop.press_keys, {"keys": "cmd+banana"})
    assert answer["is_error"] is True
    assert read_journal(journal)[0]["ok"] is False


def test_an_unexpected_failure_becomes_an_explanation_not_a_crash(quartz, journal, monkeypatch):
    def broken(*_a, **_k):
        raise RuntimeError("écran verrouillé")
    monkeypatch.setattr(desktop, "_move", broken)
    answer = run(desktop.move, {"x": 1, "y": 1})
    assert answer["is_error"] is True and "écran verrouillé" in answer["content"][0]["text"]
    assert read_journal(journal)[0]["ok"] is False


def test_off_macos_every_hand_tool_says_so(journal, monkeypatch):
    monkeypatch.setattr(desktop, "AVAILABLE", False)
    for tool, args in ((desktop.click, {"x": 1, "y": 1}), (desktop.scroll, {"x": 1, "y": 1, "lines": 3}), (desktop.screenshot, {})):
        assert "macOS" in run(tool, args)["content"][0]["text"]


def test_a_click_reports_what_it_landed_on(quartz, journal, monkeypatch):
    monkeypatch.setitem(desktop._state, "scale", 2.0)
    monkeypatch.setattr(desktop, "_under", lambda x, y: " sur Button « Envoyer »")
    answer = run(desktop.click, {"x": 100, "y": 50, "count": 2})
    assert answer["content"][0]["text"] == "Clic en (200, 100) sur Button « Envoyer »."
    assert [e["click-state"] for e in quartz.of("left-down")] == [1, 2]


def test_a_scroll_that_moves_nothing_says_so(quartz, journal, monkeypatch):
    monkeypatch.setattr(desktop, "_under", lambda x, y: "")
    monkeypatch.setattr(desktop, "_patch", lambda x, y: b"same pixels")
    said = run(desktop.scroll, {"x": 10, "y": 10, "lines": 5})["content"][0]["text"]
    assert said.startswith("Défilement de 5 ligne(s) vers le bas en (10, 10).") and "Rien n'a bougé" in said


def test_a_scroll_that_moves_the_content_just_reports(quartz, journal, monkeypatch):
    shots = iter([b"before", b"after"])
    monkeypatch.setattr(desktop, "_under", lambda x, y: "")
    monkeypatch.setattr(desktop, "_patch", lambda x, y: next(shots))
    assert run(desktop.scroll, {"x": 10, "y": 10, "lines": -4})["content"][0]["text"] == "Défilement de 4 ligne(s) vers le haut en (10, 10)."


def test_an_unknown_element_number_asks_for_a_fresh_list(quartz, journal):
    desktop._refs.clear()
    answer = run(desktop.ui_click, {"ref": 12})
    assert answer["is_error"] is True and "ui_elements" in answer["content"][0]["text"]


def test_the_wait_is_capped(journal, monkeypatch):
    slept = []

    async def nap(seconds):
        slept.append(seconds)
    monkeypatch.setattr(desktop.asyncio, "sleep", nap)
    assert run(desktop.wait, {"seconds": 600})["content"][0]["text"] == "10 s attendues."
    assert slept == [10.0]
