# rex-omp-freezer

Automatically hibernate idle [`omp`](https://github.com/can1357/oh-my-pi) coding-agent sessions inside the [Rex](https://www.superlogical.com/rex) terminal multiplexer — reclaiming RAM, Swap, threads, and idle CPU while keeping every tab, split layout, title, icon, and final terminal screen intact for **one-click resume**.

## Why?

Long-lived `omp` (Bun/JavaScriptCore + Rust native pools) sessions hold ~250–1,000 MB of non-reclaimable dirty memory, ~45 OS threads, and periodically wake up (`mi-scavenger`, JSC GC, timers) even when untouched for days. Keeping dozens of historical agent tabs open on a 16 GB laptop causes continuous memory-compressor thrashing and Swap I/O.

`rex-omp-freezer` replaces idle `omp` processes **in-place inside the same Rex pane** with a ~50 KB zero-dependency native C stub (`omp-freeze-stub`):

| Metric (per idle session) | Live idle `omp` | Frozen `omp-freeze-stub` | Reduction |
| :--- | :---: | :---: | :---: |
| Memory footprint (`phys_footprint`) | ~260 MB (up to 1 GB) | **~920 KB** | **-99.6%** |
| OS threads | ~45 | **1** | **-97.8%** |
| Idle CPU / Wakeups | ~1.2% CPU · ~336 syscalls/s | **0.0% CPU · 0 wakeups/s** | **-100%** |
| Tab position, title, icon & last screen | Live | **Preserved (`💤` + VT snapshot)** | Seamless |
| Rex Server restart behavior | Wakes every old session | **Stays frozen via OSC 7577** | Zero stampede |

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
│ omp-freeze-stub (standalone C11, macOS & Linux, built-in SHA-256)       │
│  · Renders saved VT snapshot + non-wrapping 1-line frozen header bar    │
│  · Emits OSC 0/2 (`💤 <original title>`) & OSC 7501 (`app=omp`)         │
│  · Emits OSC 7577 (`--meta <file>`) so Rex restarts keep panes frozen   │
│  · Blocks in infinite select() (0 timers, 0% CPU)                       │
│  · Left-click (ignores scroll/drag), Enter, Space, SIGUSR1 -> exec omp  │
│  · q / Ctrl-C -> clears OSC records & returns to your shell             │
└─────────────────────────────────────────────────────────────────────────┘
```

## 5-Gate Safety Model (Never Kills Active Work)

A running `omp` pane is **only** frozen when **all** checks pass:

1. **True conversation inactivity**: Reverse-scans the session `.jsonl` for the latest real `user` / `assistant` / `toolResult` message (immune to `mtime` bumps from automatic `session_activation` events on restart). Default threshold: `3` days.
2. **OSC 7501 status check**: Skips any pane reporting `working` or `blocked` (including nested sub-task records).
3. **`omp` daemon check**: Queries `~/.omp/run/daemon/daemon.db` (read-only) and skips any session owning a live background unit.
4. **Process tree & ports check**: Skips panes with child processes or listening TCP ports (via Rex `terminal.ports`), and verifies a parent shell exists so exiting `omp` never closes the pane.
5. **Turn integrity, focus & grace-period guards**: Skips incomplete turns (unanswered `user` prompt or unclosed `tool_execution_start`), skips the currently focused pane, and enforces a **30-minute post-resume grace period** so recently woken panes aren't immediately re-frozen if you briefly switch tabs.

## Requirements

- [Rex](https://www.superlogical.com/rex) terminal multiplexer (`rex` CLI)
- `omp` CLI
- C compiler (`clang` or `gcc`) and `python3` (standard library only, no pip packages)
- macOS or Linux

## Installation

```sh
git clone https://github.com/n-WN/rex-omp-freezer.git
cd rex-omp-freezer
make test
./install.sh
```

To also install and start the background auto-freezer service (every 5 minutes, 3-day threshold):

```sh
./install.sh --enable-daemon --days=3 --interval=300
```

## Usage

### Preview (Dry-Run, Read-Only)

```sh
rex do ~/.config/rex/freezer/daemon.lua dry_run=true once=true days=3 --all
```

### Freeze Eligible Panes Once

```sh
rex do ~/.config/rex/freezer/daemon.lua once=true days=3 --all
```

### Command Palette Actions (Rex)

After `install.sh` wires `require("freezer.init_plugin")` into `~/.config/rex/init.lua`, open the Rex Command Palette and search **OMP Freezer**:

- **Freeze Current omp Pane** — immediately freeze the focused `omp` pane
- **Freeze Idle omp Panes (3d+)…** — pick one or more idle panes to freeze
- **Jump to Frozen omp Pane…** — search and focus any currently frozen pane across all Rex sessions

### Controls Inside a Frozen Pane

- **Left-click** anywhere in the pane (scroll wheel and text drag-selection are ignored) or press **Enter / Space** → immediately resumes `omp --resume <session> --cwd <cwd>` in place
- Press **`q`** or **`Ctrl+C`** → clears frozen state and drops back to your shell
- Send **`SIGUSR1`** to stub PID → programmatic wake-up
- Send **`SIGUSR2`** to stub PID → reload `.meta` and redraw in place

### Configuration via Environment Variables

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `OMP_FREEZER_LANG` | auto (`$LANG`) | Set `en` or `zh` for the frozen banner language |
| `REX_OMP_FREEZER_STATE_DIR` | `~/.local/state/rex-omp-freezer` | Directory for `.vt` / `.meta` / `.json` state files (`0700`) |
| `REX_OMP_FREEZER_PYTHON` | auto (`python3`) | Override Python 3 binary path |
| `REX_CLI` | auto (`rex`) | Override `rex` CLI binary path |
| `OMP_DIR` | `~/.omp` | Override `omp` data directory |

## Security & Privacy Notes

- All saved snapshots and metadata (`.vt`, `.meta`, `.json`) live exclusively on your local machine under `~/.local/state/rex-omp-freezer` with strict `0700` directory / `0600` atomic file permissions.
- `OSC7577_TOKEN` is only read from the pane's environment to compute the SHA-256 MAC and is never written to disk or logs.
- Rex's `resume.trust.omp-freeze-stub` rule restricts automatic restart strictly to `--meta` files under `~/.local/state/rex-omp-freezer`.
- Orphaned state files from closed or resumed panes are automatically garbage-collected after 7 days (`gc_days=7`).

## License

MIT
