<div align="center">
  <a href="https://www.superlogical.com/rex">
    <img src="assets/rex-icon.png" width="88" height="88" alt="Rex Terminal Icon" />
  </a>

  <h1>rex-omp-freezer</h1>

  <p>
    <strong>Auto-hibernate idle <a href="https://github.com/can1357/oh-my-pi"><code>omp</code></a> coding-agent sessions inside <a href="https://www.superlogical.com/rex">Rex</a></strong><br />
    Reclaim ~99.6% RAM &amp; 100% idle CPU while keeping every tab, title, icon, and final screen intact for <strong>one-click in-place resume</strong>.
  </p>

  <p>
    <img src="https://img.shields.io/badge/platform-macOS%20%7C%20Linux-24292f?style=flat-square" alt="Platform: macOS | Linux" />
    <img src="https://img.shields.io/badge/stack-C11%20%C2%B7%20Lua%20%C2%B7%20Python-0f62fe?style=flat-square" alt="Stack: C11 · Lua · Python" />
    <img src="https://img.shields.io/badge/stub%20footprint-~920%20KB%20%C2%B7%200%25%20CPU-198038?style=flat-square" alt="Stub footprint: ~920 KB · 0% CPU" />
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-6f42c1?style=flat-square" alt="License: MIT" /></a>
  </p>

  <p>
    <strong>English</strong> &nbsp;·&nbsp; <a href="README.zh-CN.md">简体中文</a>
  </p>
</div>

<br />

<div align="center">
  <a href="https://github.com/n-WN/rex-omp-freezer/releases/download/v0.1.0/rex-omp-freezer-demo.mp4">
    <img src="assets/demo.webp" alt="rex-omp-freezer demo: freeze omp pane, free 218 MB, one-click instant resume in place, continue chatting, and re-freeze" width="100%" />
  </a>
  <p>
    <sub>
      Freeze an active <code>omp</code> pane via Rex Command Palette (218 MB freed, <code>💤</code> tab badge &amp; native icon preserved) → click once to resume in place → continue chatting → freeze again (228 MB freed).<br />
      <a href="https://github.com/n-WN/rex-omp-freezer/releases/download/v0.1.0/rex-omp-freezer-demo.mp4">▶ Watch full 1912×1352 · 60fps HD video (MP4)</a>
    </sub>
  </p>
</div>

---

## Why?

Long-lived `omp` (Bun/JavaScriptCore + native worker pools) sessions hold **250 MB – 1 GB** of non-reclaimable dirty memory, **~45 OS threads**, and continuously wake up (`mi-scavenger`, GC, timers) even when untouched for days. Keeping dozens of historical agent tabs open on a 16 GB laptop causes relentless memory-compressor thrashing and Swap I/O.

`rex-omp-freezer` replaces idle `omp` processes **in-place inside the exact same Rex pane** with a ~50 KB zero-dependency C11 stub (`omp-freeze-stub`):

| Metric (per idle session) | Live idle `omp` | Frozen `omp-freeze-stub` | Reduction |
| :--- | :---: | :---: | :---: |
| Memory footprint (`phys_footprint`) | ~260 MB (up to 1 GB) | **~920 KB** | **-99.6%** |
| OS threads | ~45 | **1** | **-97.8%** |
| Idle CPU / Wakeups | ~1.2% CPU · ~336 syscalls/s | **0.0% CPU · 0 wakeups/s** | **-100%** |
| Tab position, title, icon & last screen | Live | **Preserved (`💤` + VT snapshot)** | Seamless |
| Rex Server restart behavior | Wakes every old session | **Stays frozen via OSC 7577** | Zero stampede |

> [!TIP]
> **Real-world result on a 16 GB Apple Silicon MacBook (freezing 63 idle `omp` panes):**
> Swap-in rate dropped from **2,144/s → 12/s**, memory compressions from **159,000/s → 416/s**, and 1-min system load from **13.96 → 2.89**.

