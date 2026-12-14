"""
AI Tech Consultant — One-Command Launcher
Starts all three connected services in order:
  1. Task 1: Knowledge Brain (Python · FastAPI)    -> http://127.0.0.1:8001
  2. Task 2: Inbox Agent     (TypeScript · Node)   -> http://127.0.0.1:3000
  3. Task 3: Meeting to Scope (Python · FastAPI)   -> http://127.0.0.1:8003

Usage:
  python start.py            # Launch all 3 services
  python start.py --test     # Run unit & typecheck suites for all 3 tasks
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
IS_WIN = os.name == "nt"


def venv_python(task_dir: str) -> str:
    base = REPO_ROOT / task_dir / ".venv"
    candidate = base / ("Scripts/python.exe" if IS_WIN else "bin/python")
    return str(candidate) if candidate.exists() else sys.executable


def npm_cmd() -> str:
    return "npm.cmd" if IS_WIN else "npm"


def wait_for_health(url: str, label: str, timeout_s: float = 25.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2.0) as resp:
                if resp.status == 200:
                    print(f"  [OK] {label} is ready -> {url}")
                    return True
        except (urllib.error.URLError, TimeoutError, OSError):
            time.sleep(0.6)
    print(f"  [WARN] {label} did not respond within {timeout_s:.0f}s ({url})")
    return False


def run_all_tests() -> int:
    steps = [
        (
            "Task 1 (Knowledge Brain · Python pytest)",
            [venv_python("task1-knowledge-brain"), "-m", "pytest", "tests", "-v"],
            REPO_ROOT / "task1-knowledge-brain",
        ),
        (
            "Task 2 (Inbox Agent · TypeScript strict typecheck)",
            [npm_cmd(), "run", "typecheck"],
            REPO_ROOT / "task2-inbox-agent",
        ),
        (
            "Task 2 (Inbox Agent · TypeScript Vitest)",
            [npm_cmd(), "test"],
            REPO_ROOT / "task2-inbox-agent",
        ),
        (
            "Task 3 (Meeting to Scope · Python pytest)",
            [venv_python("task3-meeting-to-scope"), "-m", "pytest", "tests", "-v"],
            REPO_ROOT / "task3-meeting-to-scope",
        ),
    ]
    for label, cmd, cwd in steps:
        print(f"\n=== Running {label} ===")
        res = subprocess.run(cmd, cwd=str(cwd))
        if res.returncode != 0:
            print(f"[FAILED] {label} exited with code {res.returncode}")
            return res.returncode
    print("\nAll tests and strict typechecks passed across Tasks 1, 2, and 3!")
    return 0


def launch_all() -> int:
    procs: list[tuple[str, subprocess.Popen[bytes]]] = []

    def shutdown(*_args: object) -> None:
        print("\nShutting down AI Tech Consultant services...")
        for name, p in reversed(procs):
            if p.poll() is None:
                print(f"  Stopping {name}...")
                p.terminate()
        for _, p in procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, shutdown)

    print("Starting AI Tech Consultant (3 connected services)...\n")

    # 1. Task 1: Knowledge Brain (must start first so Tasks 2 & 3 can connect)
    p1 = subprocess.Popen(
        [venv_python("task1-knowledge-brain"), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8001"],
        cwd=str(REPO_ROOT / "task1-knowledge-brain"),
    )
    procs.append(("Task 1: Knowledge Brain", p1))
    wait_for_health("http://127.0.0.1:8001/api/v1/health", "Task 1: Knowledge Brain")

    # 2. Task 2: Inbox Agent (Strict TypeScript)
    p2 = subprocess.Popen(
        [npm_cmd(), "run", "start"],
        cwd=str(REPO_ROOT / "task2-inbox-agent"),
    )
    procs.append(("Task 2: Inbox Agent", p2))
    wait_for_health("http://127.0.0.1:3000/api/health", "Task 2: Inbox Agent")

    # 3. Task 3: Meeting to Scope (Python)
    p3 = subprocess.Popen(
        [venv_python("task3-meeting-to-scope"), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8003"],
        cwd=str(REPO_ROOT / "task3-meeting-to-scope"),
    )
    procs.append(("Task 3: Meeting to Scope", p3))
    wait_for_health("http://127.0.0.1:8003/api/health", "Task 3: Meeting to Scope")

    print("\n" + "=" * 68)
    print("AI Tech Consultant is running! Open any screen below:")
    print("  1. Knowledge Brain (Python)    : http://127.0.0.1:8001/")
    print("     Knowledge Brain API Docs    : http://127.0.0.1:8001/docs")
    print("  2. Inbox Agent (TypeScript)    : http://127.0.0.1:3000/")
    print("  3. Meeting to Scope (Python)   : http://127.0.0.1:8003/")
    print("Press Ctrl+C to stop all services.")
    print("=" * 68 + "\n")

    try:
        while True:
            for name, p in procs:
                code = p.poll()
                if code is not None:
                    print(f"[ERROR] {name} exited unexpectedly with code {code}.")
                    shutdown()
            time.sleep(1.0)
    except KeyboardInterrupt:
        shutdown()
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AI Tech Consultant one-command launcher.")
    parser.add_argument("--test", action="store_true", help="Run all unit tests and strict typechecks.")
    args = parser.parse_args()
    raise SystemExit(run_all_tests() if args.test else launch_all())
