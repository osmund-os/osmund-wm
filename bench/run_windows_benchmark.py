#!/usr/bin/env python3
"""
Cross-platform benchmark & E2E verification suite for `osmund-wm-win` (Windows 10/11)
and cross-platform `osmund-wm-mcp` over TCP loopback.

Safe & non-destructive: always runs `--dry-run` so the user's live Windows desktop
windows are NEVER moved, resized, or hidden during automated verification.
"""

import json
import os
import platform
import re
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IS_WIN = platform.system() == "Windows"
WM_BIN = ROOT / "build" / ("osmund-wm-win.exe" if IS_WIN else "osmund-wm-win-stub")
WM_OPTZ_BIN = ROOT / "build" / ("osmund-wm-win-optz.exe" if IS_WIN else "osmund-wm-win-stub")
MCP_BIN = ROOT / "build" / ("osmund-wm-mcp.exe" if IS_WIN else "osmund-wm-mcp")


def tcp_ipc(port: int, cmd: str) -> str:
    with socket.create_connection(("127.0.0.1", port), timeout=3.0) as s:
        s.sendall(cmd.encode("utf-8"))
        chunks = []
        while True:
            d = s.recv(65536)
            if not d:
                break
            chunks.append(d)
    return b"".join(chunks).decode("utf-8", "replace")


