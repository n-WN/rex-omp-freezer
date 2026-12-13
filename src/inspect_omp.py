#!/usr/bin/env python3
"""
Helper inspector, atomic state writer, and GC tool for rex-omp-freezer.
Cross-platform for macOS and Linux (zero third-party Python dependencies).

Subcommands:
  check-batch --days <float> [--grace-mins <float>] [--force] [--unsafe-force]
  write-state
  stop-pid <pid>
  list-frozen
  gc-state --max-age-days <float>    (reads JSON {"active_blocks": [...]} from stdin)
"""

import argparse
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from collections import defaultdict
from datetime import datetime

STATE_DIR = os.path.expanduser(
    os.environ.get("REX_OMP_FREEZER_STATE_DIR", "~/.local/state/rex-omp-freezer")
)
OMP_DIR = os.path.expanduser(os.environ.get("OMP_DIR", "~/.omp"))
OMP_AGENT_DIR = os.path.join(OMP_DIR, "agent")
OMP_DAEMON_DB = os.path.join(OMP_DIR, "run", "daemon", "daemon.db")
OMP_HISTORY_DB = os.path.join(OMP_AGENT_DIR, "history.db")
OMP_TRANSCRIPTS_DB = os.path.join(OMP_AGENT_DIR, "transcripts.db")
OMP_TTY_SESS_DIR = os.path.join(OMP_AGENT_DIR, "terminal-sessions")
SHELL_NAMES = {"fish", "zsh", "bash", "sh", "nu", "nushell", "dash", "ksh"}
LOOPBACK_ADDRS = {"127.0.0.1", "::1", "localhost"}
OMP_PYTHON_RUNNER_RE = re.compile(
    r"(?:^|[\\/])omp-python-runner-\d+[\\/]runner-[A-Za-z0-9_.-]+\.py(?:\s|$)"
)


def is_omp_internal_helper(proc_entry: dict, children_map: dict) -> bool:
    """Return True for omp's idle built-in eval helpers when they own no grandchildren."""
    cpid = proc_entry.get("pid")
    if cpid and children_map.get(cpid):
        return False
    args = proc_entry.get("args") or ""
    if "__omp_worker_js_eval_process" in args:
        return True
    if OMP_PYTHON_RUNNER_RE.search(args):
        return True
    return False


def filter_blocking_children(omp_pid: int, children_map: dict) -> list:
    """Return child processes that represent real user work (excluding idle omp eval helpers)."""
    return [
        ch for ch in children_map.get(omp_pid, [])
        if not is_omp_internal_helper(ch, children_map)
    ]


def filter_blocking_ports(omp_pid: int, ports: list) -> list:
    """Ignore loopback listeners owned directly by omp itself (internal IPC/bridge socket)."""
    blocking = []
    for p in (ports or []):
        if not isinstance(p, dict):
            blocking.append(p)
            continue
        p_pid = p.get("pid")
        addr = (p.get("address") or "").strip().lower()
        if addr.startswith("[") and addr.endswith("]"):
            addr = addr[1:-1]
        try:
            pid_match = (p_pid is not None and int(p_pid) == omp_pid)
        except (TypeError, ValueError):
            pid_match = False
        if not (pid_match and addr in LOOPBACK_ADDRS):
            blocking.append(p)
    return blocking


def clean_text(s: str, max_len: int = 120) -> str:
    if not s:
        return ""
    s = re.sub(r"[\ue000-\uf8ff\U000f0000-\U0010ffff]", "", s)
    s = re.sub(r"[\x00-\x1f\x7f\x80-\x9f]+", " ", s).strip()
    return s[:max_len]


def clean_term_title(s: str, max_len: int = 200) -> str:
    """Keep Nerd Font / PUA icon glyphs intact; strip only control chars and newlines."""
    if not s:
        return ""
    s = re.sub(r"[\x00-\x1f\x7f\x80-\x9f]+", " ", s).strip()
    return s[:max_len]


