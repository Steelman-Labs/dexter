import sys, threading, select, ctypes, time
_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _SRC)
sys.path.insert(0, os.path.join(_REPO, "interfaces", "src"))
from dexter_client_linux import portal, store, eis as E

p = portal.Portal(); p.register_identity("io.dsh.ComputerUse")
tok = store.Store().get("remote_desktop", {}).get("restore_token")
s = p.open_remote_desktop(portal.DEVICE_KEYBOARD | portal.DEVICE_POINTER, clipboard=False, restore_token=tok, timeout_s=180)
fd = p.connect_to_eis(s)
print("fd", fd, flush=True)

lib = E._load()
protos = {
 "ei_new": (ctypes.c_void_p, [ctypes.c_void_p]),
 "ei_get_fd": (ctypes.c_int, [ctypes.c_void_p]),
 "ei_dispatch": (None, [ctypes.c_void_p]),
 "ei_get_event": (ctypes.c_void_p, [ctypes.c_void_p]),
 "ei_event_get_type": (ctypes.c_int, [ctypes.c_void_p]),
 "ei_event_get_seat": (ctypes.c_void_p, [ctypes.c_void_p]),
 "ei_event_get_device": (ctypes.c_void_p, [ctypes.c_void_p]),
 "ei_event_unref": (None, [ctypes.c_void_p]),
 "ei_device_get_name": (ctypes.c_char_p, [ctypes.c_void_p]),
}
for name, (res, args) in protos.items():
    f = getattr(lib, name); f.restype = res; f.argtypes = args
lib.ei_configure_name.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
lib.ei_setup_backend_fd.restype = ctypes.c_int
lib.ei_setup_backend_fd.argtypes = [ctypes.c_void_p, ctypes.c_int]
lib.ei_seat_bind_capabilities.argtypes = [ctypes.c_void_p, ctypes.c_uint32]

ei = lib.ei_new(None)
lib.ei_configure_name(ei, b"dshcu-threadtest")
print("setup", lib.ei_setup_backend_fd(ei, fd), flush=True)
eifd = lib.ei_get_fd(ei)
events = []
stop = threading.Event()

def loop():
    while not stop.is_set():
        r, _, _ = select.select([eifd], [], [], 0.1)
        if not r:
            continue
        lib.ei_dispatch(ei)
        while True:
            ev = lib.ei_get_event(ei)
            if not ev:
                break
            t = lib.ei_event_get_type(ev)
            events.append(t)
            if t == E.EI_EVENT_SEAT_ADDED:
                seat = lib.ei_event_get_seat(ev)
                lib.ei_seat_bind_capabilities(seat, E.EI_DEVICE_CAP_POINTER_ABSOLUTE, None)
            lib.ei_event_unref(ev)

th = threading.Thread(target=loop, daemon=True); th.start()
time.sleep(5)
stop.set(); th.join(2)
print("events", events, flush=True)