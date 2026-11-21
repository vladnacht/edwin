"""How the brain hands work to its specialists."""

from jarvis import brain


def test_a_delegation_started_in_the_background_is_brought_back_to_the_foreground():
    asked = {"subagent_type": "ordinateur", "prompt": "Fais défiler la fenêtre.", "run_in_background": True}
    answer = brain.keep_in_foreground(asked)["hookSpecificOutput"]
    assert answer["hookEventName"] == "PreToolUse" and answer["permissionDecision"] == "allow"
    assert answer["updatedInput"] == {"subagent_type": "ordinateur", "prompt": "Fais défiler la fenêtre.", "run_in_background": False}
    assert asked["run_in_background"] is True  # the model's own input is left as it was


def test_a_delegation_that_says_foreground_is_left_alone():
    assert brain.keep_in_foreground({"subagent_type": "ingenieur", "prompt": "…", "run_in_background": False}) == {}


def test_a_delegation_that_does_not_say_is_put_in_the_foreground():
    asked = {"subagent_type": "ingenieur", "prompt": "…"}
    assert brain.keep_in_foreground(asked)["hookSpecificOutput"]["updatedInput"] == {**asked, "run_in_background": False}


def test_the_computer_specialist_has_every_hand_and_eye():
    tools = brain.specialists()["ordinateur"].tools
    for name in ("screens", "screenshot", "zoom", "windows", "activate", "ui_elements", "ui_click", "ui_read", "menu",
                 "move", "click", "type_text", "press_keys", "scroll", "drag", "clipboard_read", "clipboard_write", "wait"):
        assert f"mcp__desktop__{name}" in tools, name