def resolve_omp_bin(resume_cmd=None) -> str:
    if resume_cmd and isinstance(resume_cmd, list) and len(resume_cmd) > 0:
        cand = str(resume_cmd[0])
        if os.path.isabs(cand) and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    found = shutil.which("omp")
    if found:
        return found
    for cand in ("/opt/homebrew/bin/omp", "/usr/local/bin/omp", os.path.expanduser("~/.local/bin/omp")):
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return "omp"


def atomic_write_0600(dst_path: str, content: str):
    """Write file atomically with strict 0600 permissions (no umask race window)."""
    tmp_path = f"{dst_path}.tmp.{os.getpid()}"
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp_path, dst_path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def parse_ts(val):
    if not val:
        return None
    if isinstance(val, (int, float)):
        return float(val) / 1000.0 if val > 1e12 else float(val)
    if isinstance(val, str):
        try:
            dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
            return dt.timestamp()
        except Exception:
            return None
    return None


def inspect_jsonl(path: str):
    """
    Reverse-scan a session JSONL file for:
    - last real message timestamp (role in user/assistant/toolResult)
    - session_id
    - incomplete_turn (true if last real event is user prompt or unclosed tool_execution_start)
    """
    if not path or not os.path.exists(path):
        return None, None, False

    sid = None
    m_sid = re.search(r"_([0-9a-f-]{10,})\.jsonl$", os.path.basename(path))
    if m_sid:
        sid = m_sid.group(1)

    size = os.path.getsize(path)
    offset = size
    leftover = b""
    last_msg_ts = None
    last_msg_role = None
    saw_tool_start_after_msg = False

    with open(path, "rb") as f:
        while offset > 0 and last_msg_ts is None:
            rsz = min(262144, offset)
            offset -= rsz
            f.seek(offset)
            data = f.read(rsz) + leftover
            lines = data.split(b"\n")
            if offset > 0:
                leftover, lines = lines[0], lines[1:]
            else:
                leftover = b""
            for raw in reversed(lines):
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    obj = json.loads(raw.decode("utf-8", errors="ignore"))
                except Exception:
                    continue
                typ = obj.get("type")
                if typ == "custom" and obj.get("customType") == "tool_execution_start":
                    if last_msg_ts is None:
                        saw_tool_start_after_msg = True
                elif typ == "message":
                    msg = obj.get("message") or {}
                    role = msg.get("role")
                    if role in ("user", "assistant", "toolResult"):
                        ts = parse_ts(msg.get("timestamp")) or parse_ts(obj.get("timestamp"))
                        if ts is not None:
                            last_msg_ts = ts
                            last_msg_role = role
                            break
                elif typ == "session" and sid is None:
                    sid = obj.get("id")

    if last_msg_ts is None:
        fm = re.match(r"^(\d{4}-\d{2}-\d{2})T(\d{2})-(\d{2})-(\d{2})", os.path.basename(path))
        if fm:
            try:
                dt = datetime.fromisoformat(
                    f"{fm.group(1)}T{fm.group(2)}:{fm.group(3)}:{fm.group(4)}+00:00"
                )
                last_msg_ts = dt.timestamp()
            except Exception:
                pass
        if last_msg_ts is None:
            last_msg_ts = os.path.getmtime(path)

    incomplete = (last_msg_role == "user") or saw_tool_start_after_msg
    return last_msg_ts, sid, incomplete


def load_titles():
    """Return (clean_titles, raw_titles_with_icons)."""
    clean_res, raw_res = {}, {}
    if not os.path.exists(OMP_HISTORY_DB):
        return clean_res, raw_res
    try:
        con = sqlite3.connect(f"file:{OMP_HISTORY_DB}?mode=ro", uri=True)
        for sid, title in con.execute("SELECT session_id, title FROM session_titles"):
            clean_res[sid] = clean_text(title)
            raw_res[sid] = clean_term_title(title)
        con.close()
    except Exception:
        pass
    return clean_res, raw_res


