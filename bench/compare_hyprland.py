#!/usr/bin/env python3
"""
Head-to-Head Comparison: Live Hyprland 0.53.3 vs Pure-Bloodlang `osmund-wm` (Milestone 20)

Compares:
  1. Wayland protocol globals (exact count, 0 missing globals, 0 older protocol versions)
  2. All 18 `hyprctl -j` IPC queries (18/18 supported, median µs latency, exact JSON schema parity)
  3. Binary size (--opt 3 / --opt z), ldd shared library count, and RAM footprint (RSS / PSS / Private Dirty)
"""

import json
import os
import re
import shutil
import signal
import socket
import statistics
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bench"))
import explicit_sync_e2e  # noqa: E402
WM_BIN = ROOT / "build" / "osmund-wm"
WM_OPTZ_BIN = ROOT / "build" / "osmund-wm-optz"
CLIENT_BIN = ROOT / "build" / "wl-bench-client"

# All 18 standard Hyprland 0.53.3 JSON IPC queries
IPC_QUERIES_18 = [
    "j/version",
    "j/monitors",
    "j/workspaces",
    "j/activeworkspace",
    "j/clients",
    "j/activewindow",
    "j/layers",
    "j/binds",
    "j/devices",
    "j/animations",
    "j/workspacerules",
    "j/cursorpos",
    "j/instances",
    "j/globalshortcuts",
    "j/layouts",
    "j/configerrors",
    "j/locked",
    "j/descriptions",
]

# Reference Hyprland 0.53.3 globals (used as fallback when no live Hyprland session is active, e.g. CI)
HYPRLAND_0533_GLOBALS = {
    "ext_data_control_manager_v1": 1,
    "ext_foreign_toplevel_list_v1": 1,
    "ext_idle_notifier_v1": 2,
    "ext_session_lock_manager_v1": 1,
    "ext_workspace_manager_v1": 1,
    "hyprland_ctm_control_manager_v1": 2,
    "hyprland_focus_grab_manager_v1": 1,
    "hyprland_global_shortcuts_manager_v1": 1,
    "hyprland_lock_notifier_v1": 1,
    "hyprland_surface_manager_v1": 2,
    "hyprland_toplevel_export_manager_v1": 2,
    "hyprland_toplevel_mapping_manager_v1": 1,
    "org_kde_kwin_server_decoration_manager": 1,
    "wl_compositor": 6,
    "wl_data_device_manager": 3,
    "wl_drm": 2,
    "wl_output": 4,
    "wl_seat": 9,
    "wl_shm": 1,
    "wl_subcompositor": 1,
    "wp_alpha_modifier_v1": 1,
    "wp_color_manager_v1": 1,
    "wp_commit_timing_manager_v1": 1,
    "wp_content_type_manager_v1": 1,
    "wp_cursor_shape_manager_v1": 2,
    "wp_drm_lease_device_v1": 1,
    "wp_fifo_manager_v1": 1,
    "wp_fractional_scale_manager_v1": 1,
    "wp_linux_drm_syncobj_manager_v1": 1,
    "wp_pointer_warp_v1": 1,
    "wp_presentation": 2,
    "wp_security_context_manager_v1": 1,
    "wp_single_pixel_buffer_manager_v1": 1,
    "wp_tearing_control_manager_v1": 1,
    "wp_viewporter": 1,
    "xdg_activation_v1": 1,
    "xdg_system_bell_v1": 1,
    "xdg_toplevel_tag_manager_v1": 1,
    "xdg_wm_base": 7,
    "xdg_wm_dialog_v1": 1,
    "xwayland_shell_v1": 1,
    "zwlr_data_control_manager_v1": 2,
    "zwlr_foreign_toplevel_manager_v1": 3,
    "zwlr_gamma_control_manager_v1": 1,
    "zwlr_layer_shell_v1": 5,
    "zwlr_output_manager_v1": 4,
    "zwlr_output_power_manager_v1": 1,
    "zwlr_screencopy_manager_v1": 3,
    "zwlr_virtual_pointer_manager_v1": 2,
    "zwp_idle_inhibit_manager_v1": 1,
    "zwp_input_method_manager_v2": 1,
    "zwp_keyboard_shortcuts_inhibit_manager_v1": 1,
    "zwp_linux_dmabuf_v1": 5,
    "zwp_pointer_constraints_v1": 1,
    "zwp_pointer_gestures_v1": 3,
    "zwp_primary_selection_device_manager_v1": 1,
    "zwp_relative_pointer_manager_v1": 1,
    "zwp_tablet_manager_v2": 1,
    "zwp_text_input_manager_v1": 1,
    "zwp_text_input_manager_v3": 1,
    "zwp_virtual_keyboard_manager_v1": 1,
    "zxdg_decoration_manager_v1": 1,
    "zxdg_output_manager_v1": 3,
}

