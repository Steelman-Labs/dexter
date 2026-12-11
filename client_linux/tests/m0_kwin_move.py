import sys, json, time
_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _SRC)
sys.path.insert(0, os.path.join(_REPO, "interfaces", "src"))
from dexter_client_linux.kwin import KwinBridge

b = KwinBridge(); b.load(); print("ready", b.wait_ready(10), flush=True)
w = b.windows()
target = None
for win in w["windows"]:
    if "playground" in win["title"].lower():
        target = win
print("target", json.dumps(target), flush=True)
if target:
    print("activate", b.activate(target["uuid"]), flush=True)
    print("geometry", b.geometry(target["uuid"], 1980, 40, 1366, 808), flush=True)
    time.sleep(0.5)
    print("after", json.dumps(b.call("info", uuid=target["uuid"])["window"]), flush=True)
b.close()