def load_transcript_last():
    res = {}
    if not os.path.exists(OMP_TRANSCRIPTS_DB):
        return res
    try:
        con = sqlite3.connect(f"file:{OMP_TRANSCRIPTS_DB}?mode=ro", uri=True)
        for path, max_at in con.execute(
            "SELECT f.path, MAX(m.at) FROM files f LEFT JOIN messages m ON m.file = f.id GROUP BY f.id"
        ):
            if path and max_at:
                res[path] = parse_ts(max_at)
        con.close()
    except Exception:
        pass
    return res


def load_live_daemon_units():
    """Return dict: owner_session_id -> list of active unit labels."""
    active = defaultdict(list)
    if not os.path.exists(OMP_DAEMON_DB):
        return active
    try:
        con = sqlite3.connect(f"file:{OMP_DAEMON_DB}?mode=ro", uri=True)
        cols = [r[1] for r in con.execute("PRAGMA table_info(units)")]
        for row in con.execute("SELECT * FROM units"):
            d = dict(zip(cols, row))
            snap = json.loads(d["snapshot"]) if d.get("snapshot") else {}
            state = snap.get("state", "")
            is_live = (d.get("pid") is not None) or (state in ("ready", "running", "starting"))
            if is_live and d.get("owner"):
                active[d["owner"]].append(d.get("label") or d.get("key") or d.get("id"))
        con.close()
    except Exception:
        pass
    return active


def parse_etime_seconds(etime: str) -> float:
    """Parse POSIX ps etime format: [[dd-]hh:]mm:ss -> seconds."""
    if not etime:
        return 999999.0
    days = 0
    s = etime.strip()
    if "-" in s:
        d_part, s = s.split("-", 1)
        try:
            days = int(d_part)
        except ValueError:
            days = 0
    parts = s.split(":")
    try:
        if len(parts) == 3:
            return days * 86400 + int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
        if len(parts) == 2:
            return days * 86400 + int(parts[0]) * 60 + int(parts[1])
        return days * 86400 + int(parts[0])
    except ValueError:
        return 999999.0


def load_process_table():
    """Return (by_pid, children_map)."""
    by_pid = {}
    children = defaultdict(list)
    try:
        out = subprocess.check_output(["ps", "-axo", "pid,ppid,tty,etime,rss,comm,args"], text=True)
        for line in out.splitlines()[1:]:
            m = re.match(r"^\s*(\d+)\s+(\d+)\s+(\S+)\s+(\S+)\s+(\d+)\s+(\S+)\s+(.*)$", line)
            if not m:
                continue
            pid, ppid, tty, etime, rss_kb, comm, args = (
                int(m.group(1)), int(m.group(2)), m.group(3), m.group(4),
                int(m.group(5)), m.group(6), m.group(7),
            )
            by_pid[pid] = {
                "pid": pid, "ppid": ppid, "tty": tty,
                "etime_sec": parse_etime_seconds(etime),
                "rss_mb": round(rss_kb / 1024.0, 1),
                "comm": comm, "args": args,
            }
            argv0 = args.split(None, 1)[0] if args else comm
            children[ppid].append({"pid": pid, "comm": os.path.basename(argv0), "args": args})
    except Exception:
        pass
    return by_pid, children


def load_mem_map(by_pid):
    """On macOS use `top -l 1` (captures compressed/swap footprint); on Linux use RSS from ps."""
    if sys.platform != "darwin":
        return {pid: (info["rss_mb"], 0.0) for pid, info in by_pid.items()}

    def to_mb(s):
        s = s.strip().rstrip("+-")
        if s.endswith("G"):
            return float(s[:-1]) * 1024.0
        if s.endswith("M"):
            return float(s[:-1])
        if s.endswith("K"):
            return float(s[:-1]) / 1024.0
        return 0.0

    mem = {}
    try:
        out = subprocess.check_output(["top", "-l", "1", "-stats", "pid,command,mem,cmprs"], text=True)
        for line in out.splitlines():
            m = re.match(r"^\s*(\d+)\s+omp\s+(\S+)\s+(\S+)", line)
            if m:
                mem[int(m.group(1))] = (round(to_mb(m.group(2)), 1), round(to_mb(m.group(3)), 1))
    except Exception:
        pass
    return mem


