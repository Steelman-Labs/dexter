import sys, os, subprocess, select, ctypes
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
lib.ei_new.restype = ctypes.c_void_p
lib.ei_new.argtypes = [ctypes.c_void_p]
lib.ei_configure_name.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
lib.ei_setup_backend_fd.restype = ctypes.c_int
lib.ei_setup_backend_fd.argtypes = [ctypes.c_void_p, ctypes.c_int]
lib.ei_get_fd.restype = ctypes.c_int
lib.ei_get_fd.argtypes = [ctypes.c_void_p]
lib.ei_dispatch.argtypes = [ctypes.c_void_p]
lib.ei_get_event.restype = ctypes.c_void_p
lib.ei_get_event.argtypes = [ctypes.c_void_p]
lib.ei_event_get_type.restype = ctypes.c_int
lib.ei_event_get_type.argtypes = [ctypes.c_void_p]
lib.ei_event_get_seat.restype = ctypes.c_void_p
lib.ei_event_get_seat.argtypes = [ctypes.c_void_p]
lib.ei_event_get_device.restype = ctypes.c_void_p
lib.ei_event_get_device.argtypes = [ctypes.c_void_p]
lib.ei_event_unref.argtypes = [ctypes.c_void_p]
lib.ei_seat_bind_capabilities.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
lib.ei_device_get_name.restype = ctypes.c_char_p
lib.ei_device_get_name.argtypes = [ctypes.c_void_p]

ei = lib.ei_new(None)
lib.ei_configure_name(ei, b"dshcu-eitest")
print("setup rc", lib.ei_setup_backend_fd(ei, fd), flush=True)
eifd = lib.ei_get_fd(ei)
print("eifd", eifd, flush=True)
ready = False
for i in range(200):
    r, _, _ = select.select([eifd], [], [], 0.1)
    if not r:
        continue
    lib.ei_dispatch(ei)
    while True:
        ev = lib.ei_get_event(ei)
        if not ev:
            break
        t = lib.ei_event_get_type(ev)
        print("event", t, flush=True)
        if t == E.EI_EVENT_SEAT_ADDED:
            seat = lib.ei_event_get_seat(ev)
            lib.ei_seat_bind_capabilities(seat, E.EI_DEVICE_CAP_POINTER_ABSOLUTE, None)
            print("bound abs only", flush=True)
        if t == E.EI_EVENT_DEVICE_ADDED:
            dev = lib.ei_event_get_device(ev)
            print("device", lib.ei_device_get_name(dev), flush=True)
            ready = True
        lib.ei_event_unref(ev)
    if ready:
        break
print("ready", ready, flush=True)