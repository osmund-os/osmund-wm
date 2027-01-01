#!/usr/bin/env python3
"""
osmund-wm Benchmark, Parity & Stress Verification Suite (v0.3)

Measures and verifies:
  1. Binary size (--opt 3, --opt z, MCP) & ldd shared library count vs Hyprland 0.53.3
  2. Cold startup (--no-fb and lazy-FB 1080p AVX2 mode, 10 runs each)
  3. Pure-Blood BSP/dwindle layout microbench (10,000 iters x 5 sizes)
  4. Pure-Blood 4x-unrolled AVX2 SIMD 1080p clear & partial-damage blit microbenches
  5. 5 & 10 real Wayland SHM clients: RSS, PSS, Private Dirty, damage-tracked frame pacing
  6. Full Hyprland IPC parity (--batch, workspaces 1..10 + special, floating, fullscreen,
     2D movefocus/swapwindow, focusHistoryID, binds, layers, mods) + Bloodlang MCP E2E (15 tools)
  7. 20-client rapid open/close churn stress test (leak & stability check)
  8. Real /usr/bin/foot E2E + live ~/.config/hypr/hyprland.conf recursive loader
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


def read_proc_cpu_sec(pid: int) -> float:
    try:
        with open(f"/proc/{pid}/stat", "r", encoding="utf-8") as f:
            txt = f.read()
        # Fields after closing ')' of comm: state(0) ... utime(11) stime(12)
        rparen = txt.rfind(")")
        parts = txt[rparen + 2:].split()
        ticks = int(parts[11]) + int(parts[12])
        hz = os.sysconf(os.sysconf_names["SC_CLK_TCK"])
        return ticks / float(hz)
    except (FileNotFoundError, IndexError, ValueError):
        return 0.0


def bench_idle_cpu(window_s: float = 1.0) -> dict:
    with tempfile.TemporaryDirectory(prefix="owm-idle-") as rdir:
        os.chmod(rdir, 0o700)
        env = os.environ.copy()
        env["XDG_RUNTIME_DIR"] = rdir
        env.pop("WAYLAND_DISPLAY", None)
        proc = subprocess.Popen([str(WM_BIN)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            proc.stdout.readline()
            time.sleep(0.1)
            c0 = read_proc_cpu_sec(proc.pid)
            t0 = time.perf_counter()
            time.sleep(window_s)
            c1 = read_proc_cpu_sec(proc.pid)
            dt = time.perf_counter() - t0
            mem = read_proc_mem(proc.pid)
        finally:
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=3)
        pct = max(0.0, ((c1 - c0) / max(dt, 1e-6)) * 100.0)
        return {
            "window_s": round(dt, 3),
            "cpu_ms": round((c1 - c0) * 1000.0, 2),
            "idle_cpu_pct": round(pct, 3),
            "idle_mem": mem,
        }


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
    try:
        out["open_fds"] = len(os.listdir(f"/proc/{pid}/fd"))
    except OSError:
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


def bench_clients(num_clients: int, extra_args: list[str], dump_ppm: str | None = None, test_parity: bool = False) -> dict:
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
            cpu_t0 = read_proc_cpu_sec(comp.pid)
            wall_t0 = time.perf_counter()

            cenv = env.copy()
            cenv["WAYLAND_DISPLAY"] = sock
            colors = ["FF06132E", "FF0A1E44", "FF0E295A", "FF123470", "FF163F86", "FF1A2A4A", "FF0C1F3D", "FF142D52", "FF1C3B68", "FF091833"]
            for i in range(num_clients):
                cp = subprocess.Popen(
                    [str(CLIENT_BIN), "--wait", "--frames", "12", "--title", f"client-{i+1}", "--color", colors[i % len(colors)]],
                    env=cenv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                clients.append(cp)
            for cp in clients:
                geoms.append(cp.stdout.readline().strip())

            time.sleep(0.30)
            mem_loaded = read_proc_mem(comp.pid)
            active_cpu_pct = round(max(0.0, ((read_proc_cpu_sec(comp.pid) - cpu_t0) / max(time.perf_counter() - wall_t0, 1e-6)) * 100.0), 2)

            if test_parity and ipc_sock:
                clients_j = json.loads(ipc_send(ipc_sock, "j/clients"))
                assert len(clients_j) == num_clients
                assert all("focusHistoryID" in w for w in clients_j)

                # Exercise Hyprland batch, workspaces, floating, fullscreen, directional focus/swap
                batch_reply = ipc_send(
                    ipc_sock,
                    "[[BATCH]]dispatch movefocus l ; dispatch swapwindow r ; dispatch togglefloating ; dispatch togglefloating ; dispatch fullscreen ; dispatch fullscreen ; dispatch movetoworkspace 3 ; dispatch workspace 3 ; dispatch movetoworkspace 1 ; dispatch togglespecialworkspace ; dispatch togglespecialworkspace ; dispatch togglemod smart-gaps ; keyword general:gaps_in 6",
                )
                ws_j = json.loads(ipc_send(ipc_sock, "j/workspaces"))
                aws_j = json.loads(ipc_send(ipc_sock, "j/activeworkspace"))
                ver_j = json.loads(ipc_send(ipc_sock, "j/version"))
                mods_j = json.loads(ipc_send(ipc_sock, "j/mods"))
                tel_j = json.loads(ipc_send(ipc_sock, "j/telemetry"))

                ipc_res = {
                    "clients_count": len(clients_j),
                    "batch_all_ok": all(part.strip() == "ok" for part in batch_reply.split("\n\n\n")),
                    "active_workspace": aws_j,
                    "workspaces_count": len(ws_j),
                    "version": ver_j.get("version"),
                    "unsafe_blocks": ver_j.get("unsafe_blocks"),
                    "mods": mods_j,
                    "telemetry_snapshot": tel_j,
                }

                # Exercise native `osmund-wm mcp` (36 tools: 15 canonical 1:1 + 21 wm_*, 9 resources, <1ms RTT, TakeoverGate)
                if WM_BIN.exists():
                    menv = env.copy()
                    menv["OSMUND_WM_IPC"] = ipc_sock
                    proc = subprocess.Popen(
                        [str(WM_BIN), "mcp"],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        env=menv, text=True, bufsize=1,
                    )
                    def rpc_call(msg: dict) -> dict:
                        proc.stdin.write(json.dumps(msg) + "\n")
                        proc.stdin.flush()
                        line = proc.stdout.readline()
                        return json.loads(line) if line.strip() else {}

                    r_init = rpc_call({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "bench", "version": "1.3"}}})
                    proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
                    proc.stdin.flush()
                    r_tools = rpc_call({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
                    r_res = rpc_call({"jsonrpc": "2.0", "id": 3, "method": "resources/list", "params": {}})
                    tool_names = [t["name"] for t in r_tools.get("result", {}).get("tools", [])]
                    required_1to1 = [
                        "ui_observe", "ui_find", "ui_click", "ui_right_click", "ui_hover",
                        "ui_type", "ui_key", "ui_scroll", "ui_focus", "ui_set_prop",
                        "ui_ipc_call", "ui_set_layout", "ui_stop",
                    ]
                    has_all_1to1 = all(tn in tool_names for tn in required_1to1)

                    # Verify strictly opt-in default-OFF gate BEFORE turning AI MCP on!
                    default_off_txt = ipc_send(ipc_sock, "j/semantic_tree")
                    default_off_ok = "ai_mcp_disabled" in default_off_txt
                    diag_dormant_txt = ipc_send(ipc_sock, "j/ai_diagnostics")
                    diag_dormant_ok = "\"schema_version\":\"1.0.0\"" in diag_dormant_txt
                    # Now explicitly opt in (`dispatch ai_mcp on`) and verify live `osmund-wm mcp`!
                    ipc_send(ipc_sock, "dispatch ai_mcp on")

                    # Measure 50 live `ui_observe` JSON-RPC round-trips over persistent stdio + AF_UNIX IPC (<1ms target!)
                    rtt_us = []
                    obs_body = ""
                    for k in range(50):
                        t0 = time.perf_counter_ns()
                        ro = rpc_call({"jsonrpc": "2.0", "id": 100 + k, "method": "tools/call", "params": {"name": "ui_observe", "arguments": {}}})
                        rtt_us.append((time.perf_counter_ns() - t0) / 1000.0)
                        if k == 0:
                            obs_body = ro.get("result", {}).get("content", [{}])[0].get("text", "")
                    rtt_us.sort()
                    obs_j = json.loads(obs_body) if obs_body.startswith("{") else {}

                    r_find = rpc_call({"jsonrpc": "2.0", "id": 200, "method": "tools/call", "params": {"name": "ui_find", "arguments": {"role": "window"}}})
                    r_click = rpc_call({"jsonrpc": "2.0", "id": 201, "method": "tools/call", "params": {"name": "ui_click", "arguments": {"id": "win:1"}}})
                    r_type = rpc_call({"jsonrpc": "2.0", "id": 202, "method": "tools/call", "params": {"name": "ui_type", "arguments": {"id": "win:1", "text": "hi", "submit": True}}})
                    r_scroll = rpc_call({"jsonrpc": "2.0", "id": 203, "method": "tools/call", "params": {"name": "ui_scroll", "arguments": {"id": "win:1", "delta_y": 15}}})
                    r_diag = rpc_call({"jsonrpc": "2.0", "id": 2031, "method": "tools/call", "params": {"name": "wm_ai_diagnostics", "arguments": {}}})
                    # Verify canonical `ui_stop` halts mutations via TakeoverGate (`hud_stop_clicked`) and `ui_set_prop` resumes!
                    r_stop = rpc_call({"jsonrpc": "2.0", "id": 204, "method": "tools/call", "params": {"name": "ui_stop", "arguments": {}}})
                    r_blocked = rpc_call({"jsonrpc": "2.0", "id": 205, "method": "tools/call", "params": {"name": "ui_set_layout", "arguments": {"layout_id": "macos"}}})
                    r_resume = rpc_call({"jsonrpc": "2.0", "id": 206, "method": "tools/call", "params": {"name": "ui_set_prop", "arguments": {"property": "takeover_resume", "value": "1"}}})
                    r_layout = rpc_call({"jsonrpc": "2.0", "id": 207, "method": "tools/call", "params": {"name": "ui_set_layout", "arguments": {"layout_id": "osmund"}}})
                    r_batch = rpc_call({"jsonrpc": "2.0", "id": 208, "method": "tools/call", "params": {"name": "wm_batch_dispatch", "arguments": {"commands": "dispatch workspace 2 ; dispatch workspace 1"}}})
                    # Turn AI MCP cleanly back OFF when done!
                    ipc_send(ipc_sock, "dispatch ai_mcp off")
                    turned_off_ok = "ai_mcp_disabled" in ipc_send(ipc_sock, "j/semantic_tree")

                    proc.stdin.close()
                    proc.wait(timeout=5)
                    def tool_text(r: dict) -> str:
                        return r.get("result", {}).get("content", [{}])[0].get("text", "")
                    def tool_ok(r: dict) -> bool:
                        return bool(r.get("result")) and not r.get("result", {}).get("isError", False)
                    blk_txt = tool_text(r_blocked)
                    lay_txt = tool_text(r_layout)
                    mcp_res = {
                        "rc": proc.returncode,
                        "native_subcommand": "osmund-wm mcp",
                        "default_off_ok": default_off_ok,
                        "turned_off_ok": turned_off_ok,
                        "ai_diagnostics_ok": diag_dormant_ok and tool_ok(r_diag) and "\"schema_version\":\"1.0.0\"" in tool_text(r_diag),
                        "server": obs_j.get("server"),
                        "schema_version": obs_j.get("schema_version"),
                        "tool_count": len(tool_names),
                        "resource_count": len(r_res.get("result", {}).get("resources", [])),
                        "has_all_1to1_tools": has_all_1to1,
                        "has_hierarchical_root": isinstance(obs_j.get("root"), dict) and isinstance(obs_j.get("root", {}).get("children"), list),
                        "observe_nodes": obs_j.get("node_count", 0),
                        "observe_rtt_p50_us": round(rtt_us[len(rtt_us) // 2], 1),
                        "observe_rtt_p95_us": round(rtt_us[int(len(rtt_us) * 0.95)], 1),
                        "observe_sub_ms": rtt_us[len(rtt_us) // 2] < 1000.0,
                        "find_ok": tool_ok(r_find) and "\"matches\"" in tool_text(r_find),
                        "click_ok": tool_ok(r_click) and "\"ok\":true" in tool_text(r_click),
                        "type_ok": tool_ok(r_type) and "\"ok\":true" in tool_text(r_type),
                        "scroll_ok": tool_ok(r_scroll) and "\"ok\":true" in tool_text(r_scroll),
                        "ui_stop_ok": "\"stopped\":true" in tool_text(r_stop),
                        "takeover_blocked_ok": "\"blocked\":true" in blk_txt and "hud_stop_clicked" in blk_txt,
                        "takeover_resumed_ok": "\"ok\":true" in lay_txt,
                        "windows_ok": obs_j.get("node_count", 0) >= 3,
                        "active_ws_ok": obs_j.get("active_workspace") == 1,
                        "batch_ok": tool_ok(r_batch) and "ok" in tool_text(r_batch),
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
            "active_cpu_pct": active_cpu_pct,
            "mapped_clients": len([g for g in geoms if g.startswith("CLIENT_MAPPED")]),
            "sample_geoms": geoms[:5],
            "telemetry": stats,
            "ipc_verified": ipc_res if ipc_res else None,
            "mcp_verified": mcp_res if mcp_res else None,
        }


def bench_churn_stress(rounds: int = 20) -> dict:
    """Rapidly open and close 20 real Wayland SHM clients to verify zero FD/SHM/memory leaks."""
    with tempfile.TemporaryDirectory(prefix="owm-churn-") as rdir:
        os.chmod(rdir, 0o700)
        env = os.environ.copy()
        env["XDG_RUNTIME_DIR"] = rdir
        env.pop("WAYLAND_DISPLAY", None)
        comp = subprocess.Popen([str(WM_BIN), "--no-fb", "--stats-json"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            ready = comp.stdout.readline().strip()
            sock = re.search(r"socket=(\S+)", ready).group(1)
            time.sleep(0.05)
            before = read_proc_mem(comp.pid)
            cenv = env.copy()
            cenv["WAYLAND_DISPLAY"] = sock
            for i in range(rounds):
                cp = subprocess.Popen([str(CLIENT_BIN), "--frames", "2", "--title", f"churn-{i}"], env=cenv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                cp.wait(timeout=5)
                assert cp.returncode == 0
            time.sleep(0.1)
            after = read_proc_mem(comp.pid)
        finally:
            comp.send_signal(signal.SIGTERM)
            cout, _ = comp.communicate(timeout=5)
        return {
            "rounds": rounds,
            "fds_before": before.get("open_fds"),
            "fds_after": after.get("open_fds"),
            "fd_leak": (after.get("open_fds", 0) - before.get("open_fds", 0)) > 0,
            "priv_dirty_before_mb": before.get("private_dirty_mb"),
            "priv_dirty_after_mb": after.get("private_dirty_mb"),
            "priv_dirty_delta_kb": round((after.get("private_dirty_mb", 0) - before.get("private_dirty_mb", 0)) * 1024, 1),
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


def bench_real_hyprland_ecosystem() -> dict:
    """Tests real system Linux Wayland/Hyprland tools against isolated osmund-wm."""
    out = {}
    with tempfile.TemporaryDirectory(prefix="osw_eco_") as rt:
        env = os.environ.copy()
        env["XDG_RUNTIME_DIR"] = rt
        env.pop("WAYLAND_DISPLAY", None)
        env.pop("HYPRLAND_INSTANCE_SIGNATURE", None)
        hypr_cfg = Path.home() / ".config" / "hypr" / "hyprland.conf"
        cmd = [str(WM_BIN), "--socket", "wayland-0"]
        if hypr_cfg.exists():
            cmd.extend(["--config", str(hypr_cfg)])
        comp = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            ready = comp.stdout.readline().strip()
            sock = re.search(r"socket=(\S+)", ready).group(1)
            sig = re.search(r"sig=(\S+)", ready).group(1)
            env["WAYLAND_DISPLAY"] = sock
            env["HYPRLAND_INSTANCE_SIGNATURE"] = sig

            # Subscribe to .socket2.sock
            s2_path = Path(rt) / "hypr" / sig / ".socket2.sock"
            s2 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s2.connect(str(s2_path))
            s2.setblocking(False)

            # 1. Real /usr/bin/hyprctl
            hyprctl = shutil.which("hyprctl")
            if hyprctl:
                r_ver = subprocess.run([hyprctl, "-j", "version"], env=env, capture_output=True, text=True, timeout=3)
                r_mon = subprocess.run([hyprctl, "-j", "monitors"], env=env, capture_output=True, text=True, timeout=3)
                r_sw1 = subprocess.run([hyprctl, "keyword", "general:layout", "master"], env=env, capture_output=True, text=True, timeout=3)
                r_opt = subprocess.run([hyprctl, "getoption", "general:layout"], env=env, capture_output=True, text=True, timeout=3)
                r_sw2 = subprocess.run([hyprctl, "keyword", "general:layout", "dwindle"], env=env, capture_output=True, text=True, timeout=3)
                r_sp1 = subprocess.run([hyprctl, "dispatch", "togglespecialworkspace", "dropdown"], env=env, capture_output=True, text=True, timeout=3)
                r_sp2 = subprocess.run([hyprctl, "dispatch", "togglespecialworkspace", "dropdown"], env=env, capture_output=True, text=True, timeout=3)
                out["hyprctl"] = {
                    "ok": (
                        r_ver.returncode == 0 and r_mon.returncode == 0
                        and r_sw1.returncode == 0 and "master" in r_opt.stdout
                        and r_sw2.returncode == 0 and r_sp1.returncode == 0 and r_sp2.returncode == 0
                    ),
                    "version": json.loads(r_ver.stdout).get("version") if r_ver.returncode == 0 else None,
                    "protocols": json.loads(r_ver.stdout).get("protocols") if r_ver.returncode == 0 else 0,
                }

            # 2. Real /usr/bin/grim PNG screenshot via zwlr_screencopy_manager_v1
            grim = shutil.which("grim")
            if grim:
                png_path = Path(rt) / "shot.png"
                rg = subprocess.run([grim, str(png_path)], env=env, capture_output=True, text=True, timeout=5)
                valid_png = png_path.exists() and png_path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
                out["grim_screencopy"] = {
                    "ok": rg.returncode == 0 and valid_png,
                    "rc": rg.returncode,
                    "png_bytes": png_path.stat().st_size if png_path.exists() else 0,
                    "stderr": rg.stderr.strip(),
                }

            # 3. Real /usr/bin/wl-copy + /usr/bin/wl-paste clipboard round-trip
            wl_copy = shutil.which("wl-copy")
            wl_paste = shutil.which("wl-paste")
            if wl_copy and wl_paste:
                payload = "OSmund-Bloodlang-Clipboard-v1.0"
                cp = subprocess.Popen([wl_copy, payload], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(0.25)
                rp = subprocess.run([wl_paste, "--no-newline"], env=env, capture_output=True, text=True, timeout=3)
                cp.terminate()
                try:
                    cp.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    cp.kill()
                out["clipboard_wl_copy_paste"] = {
                    "ok": rp.returncode == 0 and rp.stdout == payload,
                    "received": rp.stdout,
                }

            # 4. Real /usr/bin/fuzzel (zwlr_layer_shell_v1 overlay)
            fuzzel = shutil.which("fuzzel")
            if fuzzel and hyprctl:
                fz = subprocess.Popen([fuzzel, "--dmenu"], env=env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                fz.stdin.write(b"OSmund\nHyprland\nBloodlang\n")
                fz.stdin.flush()
                time.sleep(0.35)
                rl = subprocess.run([hyprctl, "-j", "layers"], env=env, capture_output=True, text=True, timeout=3)
                layers_json = json.loads(rl.stdout) if rl.returncode == 0 else {}
                fz.terminate()
                try:
                    fz.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    fz.kill()
                total_layers = 0
                if isinstance(layers_json, dict):
                    for mon_entry in layers_json.values():
                        if isinstance(mon_entry, dict) and isinstance(mon_entry.get("levels"), dict):
                            for lvl_list in mon_entry["levels"].values():
                                if isinstance(lvl_list, list):
                                    total_layers += len(lvl_list)
                out["fuzzel_layer_shell"] = {
                    "ok": isinstance(layers_json, dict) and total_layers >= 1,
                    "layer_count": total_layers,
                    "layers": layers_json,
                }

            # Ensure special workspace events fire even when system hyprctl is absent (CI runners)
            ipc_sock_eco = re.search(r"ipc=(\S*)", ready).group(1)
            if not hyprctl and ipc_sock_eco:
                ipc_send(ipc_sock_eco, "dispatch togglespecialworkspace dropdown")
                ipc_send(ipc_sock_eco, "dispatch togglespecialworkspace dropdown")

            # 5. Pure Bloodlang nested osmund-wm --backend wayland inside parent osmund-wm
            with tempfile.TemporaryDirectory(prefix="osw_nested_") as crt:
                cenv = env.copy()
                cenv["XDG_RUNTIME_DIR"] = crt
                cenv["WAYLAND_DISPLAY"] = str(Path(rt) / sock)
                nested = subprocess.Popen(
                    [str(WM_BIN), "--backend", "wayland", "--width", "640", "--height", "480", "--socket", "wayland-nested"],
                    env=cenv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                nready = nested.stdout.readline().strip()
                parent_clients = []
                deadline = time.perf_counter() + 1.5
                while time.perf_counter() < deadline:
                    time.sleep(0.05)
                    if ipc_sock_eco:
                        parent_clients = json.loads(ipc_send(ipc_sock_eco, "j/clients"))
                        if any(c.get("class") == "osmund-wm" for c in parent_clients):
                            break
                nested.terminate()
                try:
                    nested.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    nested.kill()
                out["nested_wayland_backend"] = {
                    "ok": "NestedWayland" in nready and any(c.get("class") == "osmund-wm" for c in parent_clients),
                    "nested_ready": nready,
                }

            # 6b. Headless virtual-output snapshot, BGRA readback, hitbox, & modular 1:1 layout packages
            if ipc_sock_eco:
                # The nested window from step 5 has exited, but the compositor may not have handled its disconnect yet.
                # Let it go first, or the snapshot and the readback capture different frames.
                deadline = time.perf_counter() + 2.0
                while json.loads(ipc_send(ipc_sock_eco, "j/clients")) and time.perf_counter() < deadline:
                    time.sleep(0.02)
                snap_j = json.loads(ipc_send(ipc_sock_eco, "j/snapshot"))
                rb_j = json.loads(ipc_send(ipc_sock_eco, "j/readback"))
                hb_j = json.loads(ipc_send(ipc_sock_eco, "j/hitbox 100 100"))

                # Hot-switch: osmund-layout-windows -> osmund-layout-macos -> omarchy -> reload_layout clean reset
                ipc_send(ipc_sock_eco, "dispatch layoutpreset osmund-layout-windows")
                lp_win = json.loads(ipc_send(ipc_sock_eco, "j/layoutpreset"))
                mon_win = json.loads(ipc_send(ipc_sock_eco, "j/monitors"))
                opt_pkg_win = json.loads(ipc_send(ipc_sock_eco, "j/getoption general:layout_package"))
                opt_sty_win = json.loads(ipc_send(ipc_sock_eco, "j/getoption general:titlebar_buttons_style"))
                opt_bb_win = json.loads(ipc_send(ipc_sock_eco, "j/getoption general:layout_bar_bottom"))

                ipc_send(ipc_sock_eco, "dispatch layoutpreset osmund-layout-macos")
                lp_mac = json.loads(ipc_send(ipc_sock_eco, "j/layoutpreset"))
                mon_mac = json.loads(ipc_send(ipc_sock_eco, "j/monitors"))
                opt_bt_mac = json.loads(ipc_send(ipc_sock_eco, "j/getoption general:layout_bar_top"))

                ipc_send(ipc_sock_eco, "dispatch layoutpreset omarchy")
                lp_om = json.loads(ipc_send(ipc_sock_eco, "j/layoutpreset"))
                mon_om = json.loads(ipc_send(ipc_sock_eco, "j/monitors"))

                # Isolated on-disk layout.json install -> switch -> uninstall (delete) -> reload_layout clean reset
                with tempfile.TemporaryDirectory(prefix="osw_lpkg_") as lrt:
                    os.chmod(lrt, 0o700)
                    fake_home = Path(lrt) / "home"
                    lay_file = fake_home / ".config" / "osmund" / "current" / "layout.json"
                    lay_file.parent.mkdir(parents=True, exist_ok=True)
                    lenv = env.copy()
                    lenv["XDG_RUNTIME_DIR"] = lrt
                    lenv["HOME"] = str(fake_home)
                    lenv.pop("WAYLAND_DISPLAY", None)
                    lenv.pop("HYPRLAND_INSTANCE_SIGNATURE", None)
                    lcomp = subprocess.Popen(
                        [str(WM_BIN), "--no-fb"],
                        env=lenv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                    )
                    try:
                        lready = lcomp.stdout.readline().strip()
                        lsock = re.search(r"ipc=(\S*)", lready).group(1)
                        lay_file.write_text('{"package":"osmund-layout-macos"}\n', encoding="utf-8")
                        ipc_send(lsock, "reload_layout")
                        lp_disk_mac = json.loads(ipc_send(lsock, "j/layoutpreset"))
                        lay_file.unlink()
                        ipc_send(lsock, "reload_layout")
                        lp_disk_rst = json.loads(ipc_send(lsock, "j/layoutpreset"))
                    finally:
                        lcomp.send_signal(signal.SIGTERM)
                        lcomp.wait(timeout=3)

                # Also exercise live `reload_layout` on primary eco compositor
                ipc_send(ipc_sock_eco, "reload_layout")
                lp_rst = json.loads(ipc_send(ipc_sock_eco, "j/layoutpreset"))
                mon_rst = json.loads(ipc_send(ipc_sock_eco, "j/monitors"))
                if (Path.home() / ".config" / "osmund" / "current" / "layout.json").exists():
                    ipc_send(ipc_sock_eco, "dispatch layoutpreset none")
                    lp_rst = json.loads(ipc_send(ipc_sock_eco, "j/layoutpreset"))
                    mon_rst = json.loads(ipc_send(ipc_sock_eco, "j/monitors"))

                # Test live <1ms Display Safe Area / Broken Screen Dead-Zone Masking reload!
                t_sa0 = time.perf_counter_ns()
                ipc_send(ipc_sock_eco, "dispatch safearea HEADLESS-1 20 60 10 80")
                sa_j = json.loads(ipc_send(ipc_sock_eco, "j/safeareas"))
                ipc_send(ipc_sock_eco, "dispatch safearea_clear HEADLESS-1")
                sa_rtt_us = (time.perf_counter_ns() - t_sa0) / 1000.0
                out["headless_snapshot_and_presets"] = {
                    "ok": (
                        snap_j.get("frame_hash", 0) != 0
                        and rb_j.get("frame_hash") == snap_j.get("frame_hash")
                        and snap_j.get("blur_allocated_bytes") == 0
                        and "hit" in hb_j
                        and lp_win.get("id") == "windows-11"
                        and lp_win.get("package_id") == "osmund-layout-windows"
                        and lp_win.get("wm_mode") == "freedom"
                        and lp_win.get("aero_snap") is True
                        and lp_win.get("titlebar_buttons_style") == "right-icons"
                        and lp_win.get("titlebar_buttons_side") == "right"
                        and lp_win.get("bar_top") == 0
                        and lp_win.get("bar_bottom") == 48
                        and lp_win.get("dock_floating") is False
                        and mon_win[0]["reserved"] == [0, 0, 0, 48]
                        and opt_pkg_win.get("str") == "osmund-layout-windows"
                        and opt_sty_win.get("str") == "right-icons"
                        and opt_bb_win.get("int") == 48
                        and lp_mac.get("id") == "macos"
                        and lp_mac.get("package_id") == "osmund-layout-macos"
                        and lp_mac.get("wm_mode") == "freedom"
                        and lp_mac.get("titlebar_buttons_style") == "left-dots"
                        and lp_mac.get("titlebar_buttons_side") == "left"
                        and lp_mac.get("bar_top") == 26
                        and lp_mac.get("bar_bottom") == 0
                        and lp_mac.get("dock_floating") is True
                        and lp_mac.get("dock_height") == 64
                        and lp_mac.get("dock_margin") == 8
                        and lp_mac.get("rounding") == 12
                        and mon_mac[0]["reserved"] == [0, 26, 0, 0]
                        and opt_bt_mac.get("int") == 26
                        and lp_om.get("id") == "omarchy"
                        and lp_om.get("package_id") == ""
                        and lp_om.get("wm_mode") == "dwindle"
                        and lp_om.get("aero_snap") is False
                        and lp_om.get("titlebar_buttons_style") == "none"
                        and lp_om.get("titlebar_buttons_side") == "none"
                        and lp_om.get("bar_top") == 0
                        and lp_om.get("bar_bottom") == 0
                        and lp_om.get("dock_floating") is False
                        and mon_om[0]["reserved"] == [0, 0, 0, 0]
                        and lp_disk_mac.get("package_id") == "osmund-layout-macos"
                        and lp_disk_mac.get("bar_top") == 26
                        and lp_disk_rst.get("id") == "osmund"
                        and lp_disk_rst.get("package_id") == ""
                        and lp_disk_rst.get("wm_mode") == "dwindle"
                        and lp_disk_rst.get("bar_top") == 0
                        and lp_disk_rst.get("bar_bottom") == 0
                        and lp_disk_rst.get("dock_floating") is False
                        and lp_rst.get("id") == "osmund"
                        and lp_rst.get("package_id") == ""
                        and lp_rst.get("wm_mode") == "dwindle"
                        and lp_rst.get("titlebar_buttons_style") == "right-icons"
                        and lp_rst.get("bar_top") == 0
                        and lp_rst.get("bar_bottom") == 0
                        and lp_rst.get("dock_floating") is False
                        and mon_rst[0]["reserved"] == [0, 0, 0, 0]
                        and len(sa_j.get("monitors", [])) == 1
                        and sa_j["monitors"][0]["goodPart"] == {"x": 10, "y": 20, "width": sa_j["monitors"][0]["panel"]["width"] - 90, "height": sa_j["monitors"][0]["panel"]["height"] - 80}
                    ),
                    "frame_hash": snap_j.get("frame_hash"),
                    "blur_allocated_bytes": snap_j.get("blur_allocated_bytes"),
                    "win11_package": lp_win.get("package_id"),
                    "win11_bar_bottom": lp_win.get("bar_bottom"),
                    "macos_package": lp_mac.get("package_id"),
                    "macos_buttons_style": lp_mac.get("titlebar_buttons_style"),
                    "macos_dock_floating": lp_mac.get("dock_floating"),
                    "omarchy_buttons_style": lp_om.get("titlebar_buttons_style"),
                    "reload_reset_id": lp_rst.get("id"),
                    "reload_reset_package": lp_rst.get("package_id"),
                    "safe_area_ipc_us": round(sa_rtt_us, 1),
                }

            # 6c. Milestones 13-18 live E2E: plugins, XKB switch, outputs, renameworkspace, dpms, gamma, xwayland, cursorpos, v2 socket2 events
            if ipc_sock_eco:
                ver_m18 = json.loads(ipc_send(ipc_sock_eco, "j/version"))
                xw_m18 = json.loads(ipc_send(ipc_sock_eco, "j/xwayland"))
                r_pl1 = ipc_send(ipc_sock_eco, "plugin load hy3")
                r_pl2 = ipc_send(ipc_sock_eco, "plugin load hyprbars")
                r_pl3 = ipc_send(ipc_sock_eco, "plugin load hyprexpo")
                plugins_loaded = json.loads(ipc_send(ipc_sock_eco, "j/plugins"))
                decos_m18 = json.loads(ipc_send(ipc_sock_eco, "j/decorations"))
                r_ov = ipc_send(ipc_sock_eco, "dispatch overview on")
                r_plu = ipc_send(ipc_sock_eco, "plugin unload hyprexpo")
                plugins_after = json.loads(ipc_send(ipc_sock_eco, "j/plugins"))
                r_kb_cfg = ipc_send(ipc_sock_eco, "keyword input:kb_layout us,gb,de")
                r_kb_sw1 = ipc_send(ipc_sock_eco, "switchxkblayout all next")
                dev_m18 = json.loads(ipc_send(ipc_sock_eco, "j/devices"))
                r_ren = ipc_send(ipc_sock_eco, "dispatch renameworkspace 1 code")
                aws_ren = json.loads(ipc_send(ipc_sock_eco, "j/activeworkspace"))
                r_mc = ipc_send(ipc_sock_eco, "dispatch movecursor 420 210")
                cpos_m18 = json.loads(ipc_send(ipc_sock_eco, "j/cursorpos"))
                r_oc = ipc_send(ipc_sock_eco, "output create DP-9, 2560x1440@144, auto, 1.5")
                mons_added = json.loads(ipc_send(ipc_sock_eco, "j/monitors"))
                r_or = ipc_send(ipc_sock_eco, "output remove DP-9")
                mons_removed = json.loads(ipc_send(ipc_sock_eco, "j/monitors"))
                r_gm = ipc_send(ipc_sock_eco, "dispatch gamma 3800")
                r_dp1 = ipc_send(ipc_sock_eco, "dispatch dpms off")
                r_dp2 = ipc_send(ipc_sock_eco, "dispatch dpms on")
                sysinfo_m18 = ipc_send(ipc_sock_eco, "systeminfo")
                inst_m18 = json.loads(ipc_send(ipc_sock_eco, "j/instances"))
                r_nt = ipc_send(ipc_sock_eco, "notify 1 2000 rgb(c8102e) test")
                r_dn = ipc_send(ipc_sock_eco, "dismissnotify")
                r_se = ipc_send(ipc_sock_eco, "seterror disable")
                rlog_m18 = ipc_send(ipc_sock_eco, "rollinglog")
                lays_m20 = json.loads(ipc_send(ipc_sock_eco, "j/layouts"))
                cerr_m20 = json.loads(ipc_send(ipc_sock_eco, "j/configerrors"))
                lck_m20 = json.loads(ipc_send(ipc_sock_eco, "j/locked"))
                desc_m20 = json.loads(ipc_send(ipc_sock_eco, "j/descriptions"))
                out["milestones_13_to_20_live"] = {
                    "ok": (
                        ver_m18.get("protocols", 0) >= 63
                        and ver_m18.get("abiHash") == "osmund-bloodlang-v2"
                        and lays_m20 == ["dwindle", "master", "freedom", "morphglass"]
                        and cerr_m20 == []
                        and lck_m20 == {"locked": False}
                        and isinstance(desc_m20, list) and len(desc_m20) >= 10
                        and xw_m18.get("state") == "dormant"
                        and r_pl1 == "ok" and r_pl2 == "ok" and r_pl3 == "ok" and r_ov == "ok" and r_plu == "ok"
                        and len(plugins_loaded) == 3 and len(plugins_after) == 2
                        and any(d.get("name") == "hyprbars" for d in decos_m18)
                        and r_kb_cfg == "ok" and r_kb_sw1 == "ok"
                        and dev_m18.get("keyboards", [{}])[0].get("active_keymap") == "gb"
                        and dev_m18.get("tablets") == []
                        and r_ren == "ok" and aws_ren.get("name") == "code"
                        and r_mc == "ok" and cpos_m18 == {"x": 420, "y": 210}
                        and r_oc == "ok" and len(mons_added) == 2 and mons_added[1].get("name") == "DP-9"
                        and r_or == "ok" and len(mons_removed) == 1
                        and r_gm == "ok" and r_dp1 == "ok" and r_dp2 == "ok"
                        and "osmund-wm 2." in sysinfo_m18 and "3800K" in sysinfo_m18
                        and len(inst_m18) == 1 and inst_m18[0].get("wl_socket") == sock and inst_m18[0].get("pid", 0) > 0
                        and r_nt == "ok" and r_dn == "ok" and r_se == "ok"
                        and " ready" in rlog_m18
                    ),
                    "protocols": ver_m18.get("protocols"),
                    "xwayland_state": xw_m18.get("state"),
                    "plugins_loaded": len(plugins_loaded),
                    "active_keymap": dev_m18.get("keyboards", [{}])[0].get("active_keymap"),
                    "cursorpos": cpos_m18,
                }

            # 6. Socket2 event stream check
            ev_lines = []
            try:
                ev_lines = s2.recv(16384).decode("utf-8", "replace").strip().splitlines()
            except BlockingIOError:
                pass
            s2.close()
            out["socket2_events"] = {
                "ok": (
                    len(ev_lines) >= 2
                    and any("activespecial>>" in e for e in ev_lines)
                    and any("activelayout>>" in e for e in ev_lines)
                    and any("renameworkspace>>" in e for e in ev_lines)
                    and any("monitoraddedv2>>" in e for e in ev_lines)
                    and any("monitorremoved>>" in e for e in ev_lines)
                ),
                "count": len(ev_lines),
                "sample": ev_lines[:10],
            }
        finally:
            comp.send_signal(signal.SIGTERM)
            comp.communicate(timeout=5)
    return out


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
    print("[1/9] Binary sizes & shared library dependencies...")
    data = {
        "osmund_wm_opt3": measure_binary(WM_BIN),
        "osmund_wm_optz": measure_binary(WM_OPTZ_BIN),
        "osmund_wm_mcp": measure_binary(MCP_BIN),
        "live_hyprland": inspect_live_hyprland(),
    }

    print("[2/10] Idle CPU (1.0s VFR sleep) & Cold startup (10 runs each)...")
    data["idle_cpu"] = bench_idle_cpu(1.0)
    data["startup_nofb"] = bench_cold_startup(["--no-fb"], runs=10)
    data["startup_fb"] = bench_cold_startup([], runs=10)

    print("[3/9] Pure-Blood BSP/Dwindle layout microbench (10,000 iters)...")
    data["layout_microbench"] = json.loads(subprocess.run([str(WM_BIN), "--bench-layout", "10000"], capture_output=True, text=True, check=True).stdout)

    print("[4/9] Pure-Blood 4x-unrolled AVX2 SIMD clear, partial-damage blit & Dual-Kawase blur microbenches...")
    data["simd_microbench"] = json.loads(subprocess.run([str(WM_BIN), "--bench-simd", "500"], capture_output=True, text=True, check=True).stdout)
    data["damage_microbench"] = json.loads(subprocess.run([str(WM_BIN), "--bench-damage", "1000"], capture_output=True, text=True, check=True).stdout)
    data["blur_microbench"] = json.loads(subprocess.run([str(WM_BIN), "--bench-blur", "100"], capture_output=True, text=True, check=True).stdout)
    data["mcp_microbench"] = json.loads(subprocess.run([str(WM_BIN), "--bench-mcp", "2000"], capture_output=True, text=True, check=True).stdout)

    print("[5/9] 5 & 10 real Wayland SHM clients + Hyprland parity IPC + Bloodlang MCP E2E...")
    ppm_path = str(ROOT / "build" / "verify-5clients-simd.ppm")
    data["clients_fb_5_parity_mcp"] = bench_clients(5, [], dump_ppm=ppm_path, test_parity=True)
    data["clients_fb_10"] = bench_clients(10, [])
    data["clients_nofb_5"] = bench_clients(5, ["--no-fb"])
    data["clients_nofb_10"] = bench_clients(10, ["--no-fb"])

    print("[6/9] 20-client rapid open/close churn stress test (FD & memory leak check)...")
    data["churn_stress_20"] = bench_churn_stress(20)

    print("[7/9] Real /usr/bin/foot E2E + live ~/.config/hypr/hyprland.conf loader...")
    data["real_foot_with_hypr_config"] = bench_real_foot()

    print("[8/9] Real Linux Wayland/Hyprland ecosystem E2E (hyprctl, grim, wl-copy/paste, fuzzel, nested WM)...")
    data["real_ecosystem_e2e"] = bench_real_hyprland_ecosystem()

    print("[9/9] Saving build/benchmark-results.json...")
    (ROOT / "build" / "benchmark-results.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