def read_win_cpu_sec(pid: int) -> float:
    if not IS_WIN:
        try:
            with open(f"/proc/{pid}/stat", "r", encoding="utf-8") as f:
                txt = f.read()
            parts = txt[txt.rfind(")") + 2:].split()
            return (int(parts[11]) + int(parts[12])) / float(os.sysconf(os.sysconf_names["SC_CLK_TCK"]))
        except Exception:
            return 0.0
    ps = f"(Get-Process -Id {pid} -ErrorAction SilentlyContinue).TotalProcessorTime.TotalSeconds"
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=5)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def bench_idle_cpu(window_s: float = 1.0) -> dict:
    p = subprocess.Popen([str(WM_BIN), "--dry-run"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        ready = p.stdout.readline().strip()
        m_port = re.search(r"ipc=tcp://127\.0\.0\.1:(\d+)", ready)
        port = int(m_port.group(1)) if m_port else 0
        time.sleep(0.15)
        c0 = read_win_cpu_sec(p.pid)
        t0 = time.perf_counter()
        time.sleep(window_s)
        c1 = read_win_cpu_sec(p.pid)
        dt = time.perf_counter() - t0
        if port:
            try:
                tcp_ipc(port, "dispatch exit")
            except Exception:
                pass
        p.wait(timeout=4)
    finally:
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                p.kill()
    pct = max(0.0, ((c1 - c0) / max(dt, 1e-6)) * 100.0)
    return {"window_s": round(dt, 3), "cpu_ms": round((c1 - c0) * 1000.0, 2), "idle_cpu_pct": round(pct, 3)}


def read_win_mem_kb(pid: int) -> dict:
    if not IS_WIN:
        return {}
    ps = (
        f"$p = Get-Process -Id {pid} -ErrorAction SilentlyContinue; "
        "if ($p) { [PSCustomObject]@{ws_kb=[math]::Round($p.WorkingSet64/1024,1); "
        "priv_kb=[math]::Round($p.PrivateMemorySize64/1024,1); "
        "threads=$p.Threads.Count; handles=$p.HandleCount} | ConvertTo-Json -Compress }"
    )
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=5)
    if r.returncode == 0 and r.stdout.strip().startswith("{"):
        return json.loads(r.stdout.strip())
    return {}


def bench_cold_startup(runs: int = 10) -> dict:
    walls, internals = [], []
    for _ in range(runs):
        t0 = time.perf_counter()
        r = subprocess.run([str(WM_BIN), "--dry-run", "--oneshot"], capture_output=True, text=True, timeout=10, check=True)
        walls.append((time.perf_counter() - t0) * 1000.0)
        m = re.search(r"startup_us=(\d+)", r.stdout)
        if m:
            internals.append(int(m.group(1)))
    return {
        "runs": runs,
        "wall_median_ms": round(statistics.median(walls), 3),
        "wall_min_ms": round(min(walls), 3),
        "wall_max_ms": round(max(walls), 3),
        "internal_median_us": round(statistics.median(internals), 1) if internals else 0,
        "internal_min_us": min(internals) if internals else 0,
    }


def bench_live_dry_run_and_mcp() -> dict:
    p = subprocess.Popen([str(WM_BIN), "--dry-run"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        ready = p.stdout.readline().strip()
        m_port = re.search(r"ipc=tcp://127\.0\.0\.1:(\d+)", ready)
        assert m_port, f"Unexpected READY line: {ready}"
        port = int(m_port.group(1))
        endpoint = f"tcp://127.0.0.1:{port}"
        time.sleep(0.15)
        mem = read_win_mem_kb(p.pid)

        ver = json.loads(tcp_ipc(port, "j/version"))
        mons = json.loads(tcp_ipc(port, "j/monitors"))
        clients = json.loads(tcp_ipc(port, "j/clients"))
        mods = json.loads(tcp_ipc(port, "j/mods"))
        batch = tcp_ipc(
            port,
            "[[BATCH]]keyword general:layout master ; dispatch workspace 2 ; dispatch theme dover ; dispatch togglemod smart-gaps ; keyword general:layout dwindle ; dispatch workspace 1",
        )
        batch_ok = all(part.strip() == "ok" for part in batch.split("\n\n\n"))
        tel = json.loads(tcp_ipc(port, "j/telemetry"))

        mcp_res = {}
        if MCP_BIN.exists():
            default_off_ok = "ai_mcp_disabled" in tcp_ipc(port, "j/semantic_tree")
            tcp_ipc(port, "dispatch ai_mcp on")
            env = os.environ.copy()
            env["OSMUND_WM_IPC"] = endpoint
            reqs = "\n".join([
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "win-bench", "version": "1.1"}}}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "id": 3, "method": "resources/list", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "ui_observe", "arguments": {}}}),
                json.dumps({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "wm_list_windows", "arguments": {}}}),
                json.dumps({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "wm_batch_dispatch", "arguments": {"commands": "dispatch workspace 3 ; dispatch workspace 1"}}}),
                json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "wm_ai_diagnostics", "arguments": {}}}),
            ]) + "\n"
            mr = subprocess.run([str(WM_BIN), "mcp"], input=reqs, env=env, capture_output=True, text=True, timeout=10)
            tcp_ipc(port, "dispatch ai_mcp off")
            replies = [json.loads(line) for line in mr.stdout.splitlines() if line.strip().startswith("{")]
            by_id = {r["id"]: r for r in replies if "id" in r}
            mcp_res = {
                "rc": mr.returncode,
                "default_off_ok": default_off_ok,
                "tool_count": len(by_id.get(2, {}).get("result", {}).get("tools", [])),
                "resource_count": len(by_id.get(3, {}).get("result", {}).get("resources", [])),
                "monitors_ok": not by_id.get(4, {}).get("result", {}).get("isError", False) and "osmund-ui" in json.dumps(by_id.get(4, {})),
                "windows_ok": not by_id.get(5, {}).get("result", {}).get("isError", False) and "[" in json.dumps(by_id.get(5, {})),
                "batch_ok": not by_id.get(6, {}).get("result", {}).get("isError", False) and "ok" in json.dumps(by_id.get(6, {})),
                "ai_diagnostics_ok": not by_id.get(7, {}).get("result", {}).get("isError", False) and "schema_version" in json.dumps(by_id.get(7, {})),
            }

        tcp_ipc(port, "dispatch exit")
        p.wait(timeout=5)
        return {
            "ready_line": ready,
            "mem": mem,
            "version": ver,
            "monitors_count": len(mons),
            "monitors": mons,
            "live_windows_discovered": len(clients),
            "mods_count": len(mods),
            "batch_all_ok": batch_ok,
            "telemetry": tel,
            "mcp": mcp_res,
        }
    finally:
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()


def main():
    assert WM_BIN.exists(), f"Missing binary: {WM_BIN}"
    data = {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "binaries": {
            "wm_kb": round(WM_BIN.stat().st_size / 1024.0, 1),
            "wm_optz_kb": round(WM_OPTZ_BIN.stat().st_size / 1024.0, 1) if WM_OPTZ_BIN.exists() else None,
            "mcp_kb": round(MCP_BIN.stat().st_size / 1024.0, 1) if MCP_BIN.exists() else None,
        },
        "startup": bench_cold_startup(10),
        "idle_cpu": bench_idle_cpu(1.0),
        "layout_microbench": json.loads(subprocess.run([str(WM_BIN), "--bench-layout", "10000"], capture_output=True, text=True, check=True).stdout),
        "simd_microbench": json.loads(subprocess.run([str(WM_BIN), "--bench-simd", "500"], capture_output=True, text=True, check=True).stdout),
        "damage_microbench": json.loads(subprocess.run([str(WM_BIN), "--bench-damage", "1000"], capture_output=True, text=True, check=True).stdout),
        "live_dry_run_and_mcp": bench_live_dry_run_and_mcp(),
    }
    out_file = ROOT / "build" / "windows-benchmark-results.json"
    out_file.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
