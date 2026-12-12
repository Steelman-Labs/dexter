# Dexter-1

Dexter-1 is a 0.8B vision-language-action model for computer use.

You can prompt it to perform simple mouse actions in any graphical user interface: moving the cursor, left and right click, double click, drag-and-drop and scroll. It requires a client to send a stream of frames and mouse states, and a server to produce model predictions. 

The weights are on Hugging Face at [SteelmanLabs/Dexter-1-0.8B](https://huggingface.co/SteelmanLabs/Dexter-1-0.8B).

Read the release post for details: [Dexter-1 0.8B](https://steelmanlabs.com/blog/dexter-1-08b).

## Quick start

Tell your agent:
```
Please install Steelman-Labs/dexter, I want to try it
```

## Installing the MCP and client

#### Claude Code

```
claude plugin marketplace add Steelman-Labs/dexter
claude plugin install dexter@dexter
```

Then restart Claude Code.

#### Codex

```
codex plugin marketplace add Steelman-Labs/dexter
codex plugin add dexter@dexter
```

#### Pi

```
pi install git:github.com/Steelman-Labs/dexter
pi mcp add dexter --env DEXTER_SERVER_URL=ws://127.0.0.1:8765/ws -- sh ~/.pi/agent/git/github.com/Steelman-Labs/dexter/plugin/bin/run-dexter-mcp.sh ~/.pi/agent/dexter
```

Add `--env DEXTER_API_KEY=<key>` when a key is required.

## Running the server

Serving Dexter-1 requires a server producing model predictions and a special client.

### Local Mac

On a Mac with Apple silicon you can quickly try the model by serving locally via MLX.

The simplest way is to ask your agent to click something. In the setup form that asks where the model runs, pick the Mac option.

Alternatively, run the server with this command:
```
cd server
uv sync
uv run dexter-server serve --host 127.0.0.1 --port 8765 --device mlx
```

The MLX path produces 700ms+ of round-trip latency, which the model was not trained to deal with. Some gestures might fail and overall quality is not great. But it's enough to try.

### Linux Wayland

Start the server on a CUDA machine:

```sh
cd server
uv sync
uv run dexter-server serve --host 127.0.0.1 --port 8765 --device cuda:0
```

Add the Linux MCP to your client configuration. Pass a writable data folder and the plugin folder to its launcher:

```json
{
  "mcpServers": {
    "dexter": {
      "command": "/path/to/plugin/bin/run-dexter-mcp-linux.sh",
      "args": ["/path/to/dexter-data", "/path/to/plugin"],
      "env": {
        "DEXTER_SERVER_URL": "ws://127.0.0.1:8765/ws"
      }
    }
  }
}
```

The plugin's registered `dexter` MCP uses the macOS-only launcher, so on Linux add the config above and leave that registration disabled. The server URL defaults to `ws://127.0.0.1:8765/ws`. Linux setup reads the server URL and optional key from the MCP environment; it does not use setup forms, the macOS Keychain, the hosted API or the waitlist. On Wayland, input uses one persistent evdev UInput device (ASCII typing only), and the x86_64 launcher checks screenshot capture (`spectacle` on Wayland or ImageMagick `import` on X11) and `/dev/uinput` access before starting. Where no evdev wheel is available, its C extension needs a compiler and Python headers.

| Variable | Default | Purpose |
| --- | --- | --- |
| `DEXTER_SERVER_URL` | `ws://127.0.0.1:8765/ws` | Dexter server WebSocket URL (`ws://` or `wss://`). |
| `DEXTER_SERVER_KEY` | unset | Optional key for a server that requires one. |
| `DEXTER_LINUX_INPUT` | `auto` | `auto`, `uinput` or `pynput`; `auto` selects UInput on Wayland and pynput on X11. |
| `DEXTER_CAPTURE_COMMAND` | `spectacle -b -n -o {path}` on Wayland; `import -window root {path}` on X11 | Command that writes a PNG at `{path}` (set for non-KDE Wayland compositors). |
| `DEXTER_DISPLAY` | detected display | Override geometry as `x,y,width,height`; UInput maps one output. |

Linux v1 reports an empty window list and does not detect physical mouse takeover; keep the desktop idle while actions run, and call `close` when done. UInput coordinates map one display at 100% scaling, while `spectacle`/`import` grab all outputs by default—for multi-output setups, set `DEXTER_DISPLAY` to the combined capture pixel geometry. The MCP's first `act` call must have no actions so it can open a session and return a frame; use pixels from that frame for later coordinates.

### GPU on RunPod

Run the pytorch server on any 4090-class GPU.

Runpod example:
```
runpodctl pod create --gpu-id "NVIDIA GeForce RTX 4090" --image runpod/pytorch:1.0.3-cu1281-torch291-ubuntu2404 --ports '8765/tcp,22/tcp'
```

Then on the pod:
```
git clone https://github.com/Steelman-Labs/dexter
cd dexter/server
uv sync
uv run dexter-server serve --host 0.0.0.0 --port 8765 --device cuda:0
```

Connect to `ws://<RUNPOD_PUBLIC_IP>:<RUNPOD_TCP_PORT_8765>/ws`.

Important: make sure to expose a TCP port over the usual HTTP.

### GPU on Windows

The pytorch server also runs on Windows with an NVIDIA GPU. The torch wheel that `uv sync` takes from PyPI has no CUDA there, so replace it:
```
cd server
uv sync
uv pip install torch==2.10.0 torchvision==0.25.0 --index-url https://download.pytorch.org/whl/cu128 --reinstall-package torch --reinstall-package torchvision
uv run --no-sync dexter-server serve --host 127.0.0.1 --port 8765 --device cuda:0
```

The client and the MCP in this repository are for macOS only.

## Development

```
uv sync
uv run pytest
cd server && uv sync && uv run pytest
```

## License

Apache 2.0.
