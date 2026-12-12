#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOME_DIR="${HOME:?HOME must be set}"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME_DIR/.config}"
BINDIR="${BINDIR:-$HOME_DIR/.local/bin}"
FREEZER_DIR="$CONFIG_DIR/rex/freezer"
INIT_LUA="$CONFIG_DIR/rex/init.lua"
DAYS="${DAYS:-3}"
INTERVAL="${INTERVAL:-300}"
ENABLE_DAEMON=0
LABEL="${LAUNCHD_LABEL:-io.rex-omp-freezer.daemon}"

for arg in "$@"; do
  case "$arg" in
    --enable-daemon) ENABLE_DAEMON=1 ;;
    --days=*) DAYS="${arg#*=}" ;;
    --interval=*) INTERVAL="${arg#*=}" ;;
    --help|-h)
      echo "Usage: ./install.sh [--enable-daemon] [--days=3] [--interval=300]"
      exit 0
      ;;
  esac
done

echo "[1/4] Building omp-freeze-stub..."
mkdir -p "$REPO_DIR/build" "$BINDIR" "$FREEZER_DIR"
"${CC:-cc}" -O2 -Wall -Wextra -Werror -std=c11 -o "$REPO_DIR/build/omp-freeze-stub" "$REPO_DIR/src/omp_freeze_stub.c"

echo "[2/4] Installing binary and plugin scripts..."
install -m 0755 "$REPO_DIR/build/omp-freeze-stub" "$BINDIR/omp-freeze-stub"
install -m 0755 "$REPO_DIR/src/inspect_omp.py" "$FREEZER_DIR/inspect_omp.py"
install -m 0644 "$REPO_DIR/src/daemon.lua" "$FREEZER_DIR/daemon.lua"
install -m 0644 "$REPO_DIR/src/init.lua" "$FREEZER_DIR/init_plugin.lua"

echo "[3/4] Wiring $INIT_LUA..."
if [ ! -f "$INIT_LUA" ]; then
  cat > "$INIT_LUA" <<'EOF'
-- Rex configuration
require("freezer.init_plugin")
EOF
  echo "  Created $INIT_LUA"
elif ! grep -q 'require("freezer.init_plugin")' "$INIT_LUA"; then
  printf '\n-- rex-omp-freezer plugin\nrequire("freezer.init_plugin")\n' >> "$INIT_LUA"
  echo "  Appended require(\"freezer.init_plugin\") to $INIT_LUA"
else
  echo "  Already wired in $INIT_LUA"
fi

REX_CLI="$(command -v rex || true)"
if [ -z "$REX_CLI" ] && [ -x "$HOME_DIR/Library/Application Support/com.superlogical.rex/RexServer/Versions/Current/Rex Server.app/Contents/MacOS/rex" ]; then
  REX_CLI="$HOME_DIR/Library/Application Support/com.superlogical.rex/RexServer/Versions/Current/Rex Server.app/Contents/MacOS/rex"
fi

if [ -n "$REX_CLI" ]; then
  echo "[4/4] Validating and reloading Rex config..."
  "$REX_CLI" config check
  "$REX_CLI" config reload || true
else
  echo "[4/4] Warning: 'rex' CLI not found on PATH; run 'rex config check && rex config reload' manually."
fi

if [ "$ENABLE_DAEMON" -eq 1 ]; then
  if [ -z "$REX_CLI" ]; then
    echo "Error: cannot enable daemon without rex CLI path." >&2
    exit 1
  fi
  if [ "$(uname -s)" = "Darwin" ]; then
    PLIST="$HOME_DIR/Library/LaunchAgents/${LABEL}.plist"
    mkdir -p "$HOME_DIR/Library/LaunchAgents" "$HOME_DIR/Library/Logs"
    python3 - "$REPO_DIR/launchd/rex-omp-freezer.plist.in" "$PLIST" "$LABEL" "$REX_CLI" "$CONFIG_DIR" "$HOME_DIR" "$DAYS" "$INTERVAL" <<'PY'
import sys
src, dst, label, rex_cli, cfg, home, days, interval = sys.argv[1:]
txt = open(src).read()
for k, v in [("__LABEL__", label), ("__REX_CLI__", rex_cli), ("__CONFIG_DIR__", cfg), ("__HOME__", home), ("__DAYS__", days), ("__INTERVAL__", interval)]:
    txt = txt.replace(k, v)
open(dst, "w").write(txt)
PY
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    launchctl bootstrap "gui/$(id -u)" "$PLIST"
    echo "Enabled macOS LaunchAgent: $PLIST"
  else
    UNIT_DIR="$CONFIG_DIR/systemd/user"
    UNIT="$UNIT_DIR/rex-omp-freezer.service"
    mkdir -p "$UNIT_DIR"
    python3 - "$REPO_DIR/systemd/rex-omp-freezer.service.in" "$UNIT" "$REX_CLI" "$CONFIG_DIR" "$DAYS" "$INTERVAL" <<'PY'
import sys
src, dst, rex_cli, cfg, days, interval = sys.argv[1:]
txt = open(src).read()
for k, v in [("__REX_CLI__", rex_cli), ("__CONFIG_DIR__", cfg), ("__DAYS__", days), ("__INTERVAL__", interval)]:
    txt = txt.replace(k, v)
open(dst, "w").write(txt)
PY
    systemctl --user daemon-reload
    systemctl --user enable --now rex-omp-freezer.service
    echo "Enabled systemd user service: $UNIT"
  fi
fi

echo "Done! Dry-run preview:"
echo "  rex do \"$FREEZER_DIR/daemon.lua\" dry_run=true once=true days=$DAYS --all"
