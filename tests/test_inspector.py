#!/usr/bin/env python3
"""Unit tests for inspect_omp.py Gate 3 (child processes) and Gate 4 (listening ports)."""

import importlib.util
import os

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSPECTOR_PATH = os.path.join(REPO_ROOT, "src", "inspect_omp.py")

spec = importlib.util.spec_from_file_location("inspect_omp", INSPECTOR_PATH)
insp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(insp)


def test_filter_blocking_children():
    omp_pid = 1000

    # Idle built-in Python & JS eval helpers with no grandchildren -> safe to ignore
    children_idle = {
        omp_pid: [
            {
                "pid": 1001,
                "comm": "Python",
                "args": "/usr/bin/python3 -u /var/folders/xx/T/omp-python-runner-501/runner-abc123.py",
            },
            {
                "pid": 1002,
                "comm": "omp",
                "args": "/opt/homebrew/bin/omp __omp_worker_js_eval_process",
            },
        ]
    }
    assert insp.filter_blocking_children(omp_pid, children_idle) == []

    # Built-in helper that spawned a grandchild subprocess -> MUST block
    children_with_grandchild = {
        omp_pid: [
            {
                "pid": 1001,
                "comm": "Python",
                "args": "/usr/bin/python3 -u /tmp/omp-python-runner-1000/runner-xyz.py",
            },
        ],
        1001: [
            {"pid": 1099, "comm": "uvicorn", "args": "uvicorn app:app --port 8000"},
        ],
    }
    res = insp.filter_blocking_children(omp_pid, children_with_grandchild)
    assert len(res) == 1 and res[0]["pid"] == 1001

    # Ordinary user child process -> MUST block
    children_user = {
        omp_pid: [
            {"pid": 1003, "comm": "Python", "args": "/usr/bin/python3 my_worker.py"},
            {"pid": 1002, "comm": "omp", "args": "/usr/local/bin/omp __omp_worker_js_eval_process"},
        ]
    }
    res2 = insp.filter_blocking_children(omp_pid, children_user)
    assert len(res2) == 1 and res2[0]["pid"] == 1003
    print("PASS: test_filter_blocking_children")


def test_filter_blocking_ports():
    omp_pid = 2000

    # Self-owned loopback sockets -> safe to ignore
    self_ports = [
        {"pid": 2000, "address": "127.0.0.1", "port": 55176, "protocol": "tcp"},
        {"pid": 2000, "address": "::1", "port": 55177, "protocol": "tcp"},
        {"pid": 2000, "address": "[::1]", "port": 55178, "protocol": "tcp"},
        {"pid": 2000, "address": "localhost", "port": 55179, "protocol": "tcp"},
    ]
    assert insp.filter_blocking_ports(omp_pid, self_ports) == []

    # Child-owned loopback port -> MUST block
    child_port = [{"pid": 2001, "address": "127.0.0.1", "port": 8000, "protocol": "tcp"}]
    assert len(insp.filter_blocking_ports(omp_pid, child_port)) == 1

    # Self-owned wildcard/LAN port -> MUST block
    lan_port = [{"pid": 2000, "address": "0.0.0.0", "port": 8080, "protocol": "tcp"}]
    assert len(insp.filter_blocking_ports(omp_pid, lan_port)) == 1

    # Mixed list -> only non-self-loopback remains
    mixed = self_ports + child_port + lan_port
    got = insp.filter_blocking_ports(omp_pid, mixed)
    assert len(got) == 2
    print("PASS: test_filter_blocking_ports")


if __name__ == "__main__":
    test_filter_blocking_children()
    test_filter_blocking_ports()
    print("ALL INSPECTOR TESTS PASSED")
