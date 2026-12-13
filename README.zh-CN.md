<div align="center">
  <a href="https://www.superlogical.com/rex">
    <img src="assets/rex-icon.png" width="88" height="88" alt="Rex 终端图标" />
  </a>

  <h1>rex-omp-freezer</h1>

  <p>
    <strong>自动冻结 <a href="https://www.superlogical.com/rex">Rex</a> 终端中长期闲置的 <a href="https://github.com/can1357/oh-my-pi"><code>omp</code></a> 编程会话</strong><br />
    释放 ~99.6% 内存与 100% 闲置 CPU，完整保留标签页位置、标题、图标与最后一帧画面，<strong>单击原地秒级恢复</strong>。
  </p>

  <p>
    <img src="https://img.shields.io/badge/platform-macOS%20%7C%20Linux-24292f?style=flat-square" alt="支持平台: macOS | Linux" />
    <img src="https://img.shields.io/badge/stack-C11%20%C2%B7%20Lua%20%C2%B7%20Python-0f62fe?style=flat-square" alt="技术栈: C11 · Lua · Python" />
    <img src="https://img.shields.io/badge/stub%20footprint-~920%20KB%20%C2%B7%200%25%20CPU-198038?style=flat-square" alt="占位占用: ~920 KB · 0% CPU" />
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-6f42c1?style=flat-square" alt="开源协议: MIT" /></a>
  </p>

  <p>
    <a href="README.md">English</a> &nbsp;·&nbsp; <strong>简体中文</strong>
  </p>
</div>

<br />

<div align="center">
  <a href="https://github.com/n-WN/rex-omp-freezer/releases/download/v0.1.0/rex-omp-freezer-demo.mp4">
    <img src="assets/demo.webp" alt="rex-omp-freezer 演示：冻结 omp 面板释放 218 MB、单击原地秒级恢复、继续对话并再次冻结" width="100%" />
  </a>
  <p>
    <sub>
      通过 Rex 命令面板一键冻结当前 <code>omp</code> 面板（释放 218 MB，保留原 <code>omp</code> 图标与 <code>💤</code> 标签）→ 单击原地秒级恢复 → 继续对话 → 再次冻结（释放 228 MB）。<br />
      <a href="https://github.com/n-WN/rex-omp-freezer/releases/download/v0.1.0/rex-omp-freezer-demo.mp4">▶ 观看 1912×1352 · 60fps 原始高清视频（MP4）</a>
    </sub>
  </p>
</div>

---

## 为什么需要它？

长期挂在后台的 `omp` 会话（Bun / JavaScriptCore + 原生线程池）即便几天没碰，单个进程仍会占用 **250 MB – 1 GB** 难以回收的脏内存、**~45 个 OS 线程**，并持续触发周期性唤醒（`mi-scavenger`、GC、定时器）。在 16 GB 笔记本上同时开着几十个历史会话标签页，很快就会引发严重的内存压缩器抖动与 Swap I/O 卡顿。

`rex-omp-freezer` 会在**同一个 Rex 面板内原地替换**闲置的 `omp` 进程为一个仅 ~50 KB、零外部依赖的纯 C11 占位程序（`omp-freeze-stub`）：

| 单会话指标 | 活跃/闲置 `omp` | 冻结态 `omp-freeze-stub` | 降幅 |
| :--- | :---: | :---: | :---: |
| 物理内存占用（`phys_footprint`） | ~260 MB（高至 1 GB） | **~920 KB** | **-99.6%** |
| 系统线程数 | ~45 | **1** | **-97.8%** |
| 闲置 CPU / 系统唤醒 | ~1.2% CPU · ~336 syscalls/s | **0.0% CPU · 0 wakeups/s** | **-100%** |
| 标签位置、标题、图标与画面 | 在线运行 | **完整保留（`💤` + VT 快照）** | 无缝衔接 |
| Rex Server 重启行为 | 一次性唤醒所有历史会话 | **经由 OSC 7577 保持冻结** | 零雪崩 |

> [!TIP]
> **16 GB Apple Silicon MacBook 实测效果（自动冻结 63 个闲置 `omp` 面板后）：**
> Swap 换入速率从 **2,144 次/s → 12 次/s**，内存压缩速率从 **159,000 次/s → 416 次/s**，系统 1 分钟负载从 **13.96 → 2.89**。

---

## 工作原理

