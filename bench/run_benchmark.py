#!/usr/bin/env python3
"""
osmund-wm Benchmark & End-to-End Verification Suite

Verifies and benchmarks the zero-unsafe pure-Bloodlang Wayland compositor
(`osmund-wm`) and first-party Bloodlang MCP server (`osmund-wm-mcp`) head-to-head
against live Ubuntu 26.04 Hyprland 0.53.3 in isolated temporary XDG_RUNTIME_DIRs.
"""

import json
import os
import re
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WM_BIN = ROOT / "build" / "osmund-wm"
WM_OPTZ_BIN = ROOT / "build" / "osmund-wm-optz"
MCP_BIN = ROOT / "build" / "osmund-wm-mcp"
CLIENT_BIN = ROOT / "build" / "wl-bench-client"


def read_proc_mem(pid: int) -> dict:
    out = {}
    try:
        with open(f"/proc/{pid}/status", "r", encoding="utf-8") as f:
            for line in f:
                for key in ("VmRSS", "VmSize", "RssAnon", "RssFile", "RssShmem", "Threads"):
                    if line.startswith(key + ":"):
                        out[key] = int(line.split()[1])
    except FileNotFoundError:
        return {}
    try:
        with open(f"/proc/{pid}/smaps_rollup", "r", encoding="utf-8") as f:
            for line in f:
                for key in ("Rss", "Pss", "Private_Dirty", "Private_Clean", "Shared_Clean", "Shared_Dirty"):
                    if line.startswith(key + ":"):
                        out[f"smaps_{key}_kb"] = int(line.split()[1])
    except (FileNotFoundError, PermissionError):
        pass
    rss_kb = out.get("smaps_Rss_kb", out.get("VmRSS", 0))
    pss_kb = out.get("smaps_Pss_kb", rss_kb)
    out["rss_mb"] = round(rss_kb / 1024.0, 3)
    out["pss_mb"] = round(pss_kb / 1024.0, 3)
    out["private_dirty_mb"] = round(out.get("smaps_Private_Dirty_kb", 0) / 1024.0, 3)
    return out


def measure_binary(path: Path) -> dict:
    if not path.exists():
        return {}
    raw_bytes = path.stat().st_size
    stripped_bytes = raw_bytes
    with tempfile.NamedTemporaryFile(delete=False) as tf:
        tmp = Path(tf.name)
    try:
        shutil.copy2(path, tmp)
        if subprocess.run(["strip", "--strip-all", str(tmp)], capture_output=True).returncode == 0:
            stripped_bytes = tmp.stat().st_size
    finally:
        tmp.unlink(missing_ok=True)
    ldd = subprocess.run(["ldd", str(path)], capture_output=True, text=True)
    libs = [l.strip().split()[0] for l in ldd.stdout.splitlines() if "=>" in l or l.strip().startswith("/")]
    return {
        "raw_kb": round(raw_bytes / 1024.0, 1),
        "stripped_kb": round(stripped_bytes / 1024.0, 1),
        "stripped_mb": round(stripped_bytes / (1024.0 * 1024.0), 3),
        "shared_lib_count": len(libs),
        "shared_libs": libs,
    }


def ipc_send(sock_path: str, cmd: str) -> str:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(3.0)
    s.connect(sock_path)
    s.sendall(cmd.encode("utf-8"))
    chunks = []
    while True:
        data = s.recv(4096)
        if not data:
            break
        chunks.append(data)
    s.close()
    return b"".join(chunks).decode("utf-8", errors="replace")


