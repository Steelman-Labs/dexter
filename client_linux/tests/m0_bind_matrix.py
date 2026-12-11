import sys, time
_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _SRC)
sys.path.insert(0, os.path.join(_REPO, "interfaces", "src"))
from dexter_client_linux import portal, store, eis as E

p = portal.Portal(); p.register_identity("io.dsh.ComputerUse")
tok = store.Store().get("remote_desktop", {}).get("restore_token")
for label, caps in (("abs", E.EI_DEVICE_CAP_POINTER_ABSOLUTE),
                    ("abs+btn", E.EI_DEVICE_CAP_POINTER_ABSOLUTE | E.EI_DEVICE_CAP_BUTTON),
                    ("all", E.EI_DEVICE_CAP_POINTER_ABSOLUTE | E.EI_DEVICE_CAP_BUTTON | E.EI_DEVICE_CAP_SCROLL | E.EI_DEVICE_CAP_KEYBOARD)):
    s = p.open_remote_desktop(portal.DEVICE_KEYBOARD | portal.DEVICE_POINTER, clipboard=False, restore_token=tok, timeout_s=180)
    fd = p.connect_to_eis(s)
    inp = E.EisInput(fd, bind_caps=caps)
    ok = inp.wait_ready(5)
    print(label, "ready", ok, "devices", len(inp.devices), flush=True)
    inp.close()
    time.sleep(0.5)