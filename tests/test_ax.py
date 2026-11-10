"""What the assistant reads of a window through accessibility: which elements are listed, how they are
named, the text of a whole window, and menu paths. The tree itself only exists on macOS, so these work on
plain nodes and on a fake menu bar."""

import pytest

from jarvis import ax
from jarvis.ax import Node

WINDOW = (0.0, 0.0, 1000.0, 800.0)


def node(role, label="", value="", at=(100, 100), **more):
    return Node(role=role, label=label, value=value, frame=(at[0] - 10, at[1] - 10, 20, 20) if at else None, **more)


def test_controls_are_listed_and_layout_is_not():
    assert ax.listed(node("AXButton", "Envoyer"))
    assert ax.listed(node("AXTextArea"))            # an empty field is still a place to type
    assert not ax.listed(node("AXGroup", "Barre"))   # layout
    assert not ax.listed(node("AXStaticText"))       # text that says nothing
    assert not ax.listed(node("AXImage"))            # an unnamed picture


@pytest.mark.parametrize(("at", "seen"), [((500, 400), True), ((0, 0), True), ((1200, 400), False), ((500, -30), False), (None, False)])
def test_only_what_is_inside_the_window_can_be_clicked(at, seen):
    assert ax.visible(node("AXButton", "OK", at=at), WINDOW) is seen


def test_an_element_is_described_in_one_short_line():
    assert ax.describe(3, node("AXButton", "Envoyer")) == "[3] Button « Envoyer »"
    assert ax.describe(4, node("AXButton", "Suivant", enabled=False)) == "[4] Button « Suivant » (désactivé)"
    assert ax.describe(5, node("AXTextArea", "Prompt", "Bonjour", focused=True)) == "[5] TextArea « Prompt » = Bonjour (curseur ici)"
    assert ax.describe(6, node("AXCheckBox", "Se souvenir", "1")) == "[6] CheckBox « Se souvenir » = 1"
    assert ax.describe(7, node("AXButton", "x" * 200)).endswith("… »") and len(ax.describe(7, node("AXButton", "x" * 200))) < 100


def test_a_long_label_spread_over_lines_is_flattened():
    assert ax.describe(1, node("AXLink", "Lire\n   la   suite")) == "[1] Link « Lire la suite »"


@pytest.mark.parametrize(("query", "found"), [("envoyer", True), ("BUTTON", True), ("button envoyer", True), ("link envoyer", False), ("", True)])
def test_a_query_matches_the_role_and_the_name_whatever_the_case(query, found):
    assert ax.matches(node("AXButton", "Envoyer le message"), query) is found


def test_the_list_keeps_controls_in_reading_order_and_leaves_text_out():
    nodes = [node("AXStaticText", "Bienvenue"), node("AXButton", "Retour"), node("AXGroup"), node("AXTextArea", "Prompt"),
             node("AXButton", "Hors champ", at=(5000, 100)), node("AXLink", "Aide")]
    kept, more = ax.select(nodes, WINDOW)
    assert [n.label for n in kept] == ["Retour", "Prompt", "Aide"] and more == 0


def test_text_is_listed_when_asked_for_by_name():
    nodes = [node("AXStaticText", "Bienvenue Monsieur"), node("AXButton", "Retour")]
    kept, _ = ax.select(nodes, WINDOW, "bienvenue")
    assert [n.role for n in kept] == ["AXStaticText"]


def test_a_long_list_is_cut_and_says_how_much_is_left():
    nodes = [node("AXButton", f"b{i}") for i in range(40)]
    kept, more = ax.select(nodes, WINDOW, limit=25)
    assert len(kept) == 25 and more == 15


def test_the_text_of_a_window_reads_in_order_without_repeats():
    nodes = [node("AXHeading", "Conversation"), node("AXLink", "Voir le dépôt"), node("AXStaticText", "Voir le dépôt"),
             node("AXButton", "Copier"), node("AXStaticText", "Bonjour Monsieur."), node("AXTextArea", "Prompt", "ma réponse en cours"),
             node("AXStaticText", "  ")]
    assert ax.text_of(nodes) == "Conversation\nVoir le dépôt\nBonjour Monsieur.\nma réponse en cours"


