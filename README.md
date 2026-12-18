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

The plugin runs on macOS, Windows and Linux. Install `dexter` on a Mac or Linux and `dexter-windows` on Windows. Install only one of them on a machine, because both register an MCP server named `dexter`.

#### Claude Code

```
claude plugin marketplace add Steelman-Labs/dexter
claude plugin install dexter@dexter
```

On Windows, install `dexter-windows@dexter` instead. Then restart Claude Code.

#### Codex

```
codex plugin marketplace add Steelman-Labs/dexter
codex plugin add dexter@dexter
```

On Windows, add `dexter-windows@dexter` instead.

#### Pi

```
pi install git:github.com/Steelman-Labs/dexter
pi mcp add dexter --env DEXTER_SERVER_URL=ws://127.0.0.1:8765/ws -- sh ~/.pi/agent/git/github.com/Steelman-Labs/dexter/plugins/dexter/bin/run-dexter-mcp.sh ~/.pi/agent/dexter ~/.pi/agent/git/github.com/Steelman-Labs/dexter/plugin
```

Add `--env DEXTER_API_KEY=<key>` when a key is required.

For the hosted API, set `DEXTER_MODEL` to a model name that `GET /api/vla/models` lists, or leave it unset for the API default.

#### What the launchers need

- macOS: the launcher installs the plugin with `uv` from this repository. Grant Screen Recording and Accessibility when macOS asks.
- Windows: Windows x64 and nothing beyond PowerShell. Windows on ARM is not supported, because the screen capture package has no ARM64 build. The launcher downloads a pinned `uv`, Python 3.13 and the release wheels into the plugin data folder.
- Linux: `curl` or `wget`, `sha256sum` and `tar`. The launcher downloads the same files as on Windows. No compiler or `git` is needed. The Linux wheels need glibc 2.39 or newer, such as Ubuntu 24.04, on x86_64 or aarch64.

#### Linux desktops

Dexter runs under X11 and under Wayland. See [KDE Plasma 6](src/adapters/linux/KDE.md) for KWin window selection and focus checks.

- X11 needs the XTEST and XInput2 extensions, which every common X server has.
- Wayland needs `xdg-desktop-portal` with the RemoteDesktop and ScreenCast portals and PipeWire. GNOME 46 is tested.
- On Wayland, the desktop asks once to share a screen. Tick "Allow Remote Interaction" and share. Dexter saves the portal's restore token, so later sessions open without asking.
- Wayland uses printable ASCII by default. Set `DEXTER_WAYLAND_UNICODE=1` to paste Unicode through the clipboard, or pass `clipboard_typing=True` to `WaylandAdapter`. Use `paste="terminal"` on a type action for Ctrl+Shift+V.

Wayland clipboard typing needs one seat, `ext-data-control-v1` and PyWayland. The Linux x86-64 install includes PyWayland. On other architectures install a compatible PyWayland 0.4.19 build separately.

The clipboard helper snapshots the formats offered by the current owner, up to 32 MiB total and six seconds. It restores them after the transfer unless it observes a new owner. A new copy in the narrow gap between the last check and publication can still race the paste. A clipboard manager can read and retain the text. A read does not prove that the intended field received it. Check the frame before submitting a form.

## MCP mouse modes

Set `DEXTER_MOUSE_MODE` in the MCP launch environment. Reconnect that server and check `setup` with `{"check":true}` for the effective mode. The host chooses the policy for the whole server process. A tool call cannot override it. The Python client remains independent.

| Mode | Allowed mouse input |
| --- | --- |
| `auto` (default) | Both `pointer` and direct mouse actions. Only this mode accepts `local_only=true`. |
| `vla-first` | Start each target with `pointer`. One direct correction can replace a held pointer after a timeout, an impossible verdict or a press or scroll blocked by the view guard. |
| `vla-only` | All mouse gestures go through `pointer`. The server omits `click`, `move`, `drag` and `scroll` from the schema and rejects any request containing one, including queue edits. |

All modes retain typing, shortcuts, waits, window management and queue controls. A rejected request leaves any existing batch alone. Use a separate `{"stop":true}` to cancel it.

In `vla-first`, use a tight `view` around the target. After an eligible failure, verify the frame and the remaining queue. Send **one** replacement with the same step ID, without `remove` or `stop`. Coordinates are pixels of the last returned frame. The server checks the resulting screen points against the failed step's original view, including both ends of a drag. A successful replacement resumes the queued steps. Dropping the failed step, retrying it or closing the session discards the previous opportunity.

For example, if the held step was `save` and the Save button is visible at (66, 124) inside the original view, use `{"actions":[{"id":"save","tool":"click","x":66,"y":124}]}`. The server can verify the ID and bounds but cannot identify which control within that rectangle was intended. A `released` or `complete` result never grants a correction. For a visible miss, send a new `pointer` with a fresh ID and refine the instruction or view.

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

### GPU on Windows

The pytorch server also runs on Windows with an NVIDIA GPU. On Windows, `uv sync` takes torch and torchvision with CUDA 12.8 from the PyTorch index:
```
cd server
uv sync
uv run dexter-server serve --host 127.0.0.1 --port 8765 --device cuda:0
```

The setup form of the plugin can also install and run this server for you on Windows, Linux and Mac.

## Using Dexter in your own harness

Skip the MCP and drive Dexter from your own agent loop with the `dexter-client` package. Your planner reads a screenshot and decides the steps. Dexter plays them on the real screen.

Install `dexter-client` with the package for your system: `dexter-adapter-mac`, `dexter-adapter-windows` or `dexter-adapter-linux`. The release attaches all of them as wheels:
```
V=0.1.2
R=https://github.com/Steelman-Labs/dexter/releases/download/v$V
uv pip install "$R/dexter_interfaces-$V-py3-none-any.whl" "$R/dexter_client-$V-py3-none-any.whl" "$R/dexter_adapter_mac-$V-py3-none-any.whl"
```

