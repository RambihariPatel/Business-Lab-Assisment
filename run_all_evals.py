"""
Run all 75 evaluation cases (25 per task) end-to-end with a live Task 1 Knowledge Brain API.
- With ANTHROPIC_API_KEY set in .env: runs full Claude Haiku vs. Claude Sonnet comparisons.
- Without ANTHROPIC_API_KEY: runs real retrieval comparisons (Hybrid vs Vector vs Keyword) and
  deterministic pipeline/safety baseline evals.
"""

from __future__ import annotations

import os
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
    return str(base / ("Scripts/python.exe" if IS_WIN else "bin/python"))


def npm_cmd() -> str:
    return "npm.cmd" if IS_WIN else "npm"


def wait_ok(url: str, timeout: float = 25.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(url, timeout=2.0) as resp:
                if resp.status == 200:
                    return
        except (urllib.error.URLError, TimeoutError, OSError):
            time.sleep(0.5)
    raise RuntimeError(f"Task 1 failed to start on {url}")


def main() -> int:
    env_text = (REPO_ROOT / ".env").read_text(encoding="utf-8", errors="ignore") if (REPO_ROOT / ".env").exists() else ""
    has_key = (
        bool(os.getenv("ANTHROPIC_API_KEY"))
        or bool(os.getenv("GROQ_API_KEY"))
        or "ANTHROPIC_API_KEY=sk-" in env_text
        or "GROQ_API_KEY=gsk_" in env_text
    )

    print("=== 1/3: Task 1 Knowledge Brain Evaluation (25 cases × 2 models) ===")
    t1_cmd = [
        venv_python("task1-knowledge-brain"),
        "evaluation/run_eval.py",
        "--modes",
        "hybrid",
    ]
    if not has_key:
        t1_cmd += ["--models", "offline-retrieval-only"]
    res1 = subprocess.run(t1_cmd, cwd=str(REPO_ROOT / "task1-knowledge-brain"))
    if res1.returncode != 0:
        return res1.returncode

    # Boot Task 1 API so Task 2 and Task 3 evals query the live Knowledge Brain
    print("\nStarting Task 1 Knowledge Brain API for Task 2 & Task 3 evaluations...")
    p1 = subprocess.Popen(
        [venv_python("task1-knowledge-brain"), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8001"],
        cwd=str(REPO_ROOT / "task1-knowledge-brain"),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        wait_ok("http://127.0.0.1:8001/api/v1/health")

        print("\n=== 2/3: Task 2 Inbox Agent Evaluation (25 held-out emails) ===")
        res2 = subprocess.run([npm_cmd(), "run", "eval"], cwd=str(REPO_ROOT / "task2-inbox-agent"))
        if res2.returncode != 0:
            return res2.returncode

        print("\n=== 3/3: Task 3 Meeting to Scope Evaluation (25 cases across Meetings A, B, C) ===")
        t3_modes = ["fast", "routed", "strong"] if has_key else ["routed"]
        res3 = subprocess.run(
            [venv_python("task3-meeting-to-scope"), "evaluation/run_eval.py", "--modes", *t3_modes],
            cwd=str(REPO_ROOT / "task3-meeting-to-scope"),
        )
        if res3.returncode != 0:
            return res3.returncode
    finally:
        if p1.poll() is None:
            p1.terminate()
            try:
                p1.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p1.kill()

    print("\nAll 75 evaluation cases completed! Results saved to:")
    print("  - task1-knowledge-brain/evaluation/results.csv & summary.json")
    print("  - task2-inbox-agent/src/evaluation/results.csv & summary.json")
    print("  - task3-meeting-to-scope/evaluation/results.csv & summary.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
