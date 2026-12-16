import threading

from dexter_adapter_linux.hyprland import config
from dexter_adapter_linux.hyprland.link import Link
from dexter_client.adapter import UserMouseHandler, WatchFailureHandler


class WatchStuck(RuntimeError):
    pass


class HyprlandMouseWatch:
    """Polls the cursor through Hyprland's socket, which has no event for pointer motion.

    Only this thread calls back, also for motion a move of Dexter's noticed first.
    """

    def __init__(self, link: Link, callback: UserMouseHandler, on_failure: WatchFailureHandler) -> None:
        self.link = link
        self.callback = callback
        self.on_failure = on_failure
        self.stopped = threading.Event()
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        self.thread = threading.Thread(target=self.poll, name="hyprland-mouse-watch", daemon=True)
        self.thread.start()

    def poll(self) -> None:
        try:
            while not self.stopped.wait(config.CURSOR_POLL_S):
                for at in self.link.check():
                    if self.stopped.is_set():
                        return
                    self.callback(at)
        except Exception as error:  # noqa: BLE001
            if not self.stopped.is_set():
                self.on_failure(error)

    def stop(self) -> None:
        self.stopped.set()
        thread = self.thread
        if thread is None or thread is threading.current_thread():
            return
        thread.join(config.STOP_JOIN_S)
        if thread.is_alive():
            raise WatchStuck(f"the Hyprland mouse watch did not stop within {config.STOP_JOIN_S:g} s")
