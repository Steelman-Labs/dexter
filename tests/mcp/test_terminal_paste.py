import threading
from unittest.mock import Mock

from dexter_client.actions import Controls
from dexter_mcp.tools import TypeSpec


def test_terminal_paste_uses_the_desktop_shortcut():
    desktop = Mock()
    stopped = threading.Event()
    action = TypeSpec(id="paste", tool="type", paste="terminal", text="Привет").action(None, None)
    action.run(Controls(Mock(), desktop), stopped)
    desktop.paste_terminal.assert_called_once_with("Привет", stopped)
