import sys, time
from pathlib import Path
_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _SRC)
sys.path.insert(0, os.path.join(_REPO, "interfaces", "src"))
from dexter_client_linux import eis, portal, store

p = portal.Portal(); p.register_identity("io.dsh.ComputerUse")
tok = store.Store().get("remote_desktop", {}).get("restore_token")
s = p.open_remote_desktop(portal.DEVICE_KEYBOARD | portal.DEVICE_POINTER, clipboard=False, restore_token=tok, timeout_s=180)
fd = p.connect_to_eis(s)
print("fd", fd, flush=True)
inp = eis.EisInput(fd)
orig = inp._handle
def spy(ev):
    t = inp._lib.ei_event_get_type(ev)
    print("event type", t, flush=True)
    return orig(ev)
inp._handle = spy
time.sleep(4)
print("devices", inp.devices, flush=True)
print("connected", inp._connected.is_set(), "dead", inp._dead, flush=True)
inp.close()