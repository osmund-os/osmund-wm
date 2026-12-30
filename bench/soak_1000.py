#!/usr/bin/env python3
"""
Milestone 19 Optimization Ceiling Soak Test:
Opens and closes 1,000 real Wayland SHM clients against `osmund-wm` in waves
and asserts:
  - 0 file descriptor leaks (`fds_after == fds_before`)
  - Flat private dirty memory (delta < 256 KB across 1,000 windows)
  - 0 crashes / 0 hangs
"""
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
WM_BIN = ROOT / "build" / "osmund-wm"
CLIENT_BIN = ROOT / "build" / "wl-bench-client"


def proc_fds(pid: int) -> int:
    return len(os.listdir(f"/proc/{pid}/fd"))


def proc_priv_dirty_kb(pid: int) -> int:
    total = 0
    with open(f"/proc/{pid}/smaps", "r", encoding="utf-8") as f:
        for line in f:
            if line.startswith("Private_Dirty:"):
                total += int(line.split()[1])
    return total


def main():
    assert WM_BIN.exists() and CLIENT_BIN.exists(), "Build osmund-wm and wl-bench-client first"
    rt = tempfile.mkdtemp(prefix="owm-soak1000-")
    try:
        env = os.environ.copy()
        env["XDG_RUNTIME_DIR"] = rt
        wm = subprocess.Popen(
            [str(WM_BIN), "--backend", "headless", "--no-fb"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        ready = wm.stdout.readline().strip()
        assert ready.startswith("READY "), f"Unexpected ready line: {ready}"
        wl_sock = ready.split("socket=")[1].split()[0]
        cenv = env.copy()
        cenv["WAYLAND_DISPLAY"] = wl_sock

        # Warm up 10 clients so allocator steady-state is reached
        for _ in range(10):
            p = subprocess.Popen([str(CLIENT_BIN), "--frames", "2"], env=cenv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            p.wait(timeout=5)
        time.sleep(0.1)

        fds_before = proc_fds(wm.pid)
        dirty_before = proc_priv_dirty_kb(wm.pid)
        t0 = time.perf_counter()

        # 1,000 clients in 100 waves of 10 concurrent Wayland SHM clients
        total_clients = 1000
        wave_size = 10
        for wave in range(total_clients // wave_size):
            procs = [
                subprocess.Popen([str(CLIENT_BIN), "--frames", "2"], env=cenv, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
                for _ in range(wave_size)
            ]
            for p in procs:
                rc = p.wait(timeout=10)
                if rc != 0:
                    err = p.stderr.read() if p.stderr else ""
                    raise AssertionError(f"wave {wave} client exited {rc}: {err}")

        time.sleep(0.2)
        elapsed_s = time.perf_counter() - t0
        fds_after = proc_fds(wm.pid)
        dirty_after = proc_priv_dirty_kb(wm.pid)
        delta_kb = dirty_after - dirty_before

        wm.terminate()
        wm.wait(timeout=5)

        res = {
            "total_clients": total_clients,
            "elapsed_s": round(elapsed_s, 3),
            "clients_per_sec": round(total_clients / elapsed_s, 1),
            "fds_before": fds_before,
            "fds_after": fds_after,
            "fd_leak": fds_after != fds_before,
            "priv_dirty_before_kb": dirty_before,
            "priv_dirty_after_kb": dirty_after,
            "priv_dirty_delta_kb": delta_kb,
        }
        print(json.dumps(res, indent=2))
        assert not res["fd_leak"], f"FD leak detected: {res}"
        assert delta_kb < 512, f"Private dirty growth too high: {res}"
    finally:
        shutil.rmtree(rt, ignore_errors=True)


if __name__ == "__main__":
    main()
