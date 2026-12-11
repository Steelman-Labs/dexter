import sys, time
_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _SRC)
sys.path.insert(0, os.path.join(_REPO, "interfaces", "src"))
from dexter_client_linux import eis, portal

p = portal.Portal(); p.register_identity("io.dsh.ComputerUse")
iface = portal.REMOTE_DESKTOP_IFACE
s = p.create_session(iface)
print("session", s, flush=True)
opts = {"handle_token": __import__("gi").repository.GLib.Variant("s", portal._token()),
        "types": __import__("gi").repository.GLib.Variant("u", portal.DEVICE_KEYBOARD | portal.DEVICE_POINTER)}
p._session_request(iface, "SelectDevices", s, opts, 180.0)
print("devices selected", flush=True)
ropts = {"handle_token": __import__("gi").repository.GLib.Variant("s", portal._token()),
         "types": __import__("gi").repository.GLib.Variant("u", portal.SOURCE_MONITOR),
         "multiple": __import__("gi").repository.GLib.Variant("b", False),
         "cursor_mode": __import__("gi").repository.GLib.Variant("u", portal.CURSOR_EMBEDDED),
         }
p._session_request(portal.SCREENCAST_IFACE, "SelectSources", s, ropts, 180.0)
print("sources selected", flush=True)
t0 = time.monotonic()
start = p._session_request(iface, "Start", s, {"handle_token": __import__("gi").repository.GLib.Variant("s", portal._token())}, 180.0, parent_window="")
print("started in", round(time.monotonic() - t0, 1), "streams", len(start.get("streams", [])), flush=True)
fd = p.connect_to_eis(s)
inp = eis.EisInput(fd)
print("ready", inp.wait_ready(10), flush=True)
print("devices", inp.devices, flush=True)
inp.close()