---

## How It Works

```text
┌─────────────────────────────────────────────────────────────────────────┐
│ src/daemon.lua  (`rex do --all`, scheduled via launchd / systemd)       │
│  · Discovers omp panes across all Rex sessions                          │
│  · Runs 5 safety gates via src/inspect_omp.py (zero false kills)        │
│  · Captures active screen via Rex `terminal.format (vt)`                │
│  · Stops omp gracefully (SIGTERM), clears old scrollback, launches stub │
│  · Runs automatic orphan state GC (default 7 days)                      │
└───────────────────────────────────┬─────────────────────────────────────┘
                                    ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ omp-freeze-stub  (standalone C11 · macOS & Linux · built-in SHA-256)    │
│  · Renders saved VT snapshot + non-wrapping 1-line frozen header bar    │
│  · Emits OSC 0/2 (`💤 <original title>`) & OSC 7501 (`app=omp`)         │
│  · Emits OSC 7577 (`--meta <file>`) so Rex restarts keep panes frozen   │
│  · Blocks in infinite select() (0 timers · 0 wakeups · 0.0% CPU)        │
│  · Left-click / Enter / Space / SIGUSR1 -> in-place execv(omp --resume) │
│  · q / Ctrl-C -> clears OSC records & returns cleanly to your shell     │
└─────────────────────────────────────────────────────────────────────────┘
```

### Why Resume Feels Instant

- **Zero-fork in-place `execv()` (< 1 ms handoff)**: Clicking a frozen pane does *not* bounce through Lua, Python, or your shell (`zsh`/`fish`). The C stub resets terminal flags in microseconds, `chdir`s to the original directory, and directly replaces its own process image with `execv(omp_bin, ["--resume", exact_jsonl, "--cwd", cwd])`, reusing the live PTY and `OSC7577_TOKEN`.
- **Exact session path pre-captured**: `daemon.lua` reads the exact `.jsonl` path from Rex's native `program_resume_records` (OSC 7577) before freezing, so `omp` opens the session directly without scanning history directories.
- **Native Rex OSC protocol integration**:
  - **OSC 0 / 2**: Keeps your original tab title with a `💤` prefix.
  - **OSC 7501 (`app=omp`)**: Keeps Rex's native `omp` sidebar icon.
  - **OSC 7577 (SHA-256 MAC)**: Registers `omp-freeze-stub` itself as the pane's resumable command so Rex Server restarts never trigger a thundering herd of old `omp` processes.
- **SGR mouse filtering**: Only listens to button press/release (`\x1b[?1000h\x1b[?1006h`, no motion tracking) and requires `dx <= 2 && dy <= 1`, ignoring scroll wheel and drag-to-copy.

---

## 5-Gate Safety Model

An `omp` pane is **only** frozen when **all five** checks pass:

1. **True conversation inactivity**: Reverse-scans the `.jsonl` tail for the latest genuine `user` / `assistant` / `toolResult` message (immune to `mtime` bumps from automatic `session_activation` events on restart). Default threshold: `3` days.
2. **OSC 7501 status check**: Skips any pane reporting `working` or `blocked` (including nested sub-task records).
3. **`omp` daemon check**: Queries `~/.omp/run/daemon/daemon.db` in read-only mode (`?mode=ro`) and skips any session owning a live background unit.
4. **Process tree & ports check**: Skips panes with user child processes or listening TCP ports (via Rex `terminal.ports`), automatically ignoring `omp`'s own idle eval helpers (`omp-python-runner` / `__omp_worker_js_eval_process` with zero grandchildren) and `omp`'s own internal loopback socket, and verifies a parent shell exists so exiting `omp` never closes your pane.
5. **Turn integrity, focus & grace-period guards**: Skips incomplete turns (unanswered `user` prompt or unclosed `tool_execution_start`), skips the currently focused pane, and enforces a **30-minute post-resume grace period** so freshly woken panes aren't immediately re-frozen.

---

