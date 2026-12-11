import sys, json, time
_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _SRC)
sys.path.insert(0, os.path.join(_REPO, "interfaces", "src"))
from dexter_client_linux.kwin import KwinBridge

b = KwinBridge()
print("script id", b.load(), flush=True)
print("ready", b.wait_ready(10), flush=True)
info = b.outputs()
print("outputs", json.dumps(info["outputs"]), "virtual", info["virtual"], flush=True)
w = b.windows()
print("active", w["active"], "cursor", w["cursor"], "n", len(w["windows"]), flush=True)
for win in w["windows"][:8]:
    print(" ", win["uuid"][:12], win["cls"], "|", win["title"][:40], win["x"], win["y"], win["w"], win["h"], win["output"], flush=True)
b.close()