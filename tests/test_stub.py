#!/usr/bin/env python3
"""Automated unit & PTY integration tests for omp-freeze-stub."""

import hashlib
import os
import pty
import select
import shutil
import subprocess
import sys
import tempfile
import time

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(REPO_ROOT, "build", "omp-freeze-stub")


def test_sha256_osc7577_vector():
    # Official OSC 7577 spec test vector from Rex docs
    sample = "pid=74877:time=1795543200:clear=1:dummy-token-replace-me"
    expected = "c30603369f98fef581a4098be889175b0c74f0641e49f8b25f4326cb38f97c93"
    got = subprocess.check_output([BIN, "--self-test-sha256", sample], text=True).strip()
    assert got == expected, f"SHA-256 mismatch: got={got}, expected={expected}"
    for msg in ["", "abc", "a" * 1000]:
        g = subprocess.check_output([BIN, "--self-test-sha256", msg], text=True).strip()
        e = hashlib.sha256(msg.encode()).hexdigest()
        assert g == e, f"SHA-256 mismatch for len={len(msg)}"
    print("PASS: test_sha256_osc7577_vector")


def read_pty(master_fd, timeout=0.5):
    chunks = []
    deadline = time.time() + timeout
    while time.time() < deadline:
        rem = max(0.01, deadline - time.time())
        r, _, _ = select.select([master_fd], [], [], rem)
        if not r:
            break
        try:
            data = os.read(master_fd, 4096)
            if not data:
                break
            chunks.append(data)
        except OSError:
            break
    return b"".join(chunks)


def test_pty_click_scroll_drag_and_utf8():
    tmp = tempfile.mkdtemp(prefix="omp-stub-test-")
    try:
        vt = os.path.join(tmp, "snap.vt")
        meta = os.path.join(tmp, "snap.meta")
        fake_omp = os.path.join(tmp, "fake_omp.sh")
        with open(vt, "w", encoding="utf-8") as f:
            f.write("\nhello frozen world\n")
        with open(fake_omp, "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\necho "WOKE_UP:$*"\n')
        os.chmod(fake_omp, 0o755)
        # Long multi-byte CJK title (>72 bytes) to verify UTF-8 safe truncation
        cjk_title = "测试超长中文标题确保不会被多字节截断产生非法字符乱码问题验证边界情况测试完成"
        with open(meta, "w", encoding="utf-8") as f:
            f.write(f"vt={vt}\nsession=/tmp/s.jsonl\ncwd={tmp}\nomp_bin={fake_omp}\n")
            f.write(f"title={cjk_title}\nterm_title=π > {cjk_title}\nidle_days=4.2\nfreed_mb=320\n")

        master, slave = pty.openpty()
        env = os.environ.copy()
        env["OSC7577_TOKEN"] = "test-token-1234567890123456"
        env["OMP_FREEZER_LANG"] = "zh"
        p = subprocess.Popen(
            [BIN, "--meta", meta],
            stdin=slave, stdout=slave, stderr=slave,
            env=env, close_fds=True,
        )
        os.close(slave)

        out = read_pty(master, timeout=0.6)
        text = out.decode("utf-8", errors="strict")  # Must be 100% valid UTF-8!
        assert "FROZEN omp" in text, "Missing frozen banner"
        assert "hello frozen world" in text, "Missing VT snapshot"
        assert "]7501;state=idle:app=omp:" in text, "Missing OSC 7501 app=omp"
        assert "]7577;" in text and ":mac=" in text, "Missing OSC 7577 report"
        assert "]2;💤 π > " in text, "Missing OSC 2 sleeping title"

        # Send SGR scroll wheel + drag selection -> must remain alive
        os.write(master, b"\x1b[<64;10;5M\x1b[<0;10;5M\x1b[<0;40;5m")
        time.sleep(0.2)
        assert p.poll() is None, "Stub should ignore scroll and drag"

        # Send SGR single click -> must wake up and exec fake_omp
        os.write(master, b"\x1b[<0;15;5M\x1b[<0;15;5m")
        woke_out = read_pty(master, timeout=0.8).decode("utf-8", errors="ignore")
        rc = p.wait(timeout=2)
        os.close(master)
        assert rc == 0, f"Unexpected exit code: {rc}"
        assert "WOKE_UP:--resume /tmp/s.jsonl" in woke_out, f"Missing wake output: {woke_out!r}"
        print("PASS: test_pty_click_scroll_drag_and_utf8")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_pty_user_quit_clears_osc():
    tmp = tempfile.mkdtemp(prefix="omp-stub-quit-")
    try:
        meta = os.path.join(tmp, "snap.meta")
        with open(meta, "w", encoding="utf-8") as f:
            f.write("session=/tmp/s.jsonl\ncwd=/tmp\ntitle=QuitTest\n")
        master, slave = pty.openpty()
        env = os.environ.copy()
        env["OSC7577_TOKEN"] = "test-token-1234567890123456"
        p = subprocess.Popen(
            [BIN, "--meta", meta],
            stdin=slave, stdout=slave, stderr=slave,
            env=env, close_fds=True,
        )
        os.close(slave)
        _ = read_pty(master, timeout=0.4)
        os.write(master, b"q")
        out = read_pty(master, timeout=0.6).decode("utf-8", errors="ignore")
        rc = p.wait(timeout=2)
        os.close(master)
        assert rc == 0
        assert "clear=1" in out, "Expected OSC 7577 clear=1 on user quit"
        assert "7501;state=clear" in out, "Expected OSC 7501 clear on user quit"
        assert "\x1b]2;\x1b\\" in out, "Expected OSC 2 title clear on user quit"
        print("PASS: test_pty_user_quit_clears_osc")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    test_sha256_osc7577_vector()
    test_pty_click_scroll_drag_and_utf8()
    test_pty_user_quit_clears_osc()
    print("ALL TESTS PASSED")