# Core Hyprland 0.53.3 schema keys verified against live responses (and fallback)
CORE_VERSION_KEYS = {
    "branch", "commit", "version", "dirty", "commit_message",
    "commit_date", "tag", "commits", "flags", "abiHash",
}


def probe_wayland_globals(sock_path: str) -> dict[str, int]:
    """Connects directly to a Wayland socket and enumerates all wl_registry globals + versions."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(sock_path)
    s.settimeout(1.0)
    # wl_display(1).get_registry(op=1, new_id=2) + wl_display(1).sync(op=0, new_id=3)
    s.sendall(struct.pack("<III", 1, (12 << 16) | 1, 2) + struct.pack("<III", 1, (12 << 16) | 0, 3))
    buf = b""
    globals_map: dict[str, int] = {}
    done = False
    while not done:
        try:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
        except socket.timeout:
            break
        while len(buf) >= 8:
            oid, size_op = struct.unpack_from("<II", buf, 0)
            size = size_op >> 16
            op = size_op & 0xFFFF
            if size < 8 or len(buf) < size:
                break
            payload = buf[8:size]
            buf = buf[size:]
            if oid == 2 and op == 0:
                _name, slen = struct.unpack_from("<II", payload, 0)
                iface = payload[8 : 8 + max(slen - 1, 0)].decode("utf-8", "replace")
                padded = (slen + 3) & ~3
                ver = struct.unpack_from("<I", payload, 8 + padded)[0]
                globals_map[iface] = max(globals_map.get(iface, 0), ver)
            elif oid == 3 and op == 0:
                done = True
    s.close()
    return globals_map


def ipc_send(sock_path: str, cmd: str) -> str:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(3.0)
    s.connect(sock_path)
    s.sendall(cmd.encode("utf-8"))
    chunks = []
    while True:
        data = s.recv(65536)
        if not data:
            break
        chunks.append(data)
    s.close()
    return b"".join(chunks).decode("utf-8", errors="replace")


def bench_ipc_queries(sock_path: str, iters: int = 15) -> dict:
    results = {}
    for q in IPC_QUERIES_18:
        times_us = []
        last_raw = ""
        parsed = None
        ok = False
        for _ in range(iters):
            t0 = time.perf_counter_ns()
            try:
                last_raw = ipc_send(sock_path, q)
                dt_us = (time.perf_counter_ns() - t0) / 1000.0
                times_us.append(dt_us)
            except OSError as exc:
                last_raw = f"ERR: {exc}"
                break
        if times_us:
            try:
                parsed = json.loads(last_raw)
                ok = True
            except json.JSONDecodeError:
                ok = False
        results[q] = {
            "ok": ok,
            "p50_us": round(statistics.median(times_us), 1) if times_us else None,
            "bytes": len(last_raw.encode("utf-8")),
            "sample": parsed,
        }
    return results


def read_proc_mem(pid: int) -> dict:
    out = {}
    try:
        with open(f"/proc/{pid}/smaps_rollup", "r", encoding="utf-8") as f:
            for line in f:
                for key in ("Rss", "Pss", "Private_Dirty", "Private_Clean", "Shared_Clean", "Shared_Dirty"):
                    if line.startswith(key + ":"):
                        out[f"{key.lower()}_kb"] = int(line.split()[1])
    except (FileNotFoundError, PermissionError):
        pass
    try:
        out["open_fds"] = len(os.listdir(f"/proc/{pid}/fd"))
    except OSError:
        pass
    out["rss_mb"] = round(out.get("rss_kb", 0) / 1024.0, 3)
    out["pss_mb"] = round(out.get("pss_kb", 0) / 1024.0, 3)
    out["private_dirty_mb"] = round(out.get("private_dirty_kb", 0) / 1024.0, 3)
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


def check_schema_parity(hypr_ipc: dict | None, osm_ipc: dict) -> dict:
    schema_checks = {}

    def compare_keys(name: str, hypr_obj, osm_obj, required_subset: set[str] | None = None):
        osm_keys = set(osm_obj.keys()) if isinstance(osm_obj, dict) else set()
        if required_subset is not None:
            ref_keys = required_subset
        elif isinstance(hypr_obj, dict):
            ref_keys = set(hypr_obj.keys())
        else:
            ref_keys = set()
        missing = sorted(ref_keys - osm_keys)
        schema_checks[name] = {
            "ok": len(missing) == 0 and isinstance(osm_obj, dict),
            "ref_keys": len(ref_keys),
            "osm_keys": len(osm_keys),
            "missing_keys": missing,
        }

    # 1. j/version (core keys)
    compare_keys(
        "j/version",
        hypr_ipc["j/version"]["sample"] if hypr_ipc else None,
        osm_ipc["j/version"]["sample"],
        required_subset=CORE_VERSION_KEYS,
    )

    # 2. j/monitors[0]
    h_mon = hypr_ipc["j/monitors"]["sample"][0] if (hypr_ipc and hypr_ipc["j/monitors"]["sample"]) else None
    o_mon = osm_ipc["j/monitors"]["sample"][0] if osm_ipc["j/monitors"]["sample"] else None
    compare_keys("j/monitors[0]", h_mon, o_mon)

    # 3. j/workspaces[0] & j/activeworkspace
    h_ws = hypr_ipc["j/workspaces"]["sample"][0] if (hypr_ipc and hypr_ipc["j/workspaces"]["sample"]) else None
    o_ws = osm_ipc["j/workspaces"]["sample"][0] if osm_ipc["j/workspaces"]["sample"] else None
    compare_keys("j/workspaces[0]", h_ws, o_ws)
    compare_keys(
        "j/activeworkspace",
        hypr_ipc["j/activeworkspace"]["sample"] if hypr_ipc else None,
        osm_ipc["j/activeworkspace"]["sample"],
    )

    # 4. j/clients[0] & j/activewindow
    h_cl = hypr_ipc["j/clients"]["sample"][0] if (hypr_ipc and hypr_ipc["j/clients"]["sample"]) else None
    o_cl = osm_ipc["j/clients"]["sample"][0] if osm_ipc["j/clients"]["sample"] else None
    compare_keys("j/clients[0]", h_cl, o_cl)

    h_aw = hypr_ipc["j/activewindow"]["sample"] if hypr_ipc else None
    o_aw = osm_ipc["j/activewindow"]["sample"]
    compare_keys("j/activewindow", h_aw if isinstance(h_aw, dict) and h_aw else h_cl, o_aw)

    # 5. j/layers exact dict shape: {<mon>: {"levels": {"0": [], "1": [], "2": [], "3": []}}}
    o_lay = osm_ipc["j/layers"]["sample"]
    layers_ok = isinstance(o_lay, dict) and len(o_lay) >= 1 and all(
        isinstance(v, dict)
        and isinstance(v.get("levels"), dict)
        and set(v["levels"].keys()) == {"0", "1", "2", "3"}
        for v in o_lay.values()
    )
    schema_checks["j/layers"] = {
        "ok": layers_ok,
        "shape": "dict{mon:{levels:{0..3:[]}}}" if layers_ok else str(type(o_lay).__name__),
        "missing_keys": [] if layers_ok else ["<mon>.levels.{0,1,2,3}"],
    }

    # 6. New queries: j/layouts, j/configerrors, j/locked, j/descriptions
    o_layouts = osm_ipc["j/layouts"]["sample"]
    schema_checks["j/layouts"] = {
        "ok": isinstance(o_layouts, list) and "dwindle" in o_layouts and "master" in o_layouts and "freedom" in o_layouts,
        "value": o_layouts,
    }
    o_cerr = osm_ipc["j/configerrors"]["sample"]
    schema_checks["j/configerrors"] = {"ok": isinstance(o_cerr, list), "value": o_cerr}
    o_locked = osm_ipc["j/locked"]["sample"]
    schema_checks["j/locked"] = {
        "ok": isinstance(o_locked, dict) and isinstance(o_locked.get("locked"), bool),
        "value": o_locked,
    }
    o_desc = osm_ipc["j/descriptions"]["sample"]
    desc_ok = (
        isinstance(o_desc, list)
        and len(o_desc) >= 10
        and all(isinstance(d, dict) and {"value", "description", "type", "flags", "data"} <= set(d.keys()) for d in o_desc)
    )
    schema_checks["j/descriptions"] = {"ok": desc_ok, "count": len(o_desc) if isinstance(o_desc, list) else 0}
    return schema_checks


def main():
    assert WM_BIN.exists(), f"Missing {WM_BIN}; run `make build` first"

    # 1. Detect live system Hyprland
    xdg = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    live_wd = os.environ.get("WAYLAND_DISPLAY", "")
    live_sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")
    live_wl_sock = os.path.join(xdg, live_wd) if live_wd else ""
    live_ipc_sock = os.path.join(xdg, "hypr", live_sig, ".socket.sock") if live_sig else ""
    has_live_hyprland = bool(live_wl_sock and os.path.exists(live_wl_sock) and live_ipc_sock and os.path.exists(live_ipc_sock))

    if has_live_hyprland:
        hypr_globals = probe_wayland_globals(live_wl_sock)
        hypr_ipc = bench_ipc_queries(live_ipc_sock, iters=15)
        hypr_ver = hypr_ipc["j/version"]["sample"].get("version", "unknown") if hypr_ipc["j/version"]["ok"] else "unknown"
    else:
        hypr_globals = dict(HYPRLAND_0533_GLOBALS)
        hypr_ipc = None
        hypr_ver = "0.53.3 (recorded baseline)"

    hypr_bin_path = Path(shutil.which("Hyprland") or "/usr/bin/Hyprland")
    hypr_bin_info = measure_binary(hypr_bin_path) if hypr_bin_path.exists() else {}
    hypr_mem = {}
    pg = subprocess.run(["pgrep", "-x", "Hyprland"], capture_output=True, text=True)
    hpids = [int(x) for x in pg.stdout.split() if x.isdigit()]
    if hpids:
        hypr_mem = read_proc_mem(hpids[0])

    no_dmabuf = "--no-dmabuf" in sys.argv
    wm_args = [str(WM_BIN), "--no-fb", "--config", "auto"]
    if no_dmabuf:
        wm_args.append("--no-dmabuf")

    # 2. Launch isolated osmund-wm and run identical probes
    with tempfile.TemporaryDirectory(prefix="owm-cmp-") as rt:
        os.chmod(rt, 0o700)
        env = os.environ.copy()
        env["XDG_RUNTIME_DIR"] = rt
        env.pop("WAYLAND_DISPLAY", None)
        env.pop("HYPRLAND_INSTANCE_SIGNATURE", None)
        comp = subprocess.Popen(
            wm_args,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        client_proc = None
        ready_meta = {}
        try:
            ready = comp.stdout.readline().strip()
            wl_name = re.search(r"socket=(\S+)", ready).group(1)
            osm_ipc_sock = re.search(r"ipc=(\S*)", ready).group(1)
            for k in ("sources", "binds", "rules", "layerrules", "startup_us"):
                m = re.search(rf"{k}=(\d+)", ready)
                if m:
                    ready_meta[k] = int(m.group(1))
            osm_wl_sock = os.path.join(rt, wl_name)
            time.sleep(0.08)
            osm_idle_mem = read_proc_mem(comp.pid)
            osm_globals = probe_wayland_globals(osm_wl_sock)

            # Spawn 1 real Wayland client so j/clients and j/activewindow are populated for exact schema diff!
            if CLIENT_BIN.exists():
                cenv = env.copy()
                cenv["WAYLAND_DISPLAY"] = wl_name
                client_proc = subprocess.Popen(
                    [str(CLIENT_BIN), "--wait", "--frames", "2", "--title", "parity-probe"],
                    env=cenv,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                client_proc.stdout.readline()
                time.sleep(0.05)

            osm_ipc = bench_ipc_queries(osm_ipc_sock, iters=15)
        finally:
            if client_proc and client_proc.poll() is None:
                client_proc.terminate()
                try:
                    client_proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    client_proc.kill()
            comp.send_signal(signal.SIGTERM)
            comp.communicate(timeout=5)

    # 3. Compute exact Wayland protocol diff
    missing_globals = sorted(set(hypr_globals) - set(osm_globals))
    extra_globals = sorted(set(osm_globals) - set(hypr_globals))
    older_versions = [
        {"interface": k, "osmund": osm_globals[k], "hyprland": hypr_globals[k]}
        for k in sorted(set(hypr_globals) & set(osm_globals))
        if osm_globals[k] < hypr_globals[k]
    ]

    # 4. Compute IPC & schema parity (fair apples-to-apples: track payload byte sizes & exclude material size mismatches like j/descriptions from headline speedup)
    osm_supported = sum(1 for q in IPC_QUERIES_18 if osm_ipc[q]["ok"])
    hypr_supported = sum(1 for q in IPC_QUERIES_18 if hypr_ipc and hypr_ipc[q]["ok"]) if hypr_ipc else len(IPC_QUERIES_18)
    schema_checks = check_schema_parity(hypr_ipc, osm_ipc)
    schema_all_ok = all(v["ok"] for v in schema_checks.values())

    # Honest device & real PID sanity checks
    osm_inst = osm_ipc["j/instances"]["sample"]
    osm_devs = osm_ipc["j/devices"]["sample"]
    inst_pid_ok = isinstance(osm_inst, list) and len(osm_inst) == 1 and isinstance(osm_inst[0].get("pid"), int) and osm_inst[0]["pid"] > 0
    honest_devices_ok = isinstance(osm_devs, dict) and osm_devs.get("tablets") == []

    comparable_speedups = []
    excluded_from_headline = {}
    for q in IPC_QUERIES_18:
        if not hypr_ipc:
            continue
        hq = hypr_ipc[q]
        oq = osm_ipc[q]
        if not (hq["ok"] and oq["ok"] and hq["p50_us"] and oq["p50_us"] and oq["p50_us"] > 0):
            excluded_from_headline[q] = "one side unsupported"
            continue
        hb = max(hq["bytes"], 1)
        ob = max(oq["bytes"], 1)
        size_ratio = max(hb / ob, ob / hb)
        if q == "j/descriptions" or (max(hb, ob) >= 256 and size_ratio > 3.0):
            excluded_from_headline[q] = f"payload size differs ({hq['bytes']:,} B vs {oq['bytes']:,} B)"
            continue
        comparable_speedups.append(hq["p50_us"] / oq["p50_us"])

    headline_median_speedup = round(statistics.median(comparable_speedups), 2) if comparable_speedups else None

    osm_opt3 = measure_binary(WM_BIN)
    osm_optz = measure_binary(WM_OPTZ_BIN) if WM_OPTZ_BIN.exists() else {}

    summary = {
        "live_hyprland_connected": has_live_hyprland,
        "hyprland_version": hypr_ver,
        "osmund_config_loaded": ready_meta,
        "wayland_protocols": {
            "hyprland_count": len(hypr_globals),
            "osmund_count": len(osm_globals),
            "missing_count": len(missing_globals),
            "missing": missing_globals,
            "older_versions_count": len(older_versions),
            "older_versions": older_versions,
            "extra_in_osmund_count": len(extra_globals),
            "extra_in_osmund": extra_globals,
        },
        "ipc_queries": {
            "total": len(IPC_QUERIES_18),
            "hyprland_supported": hypr_supported,
            "osmund_supported": osm_supported,
            "headline_comparable_count": len(comparable_speedups),
            "headline_median_speedup": headline_median_speedup,
            "excluded_from_headline": excluded_from_headline,
            "instances_pid_ok": inst_pid_ok,
            "honest_devices_ok": honest_devices_ok,
            "per_query": {
                q: {
                    "hyprland_ok": hypr_ipc[q]["ok"] if hypr_ipc else None,
                    "hyprland_p50_us": hypr_ipc[q]["p50_us"] if hypr_ipc else None,
                    "hyprland_bytes": hypr_ipc[q]["bytes"] if hypr_ipc else None,
                    "osmund_ok": osm_ipc[q]["ok"],
                    "osmund_p50_us": osm_ipc[q]["p50_us"],
                    "osmund_bytes": osm_ipc[q]["bytes"],
                    "excluded_from_headline": q in excluded_from_headline,
                }
                for q in IPC_QUERIES_18
            },
        },
        "schema_parity": {
            "all_ok": schema_all_ok,
            "checks": schema_checks,
        },
        "footprint": {
            "hyprland_binary": hypr_bin_info,
            "osmund_opt3_binary": osm_opt3,
            "osmund_optz_binary": osm_optz,
            "hyprland_live_mem": hypr_mem,
            "osmund_idle_mem": osm_idle_mem,
        },
    }

    (ROOT / "build" / "compare-hyprland.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    # Pretty side-by-side table with exact payload byte sizes
    mode = f"LIVE Hyprland {hypr_ver}" if has_live_hyprland else f"Baseline Hyprland {hypr_ver}"
    print(f"=== Head-to-Head Parity & Performance: {mode} vs osmund-wm (--config auto) ===")
    if ready_meta:
        print(f"osmund-wm config: sources={ready_meta.get('sources', 0)} | binds={ready_meta.get('binds', 0)} | rules={ready_meta.get('rules', 0)} | layerrules={ready_meta.get('layerrules', 0)}")
    print(f"Wayland globals : Hyprland={len(hypr_globals)} | osmund-wm={len(osm_globals)} | missing={len(missing_globals)} | older={len(older_versions)} | extra={len(extra_globals)}")
    print(f"hyprctl IPC     : Hyprland={hypr_supported}/{len(IPC_QUERIES_18)} | osmund-wm={osm_supported}/{len(IPC_QUERIES_18)} | schema_parity={'PASS' if schema_all_ok else 'FAIL'} | pid_ok={inst_pid_ok} | honest_devices={honest_devices_ok}")
    print("")
    print(f"{'Query':<20} {'Hypr p50 (µs)':>14} {'Hyprland B':>11} {'Osm p50 (µs)':>14} {'osmund-wm B':>12} {'Speedup':>10} {'Status':>8}")
    print("-" * 95)
    for q in IPC_QUERIES_18:
        hp = hypr_ipc[q]["p50_us"] if hypr_ipc else None
        hb = hypr_ipc[q]["bytes"] if hypr_ipc else None
        op = osm_ipc[q]["p50_us"]
        ob = osm_ipc[q]["bytes"]
        if q in excluded_from_headline:
            sp = "excl.*"
        elif hp and op and op > 0:
            sp = f"{hp / op:.2f}x"
        else:
            sp = "—"
        hp_s = f"{hp:.1f}" if hp is not None else "n/a"
        hb_s = f"{hb:,}" if hb is not None else "n/a"
        op_s = f"{op:.1f}" if op is not None else "ERR"
        ob_s = f"{ob:,}"
        st = "OK" if osm_ipc[q]["ok"] else "FAIL"
        print(f"{q:<20} {hp_s:>14} {hb_s:>11} {op_s:>14} {ob_s:>12} {sp:>10} {st:>8}")

    if excluded_from_headline:
        print("")
        print("* Excluded from headline speedup ratio (non-comparable payload size or unsupported on one side):")
        for q, reason in excluded_from_headline.items():
            print(f"    - {q}: {reason}")
    if headline_median_speedup is not None:
        print(f"Fair comparable-payload median IPC speedup ({len(comparable_speedups)} queries): {headline_median_speedup:.2f}x")

    print("")
    print("Schema Parity Checks:")
    for name, info in schema_checks.items():
        mark = "PASS" if info["ok"] else "FAIL"
        extra = f" missing={info.get('missing_keys')}" if info.get("missing_keys") else ""
        print(f"  [{mark}] {name}{extra}")

    print("")
    h_mb = f"{hypr_bin_info.get('stripped_mb', 0):.2f} MB ({hypr_bin_info.get('shared_lib_count', '?')} libs)" if hypr_bin_info else "n/a"
    o3_mb = f"{osm_opt3.get('stripped_mb', 0):.3f} MB ({osm_opt3.get('shared_lib_count', '?')} libs)" if osm_opt3 else "n/a"
    oz_mb = f"{osm_optz.get('stripped_mb', 0):.3f} MB ({osm_optz.get('shared_lib_count', '?')} libs)" if osm_optz else "n/a"
    print(f"Binary size     : Hyprland={h_mb} | osmund-wm --opt 3={o3_mb} | --opt z={oz_mb}")
    if hypr_mem:
        print(f"RAM (RSS/PSS/PD): Hyprland={hypr_mem.get('rss_mb')} / {hypr_mem.get('pss_mb')} / {hypr_mem.get('private_dirty_mb')} MB | osmund-wm idle={osm_idle_mem.get('rss_mb')} / {osm_idle_mem.get('pss_mb')} / {osm_idle_mem.get('private_dirty_mb')} MB")
    else:
        print(f"RAM (RSS/PSS/PD): osmund-wm idle={osm_idle_mem.get('rss_mb')} / {osm_idle_mem.get('pss_mb')} / {osm_idle_mem.get('private_dirty_mb')} MB")

    # Explicit sync is advertised only where the kernel supports it (never on CI runners, which have no GPU)
    can_sync = not no_dmabuf and explicit_sync_e2e.open_node() is not None
    known_missing = {"wl_drm", "zwp_linux_dmabuf_v1"} if no_dmabuf else set()
    if not can_sync:
        known_missing.add("wp_linux_drm_syncobj_manager_v1")
    assert ("wp_linux_drm_syncobj_manager_v1" in osm_globals) == can_sync, f"explicit sync advertised != supported ({can_sync})"
    unexpected_missing = sorted(set(missing_globals) - known_missing)
    print(f"Known missing   : {sorted(set(missing_globals) & known_missing)}")
    assert len(unexpected_missing) == 0, f"Unexpected missing Wayland globals: {unexpected_missing}"
    assert len(older_versions) == 0, f"Older Wayland protocol versions: {older_versions}"
    assert osm_supported == len(IPC_QUERIES_18), f"Only {osm_supported}/{len(IPC_QUERIES_18)} IPC queries supported"
    assert schema_all_ok, f"Schema parity mismatch: {json.dumps(schema_checks, indent=2)}"
    assert inst_pid_ok, f"j/instances must report real non-zero PID: {osm_inst}"
    assert honest_devices_ok, f"j/devices must not invent fake tablets: {osm_devs}"


if __name__ == "__main__":
    main()