def extract_session_from_argv(argv_list):
    if not argv_list:
        return None
    for i, a in enumerate(argv_list):
        if a in ("--resume", "--restore", "-r") and i + 1 < len(argv_list):
            p = argv_list[i + 1]
            if p.endswith(".jsonl") and os.path.exists(p):
                return p
        elif a.startswith("--resume=") or a.startswith("--restore="):
            p = a.split("=", 1)[1]
            if p.endswith(".jsonl") and os.path.exists(p):
                return p
    return None


def cmd_check_batch(args):
    candidates = json.load(sys.stdin)
    now = time.time()
    grace_sec = max(0.0, float(args.grace_mins) * 60.0)
    titles, raw_titles = load_titles()
    transcript_last = load_transcript_last()
    live_units = load_live_daemon_units()
    by_pid, children = load_process_table()
    mem_map = load_mem_map(by_pid)

    results = []
    for c in candidates:
        pid = int(c.get("pid") or 0)
        pinfo = by_pid.get(pid)
        reasons = []

        # Confirm parent shell exists so terminating omp won't close the pane
        ancestors = c.get("ancestors") or []
        has_shell = any((a.get("name") or "").lower() in SHELL_NAMES for a in ancestors)
        if not has_shell:
            reasons.append("no_parent_shell")

        # Locate session .jsonl path
        sess_path = extract_session_from_argv(c.get("resume_command"))
        tty_cwd = None
        if not sess_path and pinfo and pinfo["tty"] not in ("??", "?"):
            tty_base = os.path.basename(pinfo["tty"])
            tf = os.path.join(OMP_TTY_SESS_DIR, tty_base)
            if os.path.exists(tf):
                try:
                    with open(tf, encoding="utf-8", errors="ignore") as f:
                        tl = f.read().splitlines()
                    if len(tl) >= 2 and os.path.exists(tl[1].strip()):
                        tty_cwd = tl[0].strip()
                        sess_path = tl[1].strip()
                except Exception:
                    pass
        if not sess_path and pinfo:
            am = re.search(r"--(?:resume|restore)\s+(\S+\.jsonl)", pinfo["args"])
            if am and os.path.exists(am.group(1)):
                sess_path = am.group(1)

        if not sess_path:
            reasons.append("no_session_file")

        last_ts, sid, incomplete = inspect_jsonl(sess_path) if sess_path else (None, None, False)
        if sess_path in transcript_last and transcript_last[sess_path]:
            if last_ts is None or transcript_last[sess_path] > last_ts:
                last_ts = transcript_last[sess_path]

        idle_days = round(max(0.0, (now - last_ts) / 86400.0), 2) if last_ts else 0.0

        # Gate 1: OSC 7501 status
        for rec in (c.get("status_records") or []):
            st = (rec.get("state") or "").lower()
            if st in ("working", "blocked"):
                reasons.append(f"osc7501_{st}")
                break

        # Gate 2: omp daemon.db active background units owned by this session
        if sid and sid in live_units:
            reasons.append("daemon_unit:" + ",".join(live_units[sid]))

        # Gate 3: Child processes of omp (excluding omp's idle built-in eval helpers)
        ch = filter_blocking_children(pid, children)
        if ch:
            ch_desc = ",".join(f"{x['comm']}({x['pid']})" for x in ch[:3])
            reasons.append(f"child_proc:{ch_desc}")

        # Gate 4: Listening TCP ports in this terminal (excluding omp's own loopback socket)
        ports = filter_blocking_ports(pid, c.get("ports") or [])
        if ports:
            reasons.append(f"listening_ports:{len(ports)}")

        # Gate 5: Unclosed turn in JSONL
        if incomplete:
            reasons.append("incomplete_turn")

        # Focus guard (skipped when --force)
        if c.get("focused") and not args.force:
            reasons.append("focused_pane")

        # Post-resume grace period (skipped when --force)
        if pinfo and not args.force and grace_sec > 0 and pinfo.get("etime_sec", 999999) < grace_sec:
            mins = round(pinfo["etime_sec"] / 60.0, 1)
            reasons.append(f"recently_resumed:{mins}m<{int(args.grace_mins)}m")

        # Idle threshold (skipped when --force)
        if not args.force and idle_days < args.days:
            reasons.append(f"active_recently:{idle_days}d<{args.days}d")

        if args.unsafe_force:
            reasons = [r for r in reasons if r in ("no_parent_shell", "no_session_file")]

        mem_mb, cmprs_mb = mem_map.get(pid, (pinfo["rss_mb"] if pinfo else 0.0, 0.0))
        cwd = c.get("cwd") or tty_cwd or os.path.expanduser("~")
        title = titles.get(sid, "") if sid else ""
        if not title and sess_path:
            title = os.path.basename(sess_path)[:40]

        orig_term_title = clean_term_title(c.get("term_title") or "")
        if not orig_term_title and sid and raw_titles.get(sid):
            orig_term_title = "π > " + raw_titles[sid]

        omp_bin = resolve_omp_bin(c.get("resume_command"))

        results.append({
            "block_id": c.get("block_id"),
            "session_id": c.get("session_id"),
            "window_id": c.get("window_id"),
            "window_label": c.get("window_label") or "",
            "pid": pid,
            "omp_session_id": sid or "",
            "session_path": sess_path or "",
            "cwd": cwd,
            "omp_bin": omp_bin,
            "title": title,
            "term_title": orig_term_title,
            "idle_days": idle_days,
            "mem_mb": mem_mb,
            "cmprs_mb": cmprs_mb,
            "eligible": len(reasons) == 0,
            "reasons": reasons,
        })

    json.dump({"results": results}, sys.stdout, ensure_ascii=False)