def bench_cold_startup(extra_args: list[str], runs: int = 10) -> dict:
    wall_ms, int_us = [], []
    for _ in range(runs):
        with tempfile.TemporaryDirectory(prefix="owm-start-") as rdir:
            os.chmod(rdir, 0o700)
            env = os.environ.copy()
            env["XDG_RUNTIME_DIR"] = rdir
            env.pop("WAYLAND_DISPLAY", None)
            t0 = time.perf_counter()
            proc = subprocess.Popen([str(WM_BIN), *extra_args], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                line = proc.stdout.readline()
                t1 = time.perf_counter()
                m = re.search(r"startup_us=(\d+)", line)
                if m:
                    wall_ms.append((t1 - t0) * 1000.0)
                    int_us.append(int(m.group(1)))
            finally:
                proc.send_signal(signal.SIGTERM)
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
    return {
        "runs": len(wall_ms),
        "wall_median_ms": round(statistics.median(wall_ms), 3) if wall_ms else None,
        "wall_min_ms": round(min(wall_ms), 3) if wall_ms else None,
        "wall_max_ms": round(max(wall_ms), 3) if wall_ms else None,
        "internal_median_us": round(statistics.median(int_us), 1) if int_us else None,
        "internal_min_us": min(int_us) if int_us else None,
    }


def bench_clients(num_clients: int, extra_args: list[str], dump_ppm: str | None = None, test_ipc_mcp: bool = False) -> dict:
    with tempfile.TemporaryDirectory(prefix="owm-cli-") as rdir:
        os.chmod(rdir, 0o700)
        env = os.environ.copy()
        env["XDG_RUNTIME_DIR"] = rdir
        env.pop("WAYLAND_DISPLAY", None)
        cmd = [str(WM_BIN), "--stats-json", *extra_args]
        if dump_ppm:
            cmd.extend(["--dump-ppm", dump_ppm])
        comp = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        clients = []
        geoms = []
        ipc_res = {}
        mcp_res = {}
        try:
            ready = comp.stdout.readline().strip()
            sock = re.search(r"socket=(\S+)", ready).group(1)
            ipc_sock = re.search(r"ipc=(\S*)", ready).group(1)
            time.sleep(0.06)
            mem_idle = read_proc_mem(comp.pid)

            cenv = env.copy()
            cenv["WAYLAND_DISPLAY"] = sock
            colors = ["FF06132E", "FF0A1E44", "FF0E295A", "FF123470", "FF163F86", "FF1A2A4A", "FF0C1F3D", "FF142D52", "FF1C3B68", "FF091833"]
            for i in range(num_clients):
                cp = subprocess.Popen(
                    [str(CLIENT_BIN), "--wait", "--frames", "5", "--title", f"client-{i+1}", "--color", colors[i % len(colors)]],
                    env=cenv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                clients.append(cp)
            for cp in clients:
                geoms.append(cp.stdout.readline().strip())

            time.sleep(0.25)
            mem_loaded = read_proc_mem(comp.pid)

            if test_ipc_mcp and ipc_sock:
                ipc_res["clients_json"] = json.loads(ipc_send(ipc_sock, "j/clients"))
                ipc_res["version_json"] = json.loads(ipc_send(ipc_sock, "j/version"))
                ipc_res["mods_before"] = json.loads(ipc_send(ipc_sock, "j/mods"))
                ipc_res["toggle_mod"] = ipc_send(ipc_sock, "dispatch togglemod smart-gaps")
                ipc_res["togglesplit"] = ipc_send(ipc_sock, "dispatch togglesplit")
                ipc_res["keyword_gaps"] = ipc_send(ipc_sock, "keyword general:gaps_in 6")

                # Exercise live first-party Bloodlang MCP server over stdio!
                if MCP_BIN.exists():
                    menv = env.copy()
                    menv["OSMUND_WM_IPC"] = ipc_sock
                    reqs = "\n".join([
                        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "bench", "version": "1.0"}}}),
                        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
                        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "wm_list_windows", "arguments": {}}}),
                        json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "wm_list_mods", "arguments": {}}}),
                    ]) + "\n"
                    mp = subprocess.run([str(MCP_BIN)], input=reqs, env=menv, capture_output=True, text=True, timeout=5)
                    replies = [json.loads(l) for l in mp.stdout.splitlines() if l.strip()]
                    mcp_res = {
                        "rc": mp.returncode,
                        "reply_count": len(replies),
                        "tool_count": len(replies[1]["result"]["tools"]) if len(replies) > 1 and "result" in replies[1] else 0,
                        "windows_reply_ok": len(replies) > 2 and "result" in replies[2] and not replies[2]["result"].get("isError", False),
                        "mods_reply_ok": len(replies) > 3 and "result" in replies[3] and not replies[3]["result"].get("isError", False),
                    }
        finally:
            comp.send_signal(signal.SIGTERM)
            c_out, _ = comp.communicate(timeout=5)
            for cp in clients:
                if cp.poll() is None:
                    cp.terminate()
                    try:
                        cp.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        cp.kill()
                        cp.wait()

        stats = {}
        for l in c_out.splitlines():
            l = l.strip()
            if l.startswith("{") and l.endswith("}"):
                stats = json.loads(l)
        return {
            "num_clients": num_clients,
            "idle_mem": mem_idle,
            "loaded_mem": mem_loaded,
            "mapped_clients": len([g for g in geoms if g.startswith("CLIENT_MAPPED")]),
            "sample_geoms": geoms[:5],
            "telemetry": stats,
            "ipc_verified": ipc_res if ipc_res else None,
            "mcp_verified": mcp_res if mcp_res else None,
        }


