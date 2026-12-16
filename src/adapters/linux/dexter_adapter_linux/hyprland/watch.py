import threading

from dexter_adapter_linux.hyprland import config
from dexter_adapter_linux.hyprland.link import Link
from dexter_client.adapter import UserMouseHandler, WatchFailureHandler


class HyprlandMouseWatch:
    """Polls the cursor through Hyprland's socket, which has no event for pointer motion."""

    def __init__(self, link: Link, callback: UserMouseHandler, on_failure: WatchFailureHandler) -> None:
        self.link = link
        self.callback = callback
        self.on_failure = on_failure
        self.stopped = threading.Event()
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        self.link.user_moved = self.callback
        self.thread = threading.Thread(target=self.poll, name="hyprland-mouse-watch", daemon=True)
        self.thread.start()

    def poll(self) -> None:
        try:
            while not self.stopped.wait(config.CURSOR_POLL_S):
                self.link.check()
        except Exception as error:  # noqa: BLE001
            if not self.stopped.is_set():
                self.on_failure(error)

    def stop(self) -> None:
        self.stopped.set()
        self.link.user_moved = None
        thread = self.thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(config.STOP_JOIN_S)
