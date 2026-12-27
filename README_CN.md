# fusion-vla（中文说明）

[English](README.md) | 简体中文

fusion-vla 是 [Steelman-Labs/dexter](https://github.com/Steelman-Labs/dexter)（Apache 2.0）的分支，由 [Fusion 生态](https://github.com/dahai80)以 **fusion-vla** 的名义独立演进。

定位：Fusion 混合计算机操作栈中的**底层 VLA 执行层** —

1. 定位 VLM（找到）— fusion-osagent 双通道感知
2. 大规划器（决策）— fusion-mlx VL 规划器
3. VLA 策略（执行）— **本仓库**（Dexter-1 策略，以高控制频率驱动底层鼠标动作）


与上游的分叉点（见 [issues](https://github.com/dahai80/fusion-vla/issues)），均已交付：

- **指向模式（pointing mode）**（[#2](../../issues/2)，上游请求 [Steelman-Labs/dexter#72](https://github.com/Steelman-Labs/dexter/issues/72)）— 已交付：`PointingRequestMessage` 无需开启会话即可直接查询定位；服务端执行两次 fovea 前向（先取画面中心，再按预测点重新裁剪）。ScreenSpot（n=1272，Dexter-1-0.8B MLX fp16）：acc@0.05 61.7%，acc@0.10 69.7%，中位距离 0.019（协议受限基线：1.3% / 3.7%）。
- **解码循环中的 epoch 取消**（[#1](../../issues/1)）— 已交付：同会话内更高 epoch 的指令会取消进行中的动作块解码（返回 `CancelledMessage`）；更旧或相同 epoch 不受影响。`InstructionMessage` 携带可选 `epoch` 字段，与旧客户端保持线上兼容。
- **运维集成**：supervisor worker 条目、注册端口、proctitle；`fusion-trainer` + osagent `trajectory_dataset.py` 闭合权重演进回路（录制的轨迹用于微调本策略，见 `dexter_train`）。

权重保持使用上游的 [SteelmanLabs/Dexter-1-0.8B](https://huggingface.co/SteelmanLabs/Dexter-1-0.8B)；本分支只演进代码。上游 remote 保留，便于 rebase。

---

# Dexter-1

Dexter-1 是一个用于计算机操作的 0.8B 视觉-语言-动作（VLA）模型。

你可以提示它在任意图形界面中执行简单的鼠标动作：移动光标、左键和右键单击、双击、拖放和滚动。它需要客户端发送画面流和鼠标状态，由服务端产生模型预测。

权重发布在 Hugging Face：[SteelmanLabs/Dexter-1-0.8B](https://huggingface.co/SteelmanLabs/Dexter-1-0.8B)。

发布详情见：[Dexter-1 0.8B](https://steelmanlabs.com/blog/dexter-1-08b)。

## 快速开始

告诉你的 agent：

```
Please install Steelman-Labs/dexter, I want to try it
```

## 安装 MCP 与客户端

插件可运行在 macOS、Windows 和 Linux。Mac 或 Linux 安装 `dexter`，Windows 安装 `dexter-windows`。同一台机器只装一个，因为两者都注册名为 `dexter` 的 MCP 服务器。


#### Claude Code

```
claude plugin marketplace add Steelman-Labs/dexter
claude plugin install dexter@dexter
```

Windows 上改为安装 `dexter-windows@dexter`。装完重启 Claude Code。

#### Codex

```
codex plugin marketplace add Steelman-Labs/dexter
codex plugin add dexter@dexter
```

Windows 上改为添加 `dexter-windows@dexter`。

#### Pi

```
pi install git:github.com/Steelman-Labs/dexter
pi mcp add dexter --env DEXTER_SERVER_URL=ws://127.0.0.1:8765/ws -- sh ~/.pi/agent/git/github.com/Steelman-Labs/dexter/plugins/dexter/bin/run-dexter-mcp.sh ~/.pi/agent/dexter ~/.pi/agent/git/github.com/Steelman-Labs/dexter/plugin
```

需要密钥时加 `--env DEXTER_API_KEY=<key>`。

托管 API 场景下，把 `DEXTER_MODEL` 设为 `GET /api/vla/models` 列出的模型名，不设则用 API 默认模型。

#### 启动器需要什么

- macOS：启动器通过 `uv` 从本仓库安装插件。按 macOS 提示授予屏幕录制与辅助功能权限。
- Windows：需要 Windows x64，除 PowerShell 外无需其他。若要滚动，请在"设置 - 蓝牙和其他设备 - 鼠标"中把滚轮设为一次滚动多行；低于该设置 Dexter 拒绝滚动。不支持 Windows on ARM（屏幕捕获包没有 ARM64 构建）。启动器会把固定版本的 `uv`、Python 3.13 和发布 wheel 下载到插件数据目录。
- Linux：需要 `curl` 或 `wget`、`sha256sum` 和 `tar`。下载内容与 Windows 相同。不需要编译器或 `git`。Linux wheel 需要 glibc 2.39 或更高（如 Ubuntu 24.04），x86_64 或 aarch64。

#### Linux 桌面

Dexter 在 X11 和 Wayland 下均可运行。

- X11 需要 XTEST 和 XInput2 扩展，常见 X server 都有。
- Wayland 需要 `xdg-desktop-portal` 的 RemoteDesktop 与 ScreenCast portal 以及 PipeWire。GNOME 46 已测试。
- Wayland 下桌面会询问共享屏幕一次。勾选"允许远程交互"并共享。Dexter 保存 portal 的恢复令牌，之后的会话无需再次询问。
- Wayland 下 Dexter 只能输入可打印 ASCII，因为 portal 不提供键盘布局；其他字符在输入前会报错。


## 运行服务端

服务 Dexter-1 需要一个产生模型预测的服务端和一个专用客户端。

服务端在 15 分钟无使用后自动停止，避免被遗忘的进程占用内存。已连接客户端的消息算作使用，打开但静默的会话不算。用 `--idle-stop-min` 设置其他时限，或传 `--keep-running` 关闭自动停止。MCP 在你的电脑上运行服务端时，下个会话会自动再次拉起。

### 本地 Mac

在 Apple Silicon 的 Mac 上可以通过 MLX 本地服务模型，最快试用：

最简单的方式是直接让 agent 帮你点击某个东西，在插件询问模型运行位置的表单里选 Mac 选项。

也可以手动运行：

```
cd src/server
uv sync
uv run dexter-server serve --host 127.0.0.1 --port 8765 --device mlx
```

MLX 路径有 700ms+ 的往返延迟，模型训练时并未考虑这种延迟，部分手势可能失败，整体质量一般，但足够试用。

### RunPod GPU

在任意 4090 级 GPU 上运行 pytorch 服务端。

RunPod 示例：

```
runpodctl pod create --gpu-id "NVIDIA GeForce RTX 4090" --image runpod/pytorch:1.0.3-cu1281-torch291-ubuntu2404 --ports '8765/tcp,22/tcp'
```

在 pod 上：

```
git clone https://github.com/Steelman-Labs/dexter
cd dexter/src/server
uv sync
uv run dexter-server serve --host 0.0.0.0 --port 8765 --device cuda:0 --keep-running
```

连接 `ws://<RUNPOD_PUBLIC_IP>:<RUNPOD_TCP_PORT_8765>/ws`。

注意：务必以 TCP 端口方式暴露，而不是常见的 HTTP。

### Windows GPU

pytorch 服务端也支持带 NVIDIA GPU 的 Windows。Windows 上 `uv sync` 会从 PyTorch 索引安装 CUDA 12.8 的 torch 和 torchvision：

```
cd src/server
uv sync
uv run dexter-server serve --host 127.0.0.1 --port 8765 --device cuda:0
```

插件的安装表单也可以替你在 Windows、Linux 和 Mac 上安装并运行服务端。


## 模型设置

服务端从 `model_settings.json` 读取模型名、播放参数和步骤状态阈值；该文件随模型一起来自 Hugging Face。当模型的 complete 或 impossible 概率达到阈值时，一个步骤结束。

要服务其他数值，复制该文件、编辑后用 `--settings` 或 `DEXTER_MODEL_SETTINGS` 变量传入：

```
uv run dexter-server serve --host 127.0.0.1 --port 8765 --device mlx --settings my_settings.json
```

服务端拒绝缺少键或含未知键的文件，并在启动时记录它使用的数值。


## 微调

上游剥离了训练入口（`RuntimeError("this build does not train")`，见 [Steelman-Labs/dexter#74](https://github.com/Steelman-Labs/dexter/issues/74)）。本仓库在 `dexter_train` 包（`src/server/dexter_train/`）中恢复了监督训练路径，复用服务端的批处理流水线（RowPreparer / PyTorchBackend / `loadable_checkpoint`），产出的 checkpoint 与上游布局逐字节兼容，可用同一个 `dexter-server` 服务。

损失：指针 MSE（归一化光标目标）、手势类别交叉熵（步骤解码器的确定性逆映射）、任务状态交叉熵。无扩散——Dexter-1 通过 step expert 确定性解码。

1. 转换数据为 episodes。每个 episode 是 JSONL 一行：`task`、`status`（0 进行中 / 1 完成 / 2 不可能）、`source_wh`、`frames`（2+ 个 JPEG 路径）、`states`（光标历史行，长度为 `n_history_cursor_states`）、`actions`（n x 5 行 `[x, y, left, right, scroll_v]`，wire 空间）、`times`（每条 state 一行）、`held`。包内附带 ScreenSpot 指点数据集转换器：
```
dexter-train-screenspot --data /path/to/screenspot-parquets --out /tmp/episodes
```
2. 训练：
```
dexter-train --episodes /tmp/episodes --base /path/to/Dexter-1-0.8B --out /tmp/tuned --steps 300 --device mps --lr 1e-5 --log-every 25
```
输出目录是完整模型目录（复制 base 文件，`pretrained_model/` 替换为微调权重）——通过 HF 缓存或模型加载器指向它即可用 `dexter-server serve` 服务。Apple Silicon MPS 上 batch size 1 约每秒 3 步。

## 在自己的 harness 中使用 Dexter

跳过 MCP，用 `dexter-client` 包在自己的 agent 循环里驱动 Dexter：你的规划器读截图、决定步骤，Dexter 在真实屏幕上执行。

安装 `dexter-client` 与对应系统的包：`dexter-adapter-mac`、`dexter-adapter-windows` 或 `dexter-adapter-linux`。发布附件提供全部 wheel：

```
V=0.1.0
R=https://github.com/dahai80/fusion-vla/releases/download/v$V-fusion
uv pip install "$R/dexter_interfaces-$V-py3-none-any.whl" "$R/dexter_client-$V-py3-none-any.whl" "$R/dexter_adapter_mac-$V-py3-none-any.whl"
```

把 `V` 设为要安装的发布版本。Windows 换成 `dexter_adapter_windows-$V-py3-none-any.whl`；Linux 用 `dexter_adapter_linux-$V-py3-none-manylinux_2_39_x86_64.whl` 或 `aarch64` 版。

harness 循环中的一步：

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

把 `screenshot` 发给你的规划器，把它的回答转成动作，如此往复。失败的步骤会把批次停在原地，后续步骤永远不会落错位置。

- `Pointer` 步骤返回 `PointerEnd`，列出模型每次按下和滚动的屏幕坐标点。`Frame.pixel` 把屏幕点换算成规划器看到的画面像素。
- 默认情况下，单击、双击、按住或拖动在模型松开按键时结束；滚动在模型表示完成时结束。传 `end=EndRule.STATUS` 可改为模型宣布完成时结束（悬停或多次点击）；传 `end=EndRule.RELEASE` 则忽略模型的说法。悬停还需 `needs_input=False`。
- `Pointer` 步骤没做到就会以 `PointerFailed` 失败并停在原地。错误的 `end` 记录了模型的实际动作。滚动超时仍算通过，`EndRule.STATUS` 下除外。
- 指针视图之外的按下会在触达屏幕前失败。已按下的按键会先松开。无论以何种方式结束，指针步骤在交还前都会松开按住的按键。
- `Pointer` 支持 `idle_s`：模型首次响应后那么久没有任何按下或滚动就结束该次尝试。`timeout_retries` 重放无输入超时的尝试；`idle_replays` 重放模型宣布完成但无输入的尝试。`timeout_s` 限制整次调用的总时长，每次尝试分得剩余时间。重试总次数不超过 `timeout_retries` 与 `idle_replays` 中较大者，且各类各计其数。产生过按下或滚动的尝试不会重放。
- `pointer_outcome(end, frame_place(frame))` 用文字描述 `PointerEnd`，每次按下表示为规划器画面的像素。
- `session.pause(reason)` 让正在执行的步骤收尾，并在 `session.resume(reason)` 前不再开始新步骤。用户打字或回答问题时可用。报告在 `paused_for` 中列出暂停原因。
- `Wait(seconds, still_s=0.5)` 在画面变化并保持静止 `still_s` 秒后提前结束。
- 批次或编辑中出现系统不认识的按键名会在执行前被拒绝。`session.require_keys(keys)` 单独校验按键名。
- 每个 `StepResult` 的 `failures` 记录该 id 在会话中的失败次数。
- `connect` 和 `open_session` 支持 `trace_dir`：每个指针步骤会把 `pointer.jsonl` 和模型收到的画面写进以步骤 id 命名的目录。
- `dexter_client` 导出应用所需的状态与模型类型，如 `Rect`、`ScreenPoint`、`WindowInfo`、`SessionState`、`ModelInfo`。`hosted_models(address)` 列出托管服务端的模型。

- 按系统选择适配器：`dexter_adapter_mac` 的 `MacAdapter`、`dexter_adapter_windows` 的 `WindowsAdapter`、`dexter_adapter_linux` 的 `X11Adapter` 或 `WaylandAdapter`。`WaylandAdapter` 接受带 `load`、`replace`、`clear` 的存储来保存 portal 恢复令牌。
- 托管服务端用 `ServerAddress("https://api.steelmanlabs.com", key)`，第三参传模型名以指定模型。
- 托管服务端在 300 秒无活动后结束会话；规划器思考较久时调用 `session.keepalive()`。
- 步骤执行中用户移动鼠标，会话以 `UserTookControl` 结束；Dexter 无法再监视用户鼠标时以 `TakeoverLost` 结束。之后重新开会话即可继续。
- 同一时刻只有一个会话持有屏幕；第二个会话抛出 `ScreenBusy`。
- 缺少系统权限抛出 `PermissionMissing`，说明缺什么以及如何授权。
- 客户端所有错误都是 `SessionError`，`except SessionError` 可捕获 `ScreenBusy`、`PermissionMissing`、`KeyRefused`、`UserTookControl`、`TakeoverLost` 和 `PointerFailed`。
- 一个适配器实例一次服务一个会话。`connect` 按序驱动：取得屏幕锁、进入 `permissions()`，再请求 `desktop()`、`capture()` 和 `watch_mouse()`。跳过 `permissions()` 的自定义调用方会得到 `RuntimeError`。

## 开发

```
uv sync
uv run pytest
cd src/server && uv sync && uv run pytest
```

更多仓库工作流（上游同步、双 workspace、包分层约束）见 [CLAUDE.md](CLAUDE.md)。

## 许可证

Apache 2.0。