def test_long_text_keeps_its_end_unless_the_start_is_wanted():
    text = "début " + "x" * 100 + " fin"
    assert ax.excerpt(text, 500, True) == text
    assert ax.excerpt(text, 10, True).endswith(" fin") and ax.excerpt(text, 10, True).startswith("[…début coupé…]")
    assert ax.excerpt(text, 10, False).startswith("début ") and ax.excerpt(text, 10, False).endswith("[…suite coupée…]")


@pytest.mark.parametrize(("path", "parts"), [("File > Save As…", ["File", "Save As…"]), ("Édition→Coller", ["Édition", "Coller"]),
                                             (" View ›  Sort By › Name ", ["View", "Sort By", "Name"]), ("", [])])
def test_a_menu_path_is_split_on_its_arrows(path, parts):
    assert ax.menu_path(path) == parts


@pytest.mark.parametrize(("written", "real", "same"), [("save as", "Save As…", True), ("Save As...", "Save As…", True),
                                                       ("Save", "Save As…", False), ("Coller", "Coller", True)])
def test_menu_titles_are_compared_the_way_people_write_them(written, real, same):
    assert ax.same_title(written, real) is same


@pytest.mark.parametrize(("first_asked", "now", "wait"), [(None, 100.0, 0.0), (100.0, 100.0, 2.5), (100.0, 101.0, 1.5), (100.0, 110.0, 0.0)])
def test_an_application_gets_a_moment_to_publish_its_window_the_first_time_only(first_asked, now, wait):
    assert ax.settle_delay(first_asked, now) == wait


# ---------------------------------------------------------------- menus, on a fake menu bar

def item(title, *inside, enabled=True):
    """A menu item; with `inside`, one that opens a submenu."""
    children = [{"AXRole": "AXMenu", "AXChildren": list(inside)}] if inside else []
    return {"AXRole": "AXMenuItem", "AXTitle": title, "AXEnabled": enabled, "AXChildren": children}


@pytest.fixture
def finder(monkeypatch):
    pressed = []
    app = {"AXMenuBar": {"AXChildren": [
        item("Apple", item("About This Mac")),
        item("File", item("New Folder"), item("Rename", enabled=False), item("Open With", item("TextEdit"), item("Other…"))),
        item("View", item("Sort By", item("Name"), item("Size"))),
    ]}}
    monkeypatch.setattr(ax, "attribute", lambda element, name: element.get(name))
    monkeypatch.setattr(ax, "press", lambda element: pressed.append(element["AXTitle"]) or True)
    return app, pressed


def test_a_menu_item_is_pressed_by_its_path(finder):
    app, pressed = finder
    assert ax.choose_menu(app, ["File", "New Folder"])[0] == "done"
    assert ax.choose_menu(app, ["view", "sort by", "size"])[0] == "done"
    assert ax.choose_menu(app, ["File", "Open With", "other..."])[0] == "done"
    assert pressed == ["New Folder", "Size", "Other…"]


def test_a_path_that_stops_on_a_menu_lists_it_and_opens_nothing(finder):
    app, pressed = finder
    assert ax.choose_menu(app, ["File"]) == ("submenu", ["New Folder", "Rename", "Open With"])
    assert ax.choose_menu(app, ["View", "Sort By"]) == ("submenu", ["Name", "Size"])
    assert pressed == []


def test_an_unknown_item_says_what_is_there_instead(finder):
    app, pressed = finder
    assert ax.choose_menu(app, ["Fichier"]) == ("missing", ["Apple", "File", "View"])
    assert ax.choose_menu(app, ["File", "Save"]) == ("missing", ["New Folder", "Rename", "Open With"])
    assert pressed == []


def test_a_greyed_item_is_not_pressed(finder):
    app, pressed = finder
    assert ax.choose_menu(app, ["File", "Rename"])[0] == "disabled"
    assert pressed == []


def test_an_application_without_a_menu_bar(finder):
    assert ax.choose_menu({}, ["File"]) == ("missing", [])
