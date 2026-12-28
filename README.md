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

#### Background mode

Desktop installs omit the Chrome adapter and Playwright. For background mode, install Google Chrome and use Dexter 0.1.7 or later. Set `DEXTER_CHROME=1` in the plugin launcher environment and restart the plugin. For a direct install, request `dexter-mcp[chrome]` instead of `dexter-mcp`.

Start with `act` and `{"background_url":"https://example.org/"}`. Dexter returns a frame of one hidden page. The fixed 1512 by 982 viewport matches a supported model resolution and keeps page coordinates stable. Use the usual actions there. To navigate, call `act` with `{"actions":[{"id":"next","tool":"open_url","url":"https://example.org/next"}]}`. Use pages that need no login. Chrome starts with an empty profile. It can reach local services. Only navigate to trusted addresses, since the model receives page images. If a dropdown hides its options, focus it and use the arrow keys, then Enter. New tabs end the session. File pickers and downloads are not supported. Call `close` to discard the profile. Omit `background_url` on the next session to use the real desktop.

#### What the launchers need

- macOS: the launcher installs the plugin with `uv` from this repository. Grant Screen Recording and Accessibility when macOS asks.
- Windows: Windows x64 and nothing beyond PowerShell. To scroll, set the mouse wheel to scroll multiple lines at a time in Settings, Bluetooth & devices, Mouse. Dexter refuses a scroll under the one screen setting. Windows on ARM is not supported, because the screen capture package has no ARM64 build. The launcher downloads a pinned `uv`, Python 3.13 and the release wheels into the plugin data folder.
- Linux: `curl` or `wget`, `sha256sum` and `tar`. The launcher downloads the same files as on Windows. No compiler or `git` is needed. The Linux wheels need glibc 2.39 or newer, such as Ubuntu 24.04, on x86_64 or aarch64.

#### Linux desktops

Dexter runs under X11 and under Wayland.

- X11 needs the XTEST and XInput2 extensions, which every common X server has.
- Wayland needs `xdg-desktop-portal` with the RemoteDesktop and ScreenCast portals and PipeWire. GNOME 46 is tested.
- On Wayland, the desktop asks once to share a screen. Tick "Allow Remote Interaction" and share. Dexter saves the portal's restore token, so later sessions open without asking.
- On Wayland, Dexter types only printable ASCII, because the portal gives no access to the keyboard layout. Other characters raise an error before anything is typed.

## Running the server

Serving Dexter-1 requires a server producing model predictions and a special client.

The server stops by itself after 15 minutes without use, so a forgotten one does not hold memory. A message from a connected client counts as use, and an open silent session does not. Set another limit with `--idle-stop-min`, or pass `--keep-running` to turn the stop off. When the MCP runs the server on your computer, the next session starts it again.

### Local Mac

On a Mac with Apple silicon you can quickly try the model by serving locally via MLX.

The simplest way is to ask your agent to click something. In the setup form that asks where the model runs, pick the Mac option.

Alternatively, run the server with this command:
```
cd src/server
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
cd dexter/src/server
uv sync
uv run dexter-server serve --host 0.0.0.0 --port 8765 --device cuda:0 --keep-running
```

Connect to `ws://<RUNPOD_PUBLIC_IP>:<RUNPOD_TCP_PORT_8765>/ws`.

Important: make sure to expose a TCP port over the usual HTTP.

### GPU on Windows

The pytorch server also runs on Windows with an NVIDIA GPU. On Windows, `uv sync` takes torch and torchvision with CUDA 12.8 from the PyTorch index:
```
cd src/server
uv sync
uv run dexter-server serve --host 127.0.0.1 --port 8765 --device cuda:0
```

The setup form of the plugin can also install and run this server for you on Windows, Linux and Mac.

### Intel Arc