def cmd_write_state(_args):
    payload = json.load(sys.stdin)
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    os.chmod(STATE_DIR, 0o700)

    block_id = payload.get("block_id", "unknown")
    safe_id = re.sub(r"[^A-Za-z0-9_.-]", "_", block_id)
    vt_path = os.path.join(STATE_DIR, f"{safe_id}.vt")
    meta_path = os.path.join(STATE_DIR, f"{safe_id}.meta")
    json_path = os.path.join(STATE_DIR, f"{safe_id}.json")

    vt_content = payload.get("vt_content") or ""
    atomic_write_0600(vt_path, vt_content)

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    title = clean_text(payload.get("title") or "", 120)
    term_title = clean_term_title(payload.get("term_title") or "", 200)
    cwd = (payload.get("cwd") or os.path.expanduser("~")).replace("\n", "")
    session_path = (payload.get("session_path") or "").replace("\n", "")
    omp_bin = (payload.get("omp_bin") or resolve_omp_bin()).replace("\n", "")
    raw_idle = payload.get("idle_days")
    idle_days = f"{float(raw_idle):.1f}" if raw_idle is not None and str(raw_idle) != "" else ""
    freed_mb = str(int(round(float(payload.get("mem_mb") or 0))))

    meta_lines = [
        f"vt={vt_path}",
        f"session={session_path}",
        f"cwd={cwd}",
        f"omp_bin={omp_bin}",
        f"title={title}",
        f"term_title={term_title}",
        f"idle_days={idle_days}",
        f"freed_mb={freed_mb}",
        f"frozen_at={now_str}",
    ]
    atomic_write_0600(meta_path, "\n".join(meta_lines) + "\n")

    record = {
        "block_id": block_id,
        "session_id": payload.get("session_id"),
        "window_id": payload.get("window_id"),
        "window_label": payload.get("window_label"),
        "vt_path": vt_path,
        "meta_path": meta_path,
        "session_path": session_path,
        "omp_session_id": payload.get("omp_session_id"),
        "cwd": cwd,
        "title": title,
        "term_title": term_title,
        "idle_days": payload.get("idle_days"),
        "freed_mb": payload.get("mem_mb"),
        "frozen_at": now_str,
    }
    atomic_write_0600(json_path, json.dumps(record, ensure_ascii=False, indent=2) + "\n")

    json.dump({"meta_path": meta_path, "vt_path": vt_path, "json_path": json_path}, sys.stdout)


