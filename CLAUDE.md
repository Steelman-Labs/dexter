# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this repo is

`fusion-vla` is a fork of [Steelman-Labs/dexter](https://github.com/Steelman-Labs/dexter) (Apache 2.0), independently evolved under the Fusion ecosystem. Dexter-1 is a 0.8B vision-language-action model for computer use: a server produces model predictions (mouse actions) from a stream of frames and mouse states sent by a client.

Fork positioning: the **low-level VLA execution tier** of Fusion's hybrid computer-use stack (grounding VLM = fusion-osagent, planner = fusion-mlx, VLA policy = this repo). Fork goals tracked in [issues](https://github.com/dahai80/fusion-vla/issues):

- **Pointing mode** (issue #2, upstream request Steelman-Labs/dexter#72): stateless grounding queries decoupled from episode pointer state.
- **Epoch cancellation** (issue #1): cooperative abort of in-flight action-chunk inference when the controlling agent's epoch fence advances.
- **Ops integration**: fusion-supervisor worker entry, registered port, `fusion-trainer` trajectory loop.

Weights stay upstream ([SteelmanLabs/Dexter-1-0.8B](https://huggingface.co/SteelmanLabs/Dexter-1-0.8B)); this fork evolves code only.

## Git / upstream workflow

- `origin` = `git@github.com:dahai80/fusion-vla.git`, `upstream` = `git@github.com:Steelman-Labs/dexter.git`. Both remotes stay configured.
- Upstream history is preserved for rebase/cherry-pick. Upstream features are cherry-picked from `upstream/main`; fork-only changes (pointing mode, epoch cancellation) live alongside, not on rewritten history.
- All GitHub operations (commits, PRs, issues) are English-only. Code comments and log messages are English-only. Commits carry no AI attribution lines.

## Commands

Two separate uv workspaces — the root one (light packages) and `src/server` (model code). Both must be synced for a full test run:

```bash
uv sync                                        # root workspace (client, interfaces, adapters, setup, mcp)
cd src/server && uv sync                       # server workspace (torch/transformers/lerobot/mlx)

uv run ruff check                              # lint (root workspace code)
uv run lint-imports                            # enforce package layering contracts
uv run pytest -q                               # root tests: tests/{interfaces,client,adapters,setup,mcp}
cd src/server && uv run pytest -q              # server tests: tests/server (run from src/server so model deps resolve)

uv run pytest tests/client/test_session.py -q                       # single file (root)
uv run pytest tests/client/test_session.py::test_name -v            # single test (root)
cd src/server && uv run pytest tests/server/test_serve.py -q        # single file (server)
```

Test markers:

- `-m 'not integration'` is the default at root (`integration` tests install packages into a fresh environment).
- Server tests: `-m 'not slow'` is the default; `slow` tests load a real checkpoint or run heavy inference. The server tests download model config files (see `.github/workflows/ci.yml`) — offline runs need those cached.

Releases: every package carries the release version — bump `version` in all `pyproject.toml` files and `package.json` together, then tag `vX.Y.Z` (release PRs merge to `main`).

## Architecture

Monorepo of small hatchling packages under two uv workspaces.

### Root workspace (light packages — no torch/transformers)

| Package | Path | Import | Role |
|---|---|---|---|
| `dexter-interfaces` | `src/interfaces` | `vla_protocol`, `vla_client` | Wire protocol (msgpack over WebSocket) + session client that speaks it |
| `dexter-client` | `src/client` | `dexter_client` | High-level harness client: batches, pointer retries, adapters facade (re-exports `vla_client`) |
| `dexter-adapter-{mac,windows,linux}` | `src/adapters/*` | `dexter_adapter_*` | Per-OS screen capture, input injection, mouse watching (X11/Wayland on Linux) |
| `dexter-setup` | `src/setup` | `dexter_setup` | Plugin setup/install flow, credentials, local server management |
| `dexter-mcp` | `src/mcp` | `dexter_mcp` | MCP server exposing Dexter tools to agents |

`plugins/dexter` and `plugins/dexter-windows` are Claude Code / pi plugin wrappers (each registers an MCP server named `dexter`); `.claude-plugin/marketplace.json` + root `package.json` ("pi-package") define the marketplaces. Install only one of `dexter` / `dexter-windows` per machine.

### Server workspace (`src/server`, Python 3.13 only)

- `dexter_server` — session layer: one step per fire, episode state, WebSocket server (`dexter-server serve --device mlx|cuda:0`), idle auto-stop.
- `dexter_model` — model-agnostic runner interface + `model_settings.json` handling (play numbers, step-status thresholds from the HF checkpoint).
- `dexter_mlx` — MLX runner (Apple Silicon, higher latency); PyTorch path lives in `dexter_model`/`dexter_server` with `--device cuda:0`.

### Layering (enforced by import-linter — `uv run lint-imports`)

Contracts in root `pyproject.toml`, broken by CI:

- `vla_protocol` imports no other package of this repo.
- Light packages (`vla_protocol`, `vla_client`, `dexter_client`, all adapters, `dexter_setup`, `dexter_mcp`) never import `dexter_server`, `dexter_model`, torch, transformers, lerobot, or peft.
- `dexter_client` imports no adapter, setup, or plugin package — the caller picks the adapter.
- Adapters import neither setup nor the plugin; setup never imports the plugin.

Respect these boundaries when adding imports; new cross-layer needs belong in `vla_protocol` or `dexter_client`, not ad-hoc imports.

### Client/server model

The client streams frames and drives steps (`Pointer`, `Type`, `Key`, `Wait`) in batches; the server runs the policy per step and streams press/scroll points back. A failed step holds the batch at itself; user mouse takeover (`UserTookControl`) ends the session. Protocol changes touch `src/interfaces/vla_protocol/messages.py` first, then client and server together.