Set `V` to the release you install. On Windows, install `dexter_adapter_windows-$V-py3-none-any.whl` in place of the Mac wheel. On Linux, install `dexter_adapter_linux-$V-py3-none-manylinux_2_39_x86_64.whl`, or the `aarch64` wheel.

One step of a harness loop:
```python
from dexter_client import BatchStatus, Key, Pointer, ServerAddress, Type, connect
from dexter_adapter_mac import MacAdapter

with connect(MacAdapter(), ServerAddress("ws://127.0.0.1:8765/ws", None)) as session:
    window = next(w.id for w in session.windows() if w.owner == "Safari")
    screenshot = session.frame(window).jpeg
    batch = session.submit([
        Pointer('Click the "Search" field', window),
        Type("rustic bread"),
        Key(["enter"]),
    ])
    result = batch.wait()
    if result.status is BatchStatus.HELD:
        print(result.held.id, result.held.error)
```

Send `screenshot` to your planner, turn its answer into actions, and repeat. A failed step holds the batch at itself, so later steps never land in the wrong place.

- A `Pointer` step returns a `PointerEnd`. It lists each press and scroll the model made as screen points. `Frame.pixel` turns a screen point into a pixel of a frame.
- A `Pointer` step fails with `PointerFailed` and holds the batch when the model says impossible, when it ends with no press and no scroll, or when it times out with a button held. With `EndRule.STATUS`, every timeout fails. The error's `end` holds what the model did. Pass `needs_input=False` for a hover, which never presses.
- A press outside the pointer's view fails the step before it reaches the screen.
- `Pointer` takes `idle_s` to end a try that has not pressed or scrolled that many seconds after the model's first answer. `timeout_retries` plays again a try that timed out with no input. `idle_replays` plays again a try the model ended complete with no input. A try that pressed or scrolled never plays again.
- `pointer_outcome(end, frame_place(frame))` describes a `PointerEnd` in words, with each press as a pixel of the frame your planner saw.
- `session.pause(reason)` lets the playing step end and starts no other step until `session.resume(reason)`. Use it while the user types or answers a question. The report lists the paused reasons in `paused_for`.
- `Wait(seconds, still_s=0.5)` ends early once the screen has changed and then stayed still for `still_s`.
- A batch or edit with a key name the system does not know is refused before anything plays. `session.require_keys(keys)` checks key names on their own.
- Each `StepResult` counts in `failures` how often its id failed in the session.
- `connect` and `open_session` take `trace_dir`. Each pointer step then writes `pointer.jsonl` and the frames the model got into a folder named after the step id.
- `dexter_client` exports the screen, state and model types an app needs, such as `Rect`, `ScreenPoint`, `WindowInfo`, `SessionState` and `ModelInfo`. `hosted_models(address)` lists the models of the hosted server.

- Pick the adapter for your system: `MacAdapter` from `dexter_adapter_mac`, `WindowsAdapter` from `dexter_adapter_windows`, and `X11Adapter` or `WaylandAdapter` from `dexter_adapter_linux`. The Linux package also exports `KdeX11Adapter` and `KdeWaylandAdapter`. `WaylandAdapter` takes a store with `load`, `replace` and `clear` for the portal restore token.
- For the hosted server, use `ServerAddress("https://api.steelmanlabs.com", key)`, and pass a model name as a third argument to pick a model.
- The hosted server ends a session after 300 seconds without activity. Call `session.keepalive()` when your planner thinks longer than that.
- When the user moves the mouse during a step, the session ends with `UserTookControl`. When Dexter can no longer watch the user's mouse, it ends with `TakeoverLost`. Open a new session to go on.
- Only one session holds the screen at a time. A second one raises `ScreenBusy`.
- A missing system permission raises `PermissionMissing` with what is missing and how to grant it.
- Every error the client raises is a `SessionError`, so `except SessionError` catches `ScreenBusy`, `PermissionMissing`, `KeyRefused`, `UserTookControl`, `TakeoverLost` and `PointerFailed`.
- One adapter instance serves one session at a time. `connect` drives it in order: it takes the screen lock, enters `permissions()`, then asks for `desktop()`, `capture()` and `watch_mouse()`. A custom caller that skips `permissions()` gets a `RuntimeError`.

## Development

### Run the Linux plugin from a checkout

From the repository root, install the workspace and build the PipeWire helper for Wayland. The build needs a C compiler, pkg-config and the development files for libpipewire-0.3. On Ubuntu the packages are `build-essential pkg-config libpipewire-0.3-dev`. X11 can skip the helper.

```sh
uv sync --frozen --package dexter-mcp --group dev
.venv/bin/python src/adapters/linux/hatch_build.py
```

Set the MCP command to the absolute path of `.venv/bin/dexter-mcp`. Run the client in the graphical session so it inherits the correct session bus, display and runtime directory. Use the existing setup flow or set `DEXTER_SERVER_URL` to an existing server. A local server usually listens at `ws://127.0.0.1:8765/ws`.

The Codex and Claude Code manifests in [plugins/dexter](plugins/dexter) register the same stdio server. The plugin also includes the planning skill, a launcher for pinned dependencies, and a Playground that opens once on a normal installation. The standard launcher uses release packages. To test the plugin from this checkout, set `DEXTER_MCP_BIN` in the host environment to the absolute path above. This explicitly skips the download and first-run page. Enable only one registration named `dexter`.

### Run the test suites

```
uv sync
uv run pytest
cd src/server && uv sync && uv run pytest
```

## License

Apache 2.0.