## Installation

**Requirements:** [Rex](https://www.superlogical.com/rex) (`rex` CLI), `omp`, a C11 compiler (`clang` or `gcc`), and `python3` (standard library only — zero pip packages). Supports **macOS** and **Linux**.

```sh
git clone https://github.com/n-WN/rex-omp-freezer.git
cd rex-omp-freezer
make test
./install.sh
```

To also install and start the background auto-freezer service (`launchd` on macOS / `systemd --user` on Linux; scans every 5 minutes with a 3-day idle threshold):

```sh
./install.sh --enable-daemon --days=3 --interval=300
```

---

## Usage

### CLI Scans

```sh
# Preview eligible panes (read-only dry-run)
rex do ~/.config/rex/freezer/daemon.lua dry_run=true once=true days=3 --all

# Freeze all eligible idle panes once
rex do ~/.config/rex/freezer/daemon.lua once=true days=3 --all

# List currently frozen panes across all Rex sessions
rex do ~/.config/rex/freezer/daemon.lua list_frozen=true once=true --all
```

### Rex Command Palette Actions

`install.sh` wires `require("freezer.init_plugin")` into `~/.config/rex/init.lua`. Open the Rex Command Palette and search **OMP Freezer**:

| Action | Description |
| :--- | :--- |
| **OMP Freezer: Freeze Current omp Pane** | Immediately freeze the focused `omp` pane |
| **OMP Freezer: Freeze Idle omp Panes (3d+)…** | Interactively pick one or more idle panes to freeze |
| **OMP Freezer: Jump to Frozen omp Pane…** | Fuzzy-search and focus any frozen pane across all Rex sessions |

### Controls Inside a Frozen Pane

| Input / Signal | Action |
| :--- | :--- |
| **Left-click** / **Enter** / **Space** | Resume `omp --resume <session> --cwd <cwd>` in place (scroll wheel & drag-select ignored) |
| **`q`** / **`Ctrl+C`** / **`Ctrl+D`** | Clear frozen OSC title/records and drop back to your shell |
| **`SIGUSR1`** | Programmatic wake-up from external scripts |
| **`SIGUSR2`** | Reload `.meta` and redraw banner/title in place without restarting |

---

<details>
<summary><strong>Configuration (Environment Variables)</strong></summary>

<br />

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `OMP_FREEZER_LANG` | auto (`$LANG`) | Set `en` or `zh` for the frozen banner language |
| `REX_OMP_FREEZER_STATE_DIR` | `~/.local/state/rex-omp-freezer` | Directory for `.vt` / `.meta` / `.json` state files (`0700`) |
| `REX_OMP_FREEZER_PYTHON` | auto (`python3`) | Override Python 3 binary path |
| `REX_CLI` | auto (`rex`) | Override `rex` CLI binary path |
| `OMP_DIR` | `~/.omp` | Override `omp` data directory |

</details>

<details>
<summary><strong>Security &amp; Privacy Notes</strong></summary>

<br />

- All saved snapshots and metadata (`.vt`, `.meta`, `.json`) stay strictly local under `~/.local/state/rex-omp-freezer` with `0700` directory and atomic `0600` (`os.open` + `os.replace`) file permissions.
- `OSC7577_TOKEN` is read only from the pane environment to compute the SHA-256 MAC and is never written to disk or logs.
- Rex's `resume.trust.omp-freeze-stub` rule restricts automatic restart strictly to `--meta` files inside `~/.local/state/rex-omp-freezer`.
- Per-block POSIX atomic `mkdir` locks prevent concurrent freeze races; orphaned state files from closed or resumed panes are garbage-collected after 7 days (`gc_days=7`).

</details>

---

## Credits & License

- Built for the [Rex](https://www.superlogical.com/rex) terminal multiplexer and [`omp`](https://github.com/can1357/oh-my-pi). Rex icon courtesy of the official Superlogical Press Kit.
- Released under the [MIT License](LICENSE).