To run the pytorch server on an Intel Arc GPU on Windows or Linux, install the server dependencies without CUDA torch and torchvision, then install the matching XPU builds from the PyTorch XPU index. See [Intel's driver requirements](https://www.intel.com/content/www/us/en/developer/articles/tool/pytorch-prerequisites-for-intel-gpu/2-10.html).
```
cd src/server
uv sync --no-install-package torch --no-install-package torchvision
uv pip install --python .venv --torch-backend=xpu torch==2.10.0 torchvision==0.25.0
uv run --no-sync dexter-server serve --host 127.0.0.1 --port 8765 --device xpu:0
```

Keep `--no-sync` so `uv` does not replace the XPU packages with the CUDA build from the lock file. On Linux, also pass `--no-install-package triton` to `uv sync` so it does not clash with `triton-xpu`, and set `SYCL_CACHE_PERSISTENT=1` to keep compiled GPU kernels across restarts. If you have more than one XPU device, pass its index such as `xpu:1`. In the plugin setup form, choose "My own server" and connect to `ws://127.0.0.1:8765/ws`.

### Model settings

The server reads the model's name, play numbers and step status thresholds from `model_settings.json`, which comes with the model from Hugging Face. A step ends when the model's complete or impossible probability reaches its threshold.

To serve other numbers, copy that file, edit it and pass it with `--settings` or the `DEXTER_MODEL_SETTINGS` variable:
```
uv run dexter-server serve --host 127.0.0.1 --port 8765 --device mlx --settings my_settings.json
```

The server refuses a file with a missing or unknown key and logs the numbers it serves at start.

## Using Dexter in your own harness

Skip the MCP and drive Dexter from your own agent loop with the `dexter-client` package. Your planner reads a screenshot and decides the steps. Dexter plays them on the real screen.

Install `dexter-client` with the package for your system: `dexter-adapter-mac`, `dexter-adapter-windows` or `dexter-adapter-linux`. The release attaches all of them as wheels:
```
V=0.1.7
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
- By default, a click, double-click, hold or drag ends when the model lets go of the button, and a scroll ends when the model says it is done. Pass `end=EndRule.STATUS` to end when the model says it is done, for a hover or several clicks. Pass `end=EndRule.RELEASE` to ignore what the model says. A hover also needs `needs_input=False`.
- A `Pointer` step that did not do its job fails with `PointerFailed` and holds the batch. The error's `end` holds what the model did. A scroll that reaches its timeout still passes, except with `EndRule.STATUS`.
- A press outside the pointer's view fails the step before it reaches the screen. A button that is held releases first. Every pointer step, whatever ends it, releases a held button before it hands back.
- `Pointer` takes `idle_s` to end a try that has not pressed or scrolled that many seconds after the model's first answer. `timeout_retries` plays again a try that timed out with no input. `idle_replays` plays again a try the model ended complete with no input. `timeout_s` bounds the whole call, all tries together, and a try gets what is left of it. A call never retries more than the larger of `timeout_retries` and `idle_replays`, and each kind stays within its own count. A try that pressed or scrolled never plays again.
- `pointer_outcome(end, frame_place(frame))` describes a `PointerEnd` in words, with each press as a pixel of the frame your planner saw.
- `session.pause(reason)` lets the playing step end and starts no other step until `session.resume(reason)`. Use it while the user types or answers a question. The report lists the paused reasons in `paused_for`.
- `Wait(seconds, still_s=0.5)` ends early once the screen has changed and then stayed still for `still_s`.
- A batch or edit with a key name the system does not know is refused before anything plays. `session.require_keys(keys)` checks key names on their own.
- Each `StepResult` counts in `failures` how often its id failed in the session.
- `connect` and `open_session` take `trace_dir`. Each pointer step then writes `pointer.jsonl` and the frames the model got into a folder named after the step id.
- `dexter_client` exports the screen, state and model types an app needs, such as `Rect`, `ScreenPoint`, `WindowInfo`, `SessionState` and `ModelInfo`. `hosted_models(address)` lists the models of the hosted server.

- Pick the adapter for your system: `MacAdapter` from `dexter_adapter_mac`, `WindowsAdapter` from `dexter_adapter_windows`, and `X11Adapter` or `WaylandAdapter` from `dexter_adapter_linux`. `WaylandAdapter` takes a store with `load`, `replace` and `clear` for the portal restore token.
- For the hosted server, use `ServerAddress("https://api.steelmanlabs.com", key)`, and pass a model name as a third argument to pick a model.
- The hosted server ends a session after 300 seconds without activity. Call `session.keepalive()` when your planner thinks longer than that.
- When the user moves the mouse during a step, the session ends with `UserTookControl`. When Dexter can no longer watch the user's mouse, it ends with `TakeoverLost`. Open a new session to go on.
- Only one session holds the screen at a time. A second one raises `ScreenBusy`.
- A missing system permission raises `PermissionMissing` with what is missing and how to grant it.
- Every error the client raises is a `SessionError`, so `except SessionError` catches `ScreenBusy`, `PermissionMissing`, `KeyRefused`, `UserTookControl`, `TakeoverLost` and `PointerFailed`.
- One adapter instance serves one session at a time. For a desktop, `connect` acquires the screen lock, enters `permissions()`, gets `desktop()`, starts `watch_mouse()` and gets `capture()`.
- To keep the desktop free, pass `ChromeAdapter("https://example.org/", (1512, 982))` from `dexter_adapter_chrome` to `connect`. Install the `dexter-adapter-chrome` wheel alongside `dexter-client`. Use `session.submit([OpenUrl("https://example.org/next")])` with `OpenUrl` from `dexter_client`. A desktop session rejects the whole batch or edit before it plays any action if it contains `OpenUrl`.

## Development

```
uv sync
uv run pytest
cd src/server && uv sync && uv run pytest
```

## License

Apache 2.0.
