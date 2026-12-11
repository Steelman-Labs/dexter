import subprocess
import sys

import dexter_base.player
from dexter_base.config import TOOK_CONTROL
from dexter_base.mouse import ButtonName, RawMouse
from dexter_client.player import Player, Pointer, merge


def test_player_imports_without_quartz_in_a_fresh_interpreter():
    code = (
        "import sys\n"
        "import dexter_base.player\n"
        "assert 'Quartz' not in sys.modules, 'importing dexter_base.player pulled in Quartz'\n"
        "import dexter_client.player\n"
        "assert 'Quartz' not in sys.modules, 'importing dexter_client.player pulled in Quartz'\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_compatibility_reexports_are_the_same_objects():
    assert Player is dexter_base.player.Player
    assert Pointer is dexter_base.player.Pointer
    assert merge is dexter_base.player.merge
    assert ButtonName.__args__ == ("left", "right")
    assert RawMouse is not None
    assert TOOK_CONTROL.shown() == (
        "session closed: the user took control of the mouse. Ask the user before you go on. "
        "Then call close, and the next act opens a new session"
    )
