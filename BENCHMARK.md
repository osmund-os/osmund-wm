# `osmund-wm` v1.0 — Head-to-Head Benchmark & Real-App Verification Report

Measured on **Ubuntu 26.04 LTS (x86_64 AVX2)** against live system **Hyprland 0.53.3** using [`bench/run_benchmark.py`](bench/run_benchmark.py) (raw data: [`build/benchmark-results.json`](build/benchmark-results.json)). Every compositor test runs in an isolated temporary `XDG_RUNTIME_DIR` without disturbing the live desktop.

---

## 1. Head-to-Head Summary: `osmund-wm` v1.0 (Pure Zero-Unsafe Bloodlang) vs Live Hyprland 0.53.3

| Metric | Live Hyprland 0.53.3 (C++ / Aquamarine) | `osmund-wm` v1.0 (Bloodlang `v0.0.26`) | Improvement |
| --- | ---: | ---: | ---: |
| **Unsafe code (`std.Unsafe`)** | C++ manual pointers | **0** (CI-enforced) | **100% memory-safe** |
| **Binary size** | **9.97 MB** | **698.4 KB** (`--opt z`) / **1.065 MB** (`--opt 3`) | **9.4× – 14.6× smaller** |
| **MCP server binary** | N/A | **706.4 KB** (`osmund-wm-mcp`, 21 tools / 7 resources) | First-party Bloodlang MCP |
| **Shared libraries (`ldd`)** | **135** libs | **2** (`libc.so.6` + `ld-linux-x86-64.so.2`) | **67× fewer deps** |
| **Cold startup (1080p lazy-FB, 10 runs)** | ~400–1,200+ ms | **1.103 ms wall median** (min **1.002 ms**) / **261.0 µs internal** (min **170 µs**) | **~360×–1,100× faster** |
| **Cold startup w/ live 13-file `hyprland.conf`** | ~400–1,200+ ms | **537 µs internal** (13 configs, 226 binds, 21 block rules, 4 layerrules) | **~740×+ faster (half-ms!)** |
| **Idle PSS / Private Dirty** | **139.84 MB PSS / 94.26 MB Dirty** (live session) | **1.196 MB PSS / 254 KB Private Dirty** | **~117× less PSS / ~380× less dirty** |
| **10 Wayland clients (`--no-fb`)** | — | **1.337 MB PSS / 391 KB Private Dirty** | **~13 KB/client** |
| **5 / 10 Wayland SHM clients (1080p animated FB)** | — | **0.984 ms / 1.145 ms avg frame** (down from 2.80 ms / 3.04 ms) | **2.65×–2.85× faster (>1,000 FPS)** |
| **Threads / Open FDs (idle)** | **15 threads / 226 FDs** | **1 thread / 7 FDs** | **15× fewer threads** |
| **20-client rapid churn FD leak check** | — | **`7 FDs → 7 FDs` (`fd_leak: false`)**, `+23.6 KB` | **Zero FD leaks** |
| **BSP/Dwindle layout p50 (10,000 iters)** | — | **29 ns** (1w) / **85 ns** (5w) / **149 ns** (10w) / **274 ns** (20w) / **508 ns** (50w) | **~10 ns/win, 0 heap allocs** |
| **AVX2 1080p clear p50 (500 iters)** | — | **234.0 µs** (~35.4 GB/s DRAM write ceiling) | **Hardware ceiling** |
| **AVX2 partial-damage line `946×24` p50** | — | **2.27 µs** (p99 **2.30 µs**, 4×-unrolled AVX2) | **~103× faster than full clear** |
| **AVX2 half-screen tile `946×1060` p50** | — | **220.7 µs** (~36 GB/s R+W ceiling) | **Hardware ceiling** |

---

## 2. Real Linux / Hyprland / Obuntu Application E2E Verification (`v1.0`)

Every test executed live against `build/osmund-wm` in an isolated `XDG_RUNTIME_DIR`:

| Real Application / Subsystem | Protocol / Interface Exercised | Result |
| --- | --- | --- |
| **`/usr/bin/hyprctl`** | `.socket.sock` (`-j version`, `-j monitors`, `-j clients` w/ real `SO_PEERCRED` PID, `getoption`, `keyword general:layout master/dwindle`, `dispatch togglespecialworkspace dropdown`, `togglegroup`, `[[BATCH]]`) | **PASS** (`version: 1.0.0`, `39` globals, all `ok`) |
| **`/usr/bin/grim`** | `zwlr_screencopy_manager_v1` + `zxdg_output_manager_v1` + ref-counted `ShmPool` | **PASS** (`rc: 0`, valid **8,578 B** 1920×1080 PNG) |
| **`/usr/bin/wl-copy` + `/usr/bin/wl-paste`** | `zwlr_data_control_manager_v1` + zero-copy `SCM_RIGHTS` kernel pipe transfer | **PASS** (exact `"OSmund-Bloodlang-Clipboard-v1.0"` round-trip) |
| **`/usr/bin/fuzzel --dmenu`** | `zwlr_layer_shell_v1` overlay (`layer: 3`, `namespace: "launcher"`, `936×376`) | **PASS** (mapped & visible in `hyprctl -j layers`) |
| **`/usr/bin/foot` + `~/.config/hypr/hyprland.conf`** | Full 13-file recursive config, 226 binds, 21 Hyprland 0.53 block rules, 4 layerrules, SSD (`zxdg_decoration_manager_v1`), XKB v1 keymap | **PASS** (`foot_rc: 0`, `startup_us: 1842`) |
| **Nested `osmund-wm --backend wayland`** | Pure-Bloodlang Wayland client ↔ parent `osmund-wm` server (`wl_shm` double-buffered + `xdg_toplevel` + seat forwarding) | **PASS** (`startup_us: 464`, mapped as `"osmund-wm"`) |
| **`.socket2.sock` Event Stream** | Real-time Hyprland IPC2 subscriber | **PASS** (8 live events: `activespecial>>`, `openlayer>>`, `closelayer>>`, `openwindow>>`, `activewindow>>`) |
| **`osmund-wm-mcp` (Bloodlang `mcp.stdio`)** | JSON-RPC `initialize`, `tools/list`, `resources/list`, `wm_list_windows`, `wm_active_workspace`, `wm_batch_dispatch` | **PASS** (`rc: 0`, **21 tools**, **7 resources**) |
| **Unit & Static Allocation Proof Suite** | `blood check`, `blood lint`, `blood test` (`@budget(max_heap_allocs: 0)` on Dwindle, Master, and AVX2 blit) | **PASS** (`0` lint findings, **12/12 tests passed**) |

---

## 3. Reproducing Locally

```bash
make check lint test build build-optz build-mcp
python3 bench/run_benchmark.py
```