def cmd_stop_pid(args):
    pid = int(args.pid)
    try:
        comm = subprocess.check_output(["ps", "-o", "comm=", "-p", str(pid)], text=True).strip()
    except subprocess.CalledProcessError:
        json.dump({"ok": True, "already_gone": True}, sys.stdout)
        return
    base = os.path.basename(comm)
    if base != "omp":
        json.dump({"ok": False, "error": f"refusing to signal non-omp process: {comm}"}, sys.stdout)
        return
    try:
        os.kill(pid, signal.SIGTERM)
        json.dump({"ok": True, "signaled": pid}, sys.stdout)
    except ProcessLookupError:
        json.dump({"ok": True, "already_gone": True}, sys.stdout)
    except Exception as e:
        json.dump({"ok": False, "error": str(e)}, sys.stdout)


def cmd_list_frozen(_args):
    items = []
    if os.path.isdir(STATE_DIR):
        for fn in sorted(os.listdir(STATE_DIR)):
            if fn.endswith(".json"):
                try:
                    with open(os.path.join(STATE_DIR, fn), encoding="utf-8") as f:
                        items.append(json.load(f))
                except Exception:
                    pass
    json.dump({"items": items}, sys.stdout, ensure_ascii=False)


def cmd_gc_state(args):
    """Remove orphaned .vt/.meta/.json files not matching any active frozen block and older than max_age_days."""
    payload = json.load(sys.stdin)
    active_ids = {re.sub(r"[^A-Za-z0-9_.-]", "_", bid) for bid in (payload.get("active_blocks") or [])}
    cutoff = time.time() - max(0.0, float(args.max_age_days)) * 86400.0
    removed = 0
    if os.path.isdir(STATE_DIR):
        for fn in os.listdir(STATE_DIR):
            for ext in (".vt", ".meta", ".json"):
                if fn.endswith(ext):
                    stem = fn[: -len(ext)]
                    if stem not in active_ids:
                        fp = os.path.join(STATE_DIR, fn)
                        try:
                            if os.path.getmtime(fp) < cutoff:
                                os.unlink(fp)
                                removed += 1
                        except OSError:
                            pass
                    break
    json.dump({"removed": removed}, sys.stdout)


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)

    c1 = sub.add_parser("check-batch")
    c1.add_argument("--days", type=float, default=3.0)
    c1.add_argument("--grace-mins", type=float, default=30.0)
    c1.add_argument("--force", action="store_true")
    c1.add_argument("--unsafe-force", action="store_true")
    c1.set_defaults(func=cmd_check_batch)

    c2 = sub.add_parser("write-state")
    c2.set_defaults(func=cmd_write_state)

    c3 = sub.add_parser("stop-pid")
    c3.add_argument("pid", type=int)
    c3.set_defaults(func=cmd_stop_pid)

    c4 = sub.add_parser("list-frozen")
    c4.set_defaults(func=cmd_list_frozen)

    c5 = sub.add_parser("gc-state")
    c5.add_argument("--max-age-days", type=float, default=7.0)
    c5.set_defaults(func=cmd_gc_state)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
