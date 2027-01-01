# `osmund-wm`: Head-to-Head Benchmark & Real-App Verification Report

> **Which version was measured.** Binary size, line counts and idle memory: development builds of 31 December 2026, between 2.0.0 and 2.1.0-alpha.1. The published 2.1.0-alpha.1 Linux files are 1.19 MiB (`osmund-wm-optz`) and 1.76 MiB (`osmund-wm`). **Everything else is from 2.0.0 or earlier, with the CPU renderer, and has not been measured again**, including the comparison with Hyprland, start-up, layout, drawing, blur and Windows figures. The automatic comment on each pull request has current frame times from GitHub's machines.

Measured on **Ubuntu 26.04 LTS (`x86_64` AVX2)** against live system **Hyprland 0.53.3** using [`bench/run_benchmark.py`](bench/run_benchmark.py), [`bench/compare_hyprland.py`](bench/compare_hyprland.py) (with `--config auto` loading the same 12-file / 224-bind `hyprland.conf` and per-query payload byte counts), and [`bench/soak_1000.py`](bench/soak_1000.py). Every compositor test runs in an isolated temporary `XDG_RUNTIME_DIR` without disturbing the live desktop.

---

## 1. Head-to-Head Summary: `osmund-wm` (Zero-Unsafe Bloodlang + Thin C UAPI Shims) vs Live Hyprland 0.53.3

| Metric | Live Hyprland 0.53.3 (C++ / Aquamarine) | `osmund-wm` (Bloodlang `v0.0.26` + C UAPI; versions above) | Notes |
| --- | ---: | ---: | --- |
| **Unsafe Bloodlang (`std.Unsafe`)** | C++ manual pointers | **0** (CI-enforced; about `32,600` lines of Bloodlang including tests and `2,100` of C) | Pure safe Bloodlang core + thin OS shims |
| **Binary size** | **9.97 MiB** | **1.18 MiB (`--opt z`)** / **1.74 MiB (`--opt 3`)** | **5.7× – 8.4× smaller** |
| **MCP server binary** | N/A | **790.4 KB (`0.77 MiB`)** (`osmund-wm-mcp`, 37 tools / 11 resources) | Opt-in default OFF (`osmund-wm mcp` exec handoff) |
| **Shared libraries (`ldd`)** | **135** libs | **2** linked (`libc.so.6` + `ld-linux-x86-64.so.2`); the GPU renderer loads 54 in all | **67× fewer linked** |
| **Wayland globals** | **63** | **65** (64 without timeline sync, 62 with `--no-dmabuf`) | `0` missing / `0` older versions vs Hyprland 0.53.3 |
| **`hyprctl` IPC parity & median speedup** | 17/18 (`j/instances` CLI-side) | **18/18** (`11/11` schema checks PASS, **1.08×–1.30×** comparable-payload median) | Same `--config auto` (12 files, 224 binds) |
| **Cold startup (1080p lazy-FB, 10 runs)** | ~400–1,200+ ms | **3.11 ms wall median** / **813 µs internal** | Sub-millisecond internal boot |
| **Idle CPU / Active CPU (5-client burst)** | — | **0.00% idle** (1s VFR sleep) / **~10–16% active** | True zero-wakeup idle |
| **Idle PSS / Private Dirty** | **24.5–140 MiB PSS / 10–94 MiB Dirty** | **CPU renderer: 1.7–1.8 MiB** with no window, **~10 MiB** with one. **GPU renderer (the default on a screen): 56–75 MiB**, 64–83 MiB with one window | Far lower on the CPU; **about the same as Hyprland on the GPU** |
| **10 Wayland clients (`--no-fb`: nothing is drawn)** | — | **1.93–1.95 MiB PSS / 420 KB Private Dirty** | **~15 KB/client** |
| **1,000-client concurrent soak (`soak_1000.py`)** | — | **`7 FDs → 7 FDs` (`fd_leak: false`)**, `+148–172 KB` dirty | **Zero FD leaks across 1,000 clients** |
| **BSP/Dwindle layout p50 (10,000 iters)** | — | **63 ns** (1w) / **227 ns** (5w) / **350 ns** (10w) / **1,653 ns** (50w) | `@budget(max_heap_allocs: 0)` |
| **AVX2 1080p clear / partial `946×24` / half-tile** | — | **690 µs** / **6.0 µs** / **621 µs** | Pure-Blood AVX2 CPU pipeline |
| **Dual-Kawase blur (`400×64`) / outside-reach skip** | — | **8.90 ms** / **234 ns** (`0 B` pre-alloc, `0 B` post-free) | Lazy 0B pool + 8-rect partial damage |
| **Native MCP `ui_observe + ui_click` (in-proc)** | N/A | **2.20 µs** (`118 µs` live stdio + AF_UNIX RTT) | `servers.osmund-ui` 1:1 (default OFF) |

---

## 2. Real Linux / Hyprland / OSmund Application E2E Verification (`v2.0.0`)

Every test executed live against `build/osmund-wm` in an isolated `XDG_RUNTIME_DIR`:

| Real Application / Subsystem | Protocol / Interface Exercised | Result |
| --- | --- | --- |
| **`/usr/bin/hyprctl`** | `.socket.sock` (`18/18` JSON queries, `11/11` schema parity checks vs live Hyprland 0.53.3, real `getpid()` in `j/instances`, honest `j/devices`, `[[BATCH]]`) | **PASS** (`version: 2.0.0`, `65` globals, `64` without timeline sync, `62` with `--no-dmabuf`) |
| **`/usr/bin/grim`** | `zwlr_screencopy_manager_v1` + `zxdg_output_manager_v1` + ref-counted `ShmPool` | **PASS** (valid 1920×1080 PNG) |
| **`/usr/bin/wl-copy` + `/usr/bin/wl-paste`** | `zwlr_data_control_manager_v1` + zero-copy `SCM_RIGHTS` kernel pipe transfer | **PASS** |
| **`/usr/bin/fuzzel --dmenu`** | `zwlr_layer_shell_v1` v5 overlay (`j/layers` per-monitor levels dict) | **PASS** |
| **`/home/jordan/.local/bin/osmund-shell`** | `zwlr_layer_shell_v1` TopBar + Dock + `wl_compositor` version-gated `preferred_buffer_scale` | **PASS** (`0` `SIGABRT`, 660-color `grim` PNG) |
| **`/usr/bin/foot` + `~/.config/hypr/hyprland.conf`** | Full 12–13 file recursive config, 224–226 binds, 21 Hyprland 0.53 block rules, 4 layerrules | **PASS** (`foot_rc: 0`) |
| **Nested `osmund-wm --backend wayland`** | Pure-Bloodlang monotonic-ID Wayland client on live host Hyprland 0.53.3 | **PASS** (real mapped `"osmund-wm (Bloodlang)"` window, `0.00%` idle CPU) |
| **15 Dead-Zone-Safe Snap Zones & MorphGlass** | `j/snappreview`, `dispatch aerosnap`, `j/morphglass`, `dispatch morphglass_*`, `DisplaySafeArea` | **PASS** (`20/20` snap aliases + full MorphGlass fusion/divider/clamp/minimize/breakaway) |
| **`.socket2.sock` v2 Event Stream** | Real-time Hyprland IPC2 subscriber (`workspacev2>>`, `movewindowv2>>`, `activelayout>>`, etc.) | **PASS** |
| **`osmund-wm mcp` (Bloodlang `mcp.stdio`)** | Default OFF (`ai_mcp_disabled`), `servers.osmund-ui` 1:1 (13 `ui_*` + 24 `wm_*` = **37 tools**, **11 resources**), `TakeoverGate`, `wm_ai_diagnostics` | **PASS** (`rc: 0`, `118 µs` live RTT) |
| **Unit & Static Allocation Proof Suite** | `blood check`, `blood lint`, `blood test --release --guard` | **PASS** (`0` lint findings, **43/43 tests passed**) |

---

## 3. Native Windows 11 Verification & Benchmarks (`osmund-wm-win.exe` + `osmund-wm-mcp.exe`)

Measured natively on **Windows 11 (`10.0.26300`, AMD64, `DESKTOP-C3CGFUR`)** using [`bench/run_windows_benchmark.py`](bench/run_windows_benchmark.py) in non-destructive `--dry-run` mode:

| Metric | `osmund-wm-win.exe` v2.0.0 (Native Win32 / DWM, Bloodlang `v0.0.26`) | Notes |
| --- | ---: | --- |
| **Unsafe Bloodlang (`std.Unsafe`)** | **0** | Pure safe Bloodlang (`wm_core` + `wm_win` + `wm_mcp`) + thin Win32 C shim |
| **Third-party DLLs (`llvm-objdump -p`)** | **0** | Built-in Windows OS & CRT DLLs only (`user32`, `dwmapi`, `gdi32`, `shell32`, `ws2_32`) |
| **Binary size** | **515.0 KB** (`--opt z`) / **735.0 KB** (`--opt 3`) | Includes PE `VERSIONINFO` |
| **MCP server binary (`osmund-wm-mcp.exe`)** | **680.5 KB** (`--opt 3`) | 37 tools, 11 resources over TCP loopback |
| **Cold startup (10 runs)** | **2.16 ms internal median** (min **2.03 ms**) / **16.36 ms wall** | Live Win32 monitor & window enumeration |
| **Idle CPU (1.25s event wait)** | **0.00%** | Event-driven `SetWinEventHook` + `select()` wait |
| **Live Memory (`--dry-run`)** | **2.67 MB Private Bytes** (`2,736 KB`) / **6.50 MB Working Set** | 4 threads, 95 handles |
| **BSP/Dwindle layout mean (10,000 iters)** | **44 ns** (1w) / **84 ns** (5w) / **142 ns** (10w) / **267 ns** (20w) / **550 ns** (50w) | 0 heap allocations (`@budget`) |
| **AVX2 1080p clear / damage line / half-tile p50** | **379.8 µs** / **2.40 µs** / **300.3 µs** | Native `x86_64-pc-windows-msvc` AVX2 |
| **Real Win32 E2E (`--dry-run`)** | **PASS** (`DISPLAY-1` `1920×1080`, `batch_all_ok: true`, MCP **37 tools / 11 resources** `rc: 0`, `default_off_ok: true`, `ai_diagnostics_ok: true`) | Verified natively on `DESKTOP-C3CGFUR` |

---

## 4. Reproducing Locally

```bash
# Linux
make check lint test build build-optz build-mcp
python3 bench/run_benchmark.py
python3 bench/compare_hyprland.py
python3 bench/compare_hyprland.py --no-dmabuf
python3 bench/soak_1000.py

# Windows (PowerShell)
blood check wm_core wm_win wm_mcp
blood lint wm_core wm_win wm_mcp
blood test wm_core wm_win wm_mcp
blood build osmund_wm_win.main --release --opt 3 -o build\osmund-wm-win.exe
blood build osmund_wm_win.main --release --opt z -o build\osmund-wm-win-optz.exe
blood build osmund_wm_mcp.main --release --opt 3 -o build\osmund-wm-mcp.exe
python bench\run_windows_benchmark.py
```
