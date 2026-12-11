import sys, threading, time
_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _SRC)
sys.path.insert(0, os.path.join(_REPO, "interfaces", "src"))
from dexter_client_linux import consent, portal
from dexter_client_linux.kwin import KwinBridge
from dexter_client_linux.uinput import UinputPointer

B = KwinBridge(); B.load(); B.wait_ready(8)
P = UinputPointer(5360, 1762)
P.move(2600, 900)  # park the pointer away from the dialog first
result = {}
def run():
    conn = portal.bus()
    p = portal.Portal(conn)
    p.register_identity("io.dsh.ComputerUse")
    st = portal.Store()
    try:
        res = p.open_screencast(portal.CaptureOptions(monitor="*", multiple=True),
                                restore_token=st.get("token:capture"))
        result["ok"] = (res.streams[0].size if res.streams else None)
        result["token"] = bool(res.restore_token)
        if res.restore_token:
            st.set("token:capture", res.restore_token)
    except Exception as exc:
        result["err"] = repr(exc)
    finally:
        p.close_session(res.session) if "res" in dir() else None

th = threading.Thread(target=run, daemon=True); th.start()
info = None
for i in range(40):
    w = consent.find_dialog(B)
    if w:
        print("dialog", w["x"], w["y"], w["w"], w["h"], flush=True)
        info = consent.DialogAccepter(B, P).accept(w)
        break
    time.sleep(0.5)
print("accepted", info, flush=True)
th.join(120)
print("result", result, flush=True)
P.close(); B.close()