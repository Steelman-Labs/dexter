# Dexter-1

Dexter-1 is a 0.8B vision-language-action model for computer use.

You can prompt it to perform simple mouse actions in any graphical user interface: moving the cursor, left and right click, double click, drag-and-drop and scroll. It requires a client to send a stream of frames and mouse states, and a server to produce model predictions. 

The weights are on Hugging Face at [SteelmanLabs/Dexter-1-0.8B](https://huggingface.co/SteelmanLabs/Dexter-1-0.8B).

Read the release post for details: [Dexter-1 0.8B](https://steelmanlabs.com/blog/dexter-1-08b).

## Quick start

Tell your agent:
```
Please install SteelmanLabs/Dexter-1, I want to try it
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

### Status-only mouse control

Set `DEXTER_STATUS_ONLY=1` in the MCP environment when another tool identifies targets and verifies the result. The MCP then returns session and queue status instead of screenshots, display details, and window lists. This setting changes MCP replies; it does not change where inference runs. Use the local MLX server to keep model input on the Mac.

Configure the server before opening this connection; status-only mode does not offer setup. Open with `act({})`. When ready, send one `pointer` with a window number as `view`. This session accepts no second gesture. Poll with an empty `act`. A release or completion still needs verification in the target application. A timeout, refusal, stop, or error does not prove that nothing changed. Close, verify, and never repeat an uncertain submission.

While the session watches the mouse, the first watched event from another process stops input, including while idle. The takeover survives `close`: the same MCP connection cannot reopen the mouse. Stop all input until the user resumes work with a new connection. This is not a lock on other desktop tools and does not monitor the desktop after close. The default interactive mode keeps its batch and takeover behavior.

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

## Development

```
uv sync
uv run pytest
cd server && uv sync && uv run pytest
```

## License

Apache 2.0.