```text
┌─────────────────────────────────────────────────────────────────────────┐
│ src/daemon.lua  （`rex do --all`，由 launchd / systemd 定时调度）        │
│  · 跨所有 Rex session 自动发现正在运行的 omp 面板                        │
│  · 通过 src/inspect_omp.py 执行 5 重安全闸门校验（确保零误杀）           │
│  · 调用 Rex 原生 `terminal.format (vt)` 抓取完整颜色/调色板终端快照      │
│  · SIGTERM 优雅退出 omp，清空旧 scrollback 释放服务端内存，原地启动 stub │
│  · 自动垃圾回收超过 7 天的孤儿状态文件                                   │
└───────────────────────────────────┬─────────────────────────────────────┘
                                    ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ omp-freeze-stub  （纯 C11 · macOS & Linux · 内置 SHA-256，零外部依赖）  │
│  · 回放已保存的 VT 屏幕快照 + 顶部防折行单行冻结状态栏                   │
│  · 发送 OSC 0/2（`💤 <原标题>`）与 OSC 7501（`app=omp` 保留原图标）      │
│  · 发送 OSC 7577（`--meta <file>`），保证 Rex 重启后继续保持冻结态       │
│  · 无限期阻塞在内核 select()（0 定时器 · 0 唤醒 · 0.0% CPU）             │
│  · 左键单击 / Enter / Space / SIGUSR1 -> 原地 execv(omp --resume)        │
│  · q / Ctrl-C -> 清除 OSC 记录与标题并干净返回 shell                     │
└─────────────────────────────────────────────────────────────────────────┘
```

### 为什么 Resume 恢复这么快？

- **原地 `execv()` 零中转替换（< 1 ms 触发开销）**：点击冻结面板时，**不经过** Lua 插件、**不经过** Python、**不退回** `zsh`/`fish`，也没有 `fork()`。C stub 在微秒级恢复终端状态、`chdir` 切回原工作目录后，直接调用 `execv(omp_bin, ["--resume", exact_jsonl, "--cwd", cwd])` 原地替换自身进程映像，直接继承原 PTY 与 `OSC7577_TOKEN`。
- **精确直达 Session 文件**：冻结前 `daemon.lua` 已从 Rex 原生 `program_resume_records`（OSC 7577）提取出精确 `.jsonl` 路径并平铺写入 `.meta`，唤醒时零目录扫描、零数据库查询。
- **深度复用 Rex 3 条原生 OSC 协议**：
  - **OSC 0 / 2**：保留原标题并加上 `💤` 睡眠标识；
  - **OSC 7501（`app=omp`）**：保留侧栏原生 `omp` 图标；
  - **OSC 7577（SHA-256 MAC）**：把 stub 自身注册为该面板的可恢复程序，避免 Rex 重启时把几十个历史 `omp` 同时拉起打爆内存。
- **精准 SGR 鼠标过滤**：仅开启按键按下/抬起上报（`\x1b[?1000h\x1b[?1006h`，不追踪鼠标移动）并校验位移 `dx <= 2 && dy <= 1`，滚轮滚动与拖选复制文字绝不会误唤醒。

---

## 5 重安全闸门（绝不误杀活跃任务）

一个 `omp` 面板只有在**全部 5 项校验均通过**时才会被冻结：

1. **真实对话闲置判定**：倒序扫描 `.jsonl` 末尾，仅以真实的 `user` / `assistant` / `toolResult` 消息时间戳为准（免疫 Rex 重启自动写入 `session_activation` 导致的 `mtime` 刷新）。默认阈值 `3` 天。
2. **OSC 7501 运行态检查**：跳过任意上报 `working` 或 `blocked` 状态的面板（含嵌套子任务）。
3. **`omp` 后台任务检查**：以只读模式（`?mode=ro`）查询 `~/.omp/run/daemon/daemon.db`，跳过仍持有活跃后台 unit 的会话。
4. **进程树与端口检查**：通过 Rex `terminal.ports` 与进程树检查跳过仍有用户子进程或监听端口的面板（自动排除无孙进程的 `omp` 内置空转 eval helper 与 `omp` 自身内部 loopback 端口），并核验祖先存在父 shell（确保退出 `omp` 不会导致整个面板关闭）。
5. **对话完整性、焦点与 30 分钟宽限期**：跳过最后一条为未回复 `user` 或未闭合 `tool_execution_start` 的会话、跳过当前聚焦面板，并强制执行 **30 分钟唤醒后宽限期**，防止刚恢复切走标签页时立刻被重新冻结。

---

## 安装

