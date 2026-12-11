"""Evaluate a JS file in the CDP page and print the JSON result."""
import asyncio, json, os, sys, urllib.request

PORT = int(os.environ.get("CDP_PORT", "9222"))

async def main(path):
    import websockets
    info = json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/list"))
    page = next(t for t in info if t["type"] == "page")
    src = open(path, encoding="utf-8").read()
    async with websockets.connect(page["webSocketDebuggerUrl"], max_size=60_000_000) as ws:
        await ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate",
                                  "params": {"expression": src, "returnByValue": True,
                                             "awaitPromise": True}}))
        while True:
            msg = json.loads(await ws.recv())
            if msg.get("id") == 1:
                print(json.dumps(msg["result"], ensure_ascii=False)[:2000])
                return

asyncio.run(main(sys.argv[1]))