"""Auto-reloading dev runner for the FinGraph UI.

Starts ``python -m ui.fingraph`` and restarts it whenever a ``.py`` file under
the repository changes.  Static UI assets are already read from disk per
request, so only Python edits need a restart.  Development only.

    python tools/dev_server.py [ui.fingraph args...]
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WATCH_DIRS = ("ui", "sandbox_engine", "graphrag", "ingestion", "india_graph")
POLL_SECONDS = 0.7
DEBOUNCE_SECONDS = 0.5
RESTART_RETRIES = 5
RETRY_DELAY_SECONDS = 2
STOP_GRACE_SECONDS = 15  # server's own SIGINT grace period; let it close LadybugDB


def snapshot() -> dict[str, float]:
    state: dict[str, float] = {}
    for d in WATCH_DIRS:
        for p in (ROOT / d).rglob("*.py"):
            if "__pycache__" in p.parts:
                continue
            try:
                state[str(p)] = p.stat().st_mtime
            except OSError:
                pass
    return state


def _ports(args: list[str]) -> list[int]:
    try:
        raw = args[args.index("--port") + 1]
        return [int(p) for p in raw.split(",")]
    except (ValueError, IndexError):
        return []


def wait_for_ports(args: list[str], timeout: float = 45.0) -> None:
    """Block until the listen ports can be bound again (the old socket closing)."""
    import socket

    deadline = time.time() + timeout
    for port in _ports(args):
        while time.time() < deadline:
            with socket.socket() as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    sock.bind(("127.0.0.1", port))
                    break
                except OSError:
                    time.sleep(0.5)


def start(args: list[str]) -> subprocess.Popen:
    cmd = [sys.executable, "-m", "ui.fingraph", *args]
    print(f"[dev] starting: {' '.join(cmd)}", flush=True)
    return subprocess.Popen(cmd, cwd=ROOT)


def stop(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    proc.send_signal(signal.SIGINT)
    try:
        proc.wait(STOP_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def main() -> None:
    args = sys.argv[1:] or ["--port", "9100,9101", "--host", "127.0.0.1", "--no-browser"]
    proc = start(args)
    seen = snapshot()
    try:
        while True:
            time.sleep(POLL_SECONDS)
            now = snapshot()
            if now != seen:
                time.sleep(DEBOUNCE_SECONDS)  # let a multi-file save settle
                now = snapshot()
                changed = sorted(k for k in set(now) | set(seen) if now.get(k) != seen.get(k))
                print(f"[dev] change in {os.path.relpath(changed[0], ROOT)}"
                      f"{' (+%d more)' % (len(changed) - 1) if len(changed) > 1 else ''}; restarting", flush=True)
                seen = now
                stop(proc)
                wait_for_ports(args)
                proc = start(args)
            elif proc.poll() is not None:
                # Usually the old socket was still closing ("port already in
                # use"): retry a few times before giving up until the next edit.
                print(f"[dev] server exited ({proc.returncode}); retrying", flush=True)
                for _ in range(RESTART_RETRIES):
                    time.sleep(RETRY_DELAY_SECONDS)
                    proc = start(args)
                    time.sleep(RETRY_DELAY_SECONDS)
                    if proc.poll() is None:
                        break
                else:
                    print("[dev] still failing; waiting for a change to retry", flush=True)
                    while snapshot() == seen:
                        time.sleep(POLL_SECONDS)
                    seen = snapshot()
                    proc = start(args)
    except KeyboardInterrupt:
        pass
    finally:
        stop(proc)


if __name__ == "__main__":
    main()
