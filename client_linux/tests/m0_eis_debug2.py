import sys, time
_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _SRC)
sys.path.insert(0, os.path.join(_REPO, "interfaces", "src"))
from dexter_client_linux import eis, portal, store

p = portal.Portal(); p.register_identity("io.dsh.ComputerUse")
tok = store.Store().get("remote_desktop", {}).get("restore_token")
s = p.open_remote_desktop(portal.DEVICE_KEYBOARD | portal.DEVICE_POINTER, clipboard=False, restore_token=tok, timeout_s=180)
fd = p.connect_to_eis(s)
inp = eis.EisInput(fd)
orig = inp._handle
def spy(ev):
    t = inp._lib.ei_event_get_type(ev)
    print("event", t, flush=True)
    if t == eis.EI_EVENT_SEAT_ADDED:
        seat = inp._lib.ei_event_get_seat(ev)
        print("  seat ptr", seat, flush=True)
        for caps, label in ((eis.EI_DEVICE_CAP_POINTER_ABSOLUTE | eis.EI_DEVICE_CAP_BUTTON, "abs+btn"),):
            inp._lib.ei_seat_bind_capabilities(seat, caps, None)
            print("  bound", label, flush=True)
        return
    return orig(ev)
inp._handle = spy
time.sleep(5)
print("devices", inp.devices, flush=True)
inp.close()