**环境要求：** [Rex](https://www.superlogical.com/rex)（`rex` CLI）、`omp`、C11 编译器（`clang` 或 `gcc`）以及 `python3`（仅用标准库，无需任何 pip 依赖）。支持 **macOS** 与 **Linux**。

```sh
git clone https://github.com/n-WN/rex-omp-freezer.git
cd rex-omp-freezer
make test
./install.sh
```

如需同时安装并启动后台自动冻结服务（macOS 自动注册 `launchd`，Linux 自动注册 `systemd --user`；默认每 5 分钟扫描一次，冻结闲置 ≥ 3 天的会话）：

```sh
./install.sh --enable-daemon --days=3 --interval=300
```

---

## 使用方式

### 命令行扫描与控制

```sh
# 只读预览符合冻结条件的面板（Dry-Run）
rex do ~/.config/rex/freezer/daemon.lua dry_run=true once=true days=3 --all

# 立即执行一次批量冻结
rex do ~/.config/rex/freezer/daemon.lua once=true days=3 --all

# 跨所有 Rex session 列出当前已冻结的面板
rex do ~/.config/rex/freezer/daemon.lua list_frozen=true once=true --all
```

### Rex 命令面板操作

`install.sh` 会自动将 `require("freezer.init_plugin")` 模块化接入 `~/.config/rex/init.lua`。打开 Rex 命令面板搜索 **OMP Freezer** 即可使用：

| 命令 | 说明 |
| :--- | :--- |
| **OMP Freezer: Freeze Current omp Pane** | 立即冻结当前聚焦的 `omp` 面板 |
| **OMP Freezer: Freeze Idle omp Panes (3d+)…** | 交互式勾选一个或多个闲置面板进行冻结 |
| **OMP Freezer: Jump to Frozen omp Pane…** | 跨所有 Rex session 模糊搜索并跳转到任意已冻结面板 |

### 冻结面板内交互与信号

| 操作 / 信号 | 效果 |
| :--- | :--- |
| **左键单击** / **Enter** / **Space** | 原地恢复 `omp --resume <session> --cwd <cwd>`（忽略滚轮和拖选文字） |
| **`q`** / **`Ctrl+C`** / **`Ctrl+D`** | 清除冻结态 OSC 记录与标题，干净退回 shell |
| **`SIGUSR1`** | 从外部脚本程序化唤醒该面板 |
| **`SIGUSR2`** | 不重启 stub，原地重新加载 `.meta` 并刷新标题/横幅 |

---

<details>
<summary><strong>环境变量配置</strong></summary>

<br />

| 变量名 | 默认值 | 用途 |
| :--- | :--- | :--- |
| `OMP_FREEZER_LANG` | 自动（`$LANG`） | 设置顶部冻结横幅语言为 `zh` 或 `en` |
| `REX_OMP_FREEZER_STATE_DIR` | `~/.local/state/rex-omp-freezer` | `.vt` / `.meta` / `.json` 状态文件存放目录（`0700`） |
| `REX_OMP_FREEZER_PYTHON` | 自动（`python3`） | 手动指定 Python 3 可执行文件路径 |
| `REX_CLI` | 自动（`rex`） | 手动指定 `rex` CLI 路径 |
| `OMP_DIR` | `~/.omp` | 手动指定 `omp` 数据目录 |

</details>

<details>
<summary><strong>安全与隐私说明</strong></summary>

<br />

- 所有屏幕快照与元数据（`.vt`、`.meta`、`.json`）均仅保存在本机 `~/.local/state/rex-omp-freezer` 下，目录权限 `0700`，文件采用 `0600` + `os.replace` 原子写入。
- `OSC7577_TOKEN` 仅从当前面板环境变量读取用于计算 SHA-256 MAC，绝不写入磁盘或日志。
- Rex 配置中的 `resume.trust.omp-freeze-stub` 白名单严格限制仅允许自动恢复指向 `~/.local/state/rex-omp-freezer` 下 `--meta` 文件的 stub。
- 单个面板冻结使用 POSIX 原子 `mkdir` 锁防并发竞态；已关闭或已唤醒面板遗留的孤儿状态文件会在 7 天后自动清理（`gc_days=7`）。

</details>

---

## 致谢与协议

- 专为 [Rex](https://www.superlogical.com/rex) 终端与 [`omp`](https://github.com/can1357/oh-my-pi) 打造；Rex 图标来自 Superlogical 官方 Press Kit。
- 基于 [MIT License](LICENSE) 开源。
