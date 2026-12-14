"""
End-to-end live 3-service integration smoke test.
Starts Task 1 (:8001), Task 2 (:3000), and Task 3 (:8003), verifies real HTTP cross-service
calls (Task 2 -> Task 1, Task 3 -> Task 1), tests the approval gate (HTTP 403), and shuts down cleanly.
"""

from __future__ import annotations

import json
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


def http_json(url: str, method: str = "GET", body: dict[str, object] | None = None) -> tuple[int, dict[str, object]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if data is not None else {},
    )
    try:
        with urllib.request.urlopen(req, timeout=20.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, {"detail": raw}


def wait_ok(url: str, label: str, proc: subprocess.Popen[bytes], timeout: float = 30.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if proc.poll() is not None:
            out, err = proc.communicate(timeout=2)
            raise RuntimeError(f"{label} exited early ({proc.returncode}):\n{out.decode(errors='ignore')}\n{err.decode(errors='ignore')}")
        try:
            code, _ = http_json(url)
            if code == 200:
                print(f"[OK] {label} ready", flush=True)
                return
        except Exception:
            time.sleep(0.5)
    raise RuntimeError(f"{label} failed to start on {url} within {timeout}s")


def main() -> int:
    procs: list[subprocess.Popen[bytes]] = []
    try:
        p1 = subprocess.Popen(
            [venv_python("task1-knowledge-brain"), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8001"],
            cwd=str(REPO_ROOT / "task1-knowledge-brain"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        procs.append(p1)
        wait_ok("http://127.0.0.1:8001/api/v1/health", "Task 1 Knowledge Brain", p1)

        p2 = subprocess.Popen(
            [npm_cmd(), "run", "start"],
            cwd=str(REPO_ROOT / "task2-inbox-agent"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        procs.append(p2)
        wait_ok("http://127.0.0.1:3000/api/health", "Task 2 Inbox Agent", p2)

        p3 = subprocess.Popen(
            [venv_python("task3-meeting-to-scope"), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8003"],
            cwd=str(REPO_ROOT / "task3-meeting-to-scope"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        procs.append(p3)
        wait_ok("http://127.0.0.1:8003/api/health", "Task 3 Meeting to Scope", p3)

        # 1. Verify Task 2 & Task 3 both report Task 1 connected
        _, h2 = http_json("http://127.0.0.1:3000/api/health")
        _, h3 = http_json("http://127.0.0.1:8003/api/health")
        assert h2["knowledgeBrain"]["ok"] is True, f"Task 2 not connected to Task 1: {h2}"  # type: ignore[index]
        assert h3["knowledge_brain"]["ok"] is True, f"Task 3 not connected to Task 1: {h3}"  # type: ignore[index]
        print("[OK] Cross-service health verified (Task 2 -> Task 1, Task 3 -> Task 1)")

        # 2. Task 2 live draft generation calling Task 1 over HTTP
        code, draft = http_json("http://127.0.0.1:3000/api/emails/EM-001/draft", method="POST", body={})
        assert code == 200 and draft["kbAvailable"] is True, f"Task 2 draft failed: {code} {draft}"
        print(f"[OK] Task 2 generated draft {draft['id']} via live Task 1 API (category={draft['category']}, kbAvailable=True)")

        # 3. Task 3 Meeting A -> Approve -> Meeting C Follow-up Diff -> Unapproved Send Gate (403)
        code, rev_a = http_json(
            "http://127.0.0.1:8003/api/projects/proj-localhome/generate",
            method="POST",
            body={"meeting_id": "mtg-a", "model_mode": "routed"},
        )
        assert code == 200, f"Task 3 Meeting A failed: {code} {rev_a}"
        assert all(f["kb_available"] is True for f in rev_a["feasibility"])  # type: ignore[union-attr]

        # Approve Meeting A baseline
        code, _ = http_json(
            f"http://127.0.0.1:8003/api/revisions/{rev_a['revision_id']}/approval",
            method="POST",
            body={"decision": "approve", "reviewer_name": "E2E Smoke", "notes": "Approved baseline"},
        )
        assert code == 200

        # Run Meeting C follow-up diff
        code, rev_c = http_json(
            "http://127.0.0.1:8003/api/projects/proj-localhome/generate",
            method="POST",
            body={"meeting_id": "mtg-c", "model_mode": "routed"},
        )
        assert code == 200 and rev_c["diff_report"] is not None, f"Meeting C diff failed: {code} {rev_c}"

        # Verify unapproved send is blocked with HTTP 403
        send_code, _ = http_json(f"http://127.0.0.1:8003/api/revisions/{rev_c['revision_id']}/send", method="POST", body={})
        assert send_code == 403, f"Expected HTTP 403 on unapproved send, got {send_code}"
        print(
            f"[OK] Task 3 E2E passed (Meeting A approved -> Meeting C diff items={len(rev_c['diff_report']['items'])} -> unapproved send blocked with HTTP 403)"  # type: ignore[index]
        )
        print("\nEND-TO-END 3-SERVICE INTEGRATION SMOKE TEST PASSED!")
        return 0
    finally:
        for p in reversed(procs):
            if p.poll() is None:
                p.terminate()
        for p in procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()


if __name__ == "__main__":
    raise SystemExit(main())
