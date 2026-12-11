import sys, os, subprocess
_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _SRC)
sys.path.insert(0, os.path.join(_REPO, "interfaces", "src"))
from dexter_client_linux import portal, store

p = portal.Portal(); p.register_identity("io.dsh.ComputerUse")
tok = store.Store().get("remote_desktop", {}).get("restore_token")
s = p.open_remote_desktop(portal.DEVICE_KEYBOARD | portal.DEVICE_POINTER, clipboard=False, restore_token=tok, timeout_s=180)
fd = p.connect_to_eis(s)
print("eis fd", fd, flush=True)
os.set_inheritable(fd, True)
r = subprocess.run(["/tmp/eitest", str(fd)], pass_fds=(fd,), timeout=60)
print("rc", r.returncode, flush=True)