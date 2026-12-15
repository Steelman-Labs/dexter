from vla_client.screen import choose_display
from vla_protocol import Rect

MAIN = Rect(0, 0, 1352, 878)
EXTERNAL = Rect(-309, -1152, 2048, 1152)


def test_main_by_default() -> None:
    assert choose_display([MAIN, EXTERNAL], "") == MAIN
    assert choose_display([MAIN, EXTERNAL], "main") == MAIN


def test_external_and_index() -> None:
    assert choose_display([MAIN, EXTERNAL], "external") == EXTERNAL
    assert choose_display([MAIN, EXTERNAL], "1") == EXTERNAL


def test_missing_display_falls_back_to_main() -> None:
    assert choose_display([MAIN], "external") == MAIN
    assert choose_display([MAIN], "3") == MAIN
    assert choose_display([MAIN, EXTERNAL], "nonsense") == MAIN