def bench_real_foot() -> dict:
    foot = shutil.which("foot")
    if not foot:
        return {"available": False}
    with tempfile.TemporaryDirectory(prefix="owm-foot-") as rdir:
        os.chmod(rdir, 0o700)
        env = os.environ.copy()
        env["XDG_RUNTIME_DIR"] = rdir
        env.pop("WAYLAND_DISPLAY", None)
        hypr_cfg = Path.home() / ".config/hypr/hyprland.conf"
        cmd = [str(WM_BIN), "--stats-json"]
        if hypr_cfg.exists():
            cmd.extend(["--config", str(hypr_cfg)])
        comp = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            ready = comp.stdout.readline().strip()
            sock = re.search(r"socket=(\S+)", ready).group(1)
            fenv = env.copy()
            fenv["WAYLAND_DISPLAY"] = sock
            t0 = time.perf_counter()
            fp = subprocess.Popen([foot, "--", "sh", "-c", "sleep 0.35"], env=fenv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            _, ferr = fp.communicate(timeout=8)
            dt_ms = (time.perf_counter() - t0) * 1000.0
        finally:
            comp.send_signal(signal.SIGTERM)
            cout, _ = comp.communicate(timeout=5)
        stats = {}
        for l in cout.splitlines():
            if l.strip().startswith("{"):
                stats = json.loads(l.strip())
        return {
            "ok": fp.returncode == 0 and stats.get("peak_windows", 0) >= 1 and stats.get("commits", 0) >= 1,
            "foot_rc": fp.returncode,
            "ready_line": ready,
            "elapsed_ms": round(dt_ms, 2),
            "telemetry": stats,
            "foot_stderr_lines": len(ferr.splitlines()),
        }


def inspect_live_hyprland() -> dict:
    hypr_bin = Path(shutil.which("Hyprland") or "/usr/bin/Hyprland")
    info = {"binary": measure_binary(hypr_bin)}
    pg = subprocess.run(["pgrep", "-x", "Hyprland"], capture_output=True, text=True)
    pids = [int(x) for x in pg.stdout.split() if x.isdigit()]
    if pids:
        info["live_mem"] = read_proc_mem(pids[0])
        cl = subprocess.run(["hyprctl", "clients", "-j"], capture_output=True, text=True)
        if cl.returncode == 0:
            try:
                info["live_clients"] = len(json.loads(cl.stdout))
            except json.JSONDecodeError:
                pass
    return info


def main():
    print("[1/7] Binary sizes & shared library dependencies...")
    data = {
        "osmund_wm_opt3": measure_binary(WM_BIN),
        "osmund_wm_optz": measure_binary(WM_OPTZ_BIN),
        "osmund_wm_mcp": measure_binary(MCP_BIN),
        "live_hyprland": inspect_live_hyprland(),
    }

    print("[2/7] Cold startup (10 runs each: --no-fb and 1080p AVX2 FB)...")
    data["startup_nofb"] = bench_cold_startup(["--no-fb"], runs=10)
    data["startup_fb"] = bench_cold_startup([], runs=10)

    print("[3/7] Pure-Blood BSP/Dwindle layout microbench (10,000 iters)...")
    data["layout_microbench"] = json.loads(subprocess.run([str(WM_BIN), "--bench-layout", "10000"], capture_output=True, text=True, check=True).stdout)

    print("[4/7] Pure-Blood AVX2 SIMD 1080p clear microbench (500 iters)...")
    data["simd_microbench"] = json.loads(subprocess.run([str(WM_BIN), "--bench-simd", "500"], capture_output=True, text=True, check=True).stdout)

    print("[5/7] 5 & 10 real Wayland SHM clients + Hyprland IPC + Bloodlang MCP E2E...")
    ppm_path = str(ROOT / "build" / "verify-5clients-simd.ppm")
    data["clients_fb_5_ipc_mcp"] = bench_clients(5, [], dump_ppm=ppm_path, test_ipc_mcp=True)
    data["clients_fb_10"] = bench_clients(10, [])
    data["clients_nofb_5"] = bench_clients(5, ["--no-fb"])
    data["clients_nofb_10"] = bench_clients(10, ["--no-fb"])

    print("[6/7] Real /usr/bin/foot E2E + Jordan's live ~/.config/hypr/hyprland.conf loader...")
    data["real_foot_with_hypr_config"] = bench_real_foot()

    print("[7/7] Saving build/benchmark-results.json...")
    (ROOT / "build" / "benchmark-results.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
