# `osmund-wm` — Full 1-to-1 Hyprland Port in Pure Zero-Unsafe Bloodlang (Linux & Windows)

**`osmund-wm`** is the official window manager of **[OSmund](https://osmund.uk)** ([`osmund-os/osmund`](https://github.com/osmund-os/osmund)) — a standalone, zero-`unsafe`, pure **[Bloodlang](https://blood-lang.org/)** (`v0.0.26`) 1-to-1 port of **Hyprland 0.53.x** running natively on **BOTH Linux AND Windows 10/11** from a single shared pure-Bloodlang engine (`wm_core`).

- **Website:** <https://osmund.uk>
- **Standalone Repository:** <https://github.com/osmund-os/osmund-wm>
- **Canonical Config Paths (`--config auto`):** `~/.config/osmund/wm.conf` → `~/.config/osmund/hyprland.conf` → `/usr/share/osmund/hypr/hyprland.conf` → `~/.config/hypr/hyprland.conf` (1-to-1 Hyprland fallback)

> **Low footprint ≠ slow:** By eliminating third-party C++ runtime stacks, hidden GC pauses, and redundant memory copies, `osmund-wm` runs in **698 KB (Linux) / 346 KB (Windows)** with **0.00% idle CPU**, **1.20 MB idle PSS**, **1.13 ms cold start**, **79 ns zero-alloc tiling layout**, and **0.98–1.11 ms 5-client 1080p AVX2 compositing (>900 FPS)**.

---

## Live Benchmarks: Low Footprint AND Blazing Speed (Linux & Windows)

Measured on **Ubuntu 26.04 LTS (`x86_64` AVX2)** against live system **Hyprland 0.53.3** and natively on **Windows 11 (`10.0.26300`, AMD64)** using [`bench/run_benchmark.py`](bench/run_benchmark.py) and [`bench/run_windows_benchmark.py`](bench/run_windows_benchmark.py). Every PR & push automatically posts a live dual-OS benchmark table with `Δ` deltas via [`.github/workflows/ci.yml`](.github/workflows/ci.yml).

| Metric | Live Hyprland 0.53.3 (Linux C++) | `osmund-wm` (Linux, Bloodlang) | `osmund-wm-win.exe` (Windows 11, Bloodlang) | Why It Matters |
| --- | ---: | ---: | ---: | --- |
| **Unsafe code (`std.Unsafe`)** | C++ manual pointers | **0** (CI-enforced) | **0** (CI-enforced) | Compile-time memory & FD safety |
| **Third-party shared libs / DLLs** | **135** libs | **0** (`libc.so.6` + `ld-linux` only) | **0** (Windows OS + CRT DLLs only) | Zero dependency bloat / instant load |
| **WM binary (`--opt z` / `--opt 3`)** | **9.97 MB** | **698.4 KB** / **1.065 MB** | **346.5 KB** / **478.5 KB** | **9.4× – 28× smaller** |
| **MCP server binary (21 tools / 7 res)** | N/A | **706.4 KB** | **594.0 KB** | Native Bloodlang `mcp.stdio` |
| **Idle CPU (1s VFR / event wait)** | — | **0.00%** | **0.00%** | Zero background wakeups when idle |
| **Active CPU (5-client burst)** | — | **12.92%** | Event-driven `select()` | Minimal active CPU budget |
| **Idle RAM** | **24–140 MB PSS** (`15–94 MB` dirty) | **1.20 MB PSS** (`264 KB` dirty) | **2.67 MB Private** (`6.44 MB` WS) | **20× – 117× lower RAM** |
| **10 Wayland clients RAM (`--no-fb`)** | — | **1.33 MB PSS** (`391 KB` dirty) | — | **~13 KB per client** |
| **Cold Startup** | ~400–1,200+ ms | **1.13 ms wall** (`280 µs` internal) | **4.71 ms internal** (`35.3 ms` wall) | **~350× – 1,000× faster boot** |
| **13-file `hyprland.conf` cold load** | ~400–1,200+ ms | **537 µs internal** (226 binds, 21 rules) | Shared `wm_core` parser | Sub-millisecond full config boot |
| **Layout Recompute p50 (`1/5/10/50`w)** | — | **29 / 79 / 149 / 505 ns** | **100 / 200 / 300 / 1,400 ns** | `@budget(max_heap_allocs: 0)` |
| **5-Client 1080p Animated Frame Avg** | — | **0.98 – 1.11 ms** (~900–1,016 FPS) | Native DWM composition | Zero-dst-read AVX2 SIMD |
| **AVX2 Clear / Partial `946×24` / Half-Tile** | — | **234 µs** / **2.27 µs** / **220 µs** | **935 µs** / **5.40 µs** / **657 µs** | Saturates single-core DRAM |
| **20-Client Churn FD Leaks** | — | **`7 → 7` FDs (`0` leaks)**, `+16 KB` | Guaranteed HWND restore on exit | Zero resource leaks |

See [`BENCHMARK.md`](BENCHMARK.md) for the complete breakdown & real-app E2E matrix.

---

## 1-to-1 Hyprland 0.53 Compatibility Matrix (Linux & Windows)

| Hyprland 0.53 Feature | Linux (`osmund-wm`) | Windows (`osmund-wm-win.exe`) | Verified By |
| --- | :---: | :---: | --- |
| **BSP/Dwindle & Master-Stack Layouts** (`@budget(max_heap_allocs: 0)`) | Full | Full | Unit tests + 10k-iter microbench |
| **Tabbed Window Groups** (`togglegroup`, `changegroupactive`, `moveintogroup`, `moveoutofgroup`, `groupbar`) | Full | Full | Unit tests + `hyprctl` / TCP IPC |
| **10 Workspaces + Arbitrary Named Special Workspaces** (`scratchpad`, `dropdown`, etc.) | Full | Full | Live IPC + `.socket2.sock` |
| **Hyprland 0.53 Block Config & Regex Rules** (`windowrule { ... }`, `layerrule { ... }`, `source`, `$var`, `monitor_w*F`) | Full | Full | Live 13-file `~/.config/hypr/hyprland.conf` |
| **All Dispatchers & `[[BATCH]]` IPC** (`movefocus`, `swapwindow`, `resizeactive`, `togglefloating`, `fullscreen`, `pin`, `pseudo`, `layoutmsg`, `submap`, `exec`, `keyword`, `getoption`, `reload`) | Full (`/usr/bin/hyprctl` + `.socket2.sock`) | Full (TCP loopback `127.0.0.1`) | Real `/usr/bin/hyprctl` + TCP E2E |
| **Super/Win Keybinds & Global Shortcuts** (`bind`, `bindl`, `binde`, `bindr`, `bindm`, `submap`) | Full (evdev + nested seat + `sendshortcut`) | Full (`RegisterHotKey` `MOD_WIN`/Super + Alt/Ctrl/Shift) | Unit tests + live bindings |
| **Border & Theme Engine** (OSmund Admiralty Dark & Dover Chalk, rounding, opacity) | AVX2 45° gradient rounded borders + cubic-bezier animations | Native Windows 11 DWM `DWMWA_BORDER_COLOR` & rounded corners | Live rendering + Win32 DWM |
| **Wayland Ecosystem (65 protocols — 100% superset of Hyprland 0.53.3)** (`0` missing / `0` older versions vs live Hyprland 0.53.3; `wl_subsurface`, `xdg_popup`/`xdg_positioner`, `wl_data_device` DnD, `wp_viewporter`/8 transforms, `zwp_linux_dmabuf_v1` v5, `wp_linux_drm_syncobj_v1`, `wp_tearing_control_manager_v1`, `wp_color_management_v1`, `ext_session_lock_manager_v1` fail-closed, `hyprland_ctm_control_manager_v1`, `hyprland_lock_notifier_v1`, `hyprland_surface_manager_v1`, `hyprland_toplevel_mapping_manager_v1`, `wp_pointer_warp_v1`, `xdg_system_bell_v1`, `xdg_toplevel_tag_manager_v1`, `xwayland_shell_v1`, `org_kde_kwin_server_decoration_manager`, `zwlr_screencopy_manager_v1`, zero-copy `SCM_RIGHTS` clipboard) | Full (65 globals, verified vs live Hyprland via [`bench/compare_hyprland.py`](bench/compare_hyprland.py)) | N/A (Native Win32 + DWM + `SetWinEventHook` + `PerMonitorV2` DPI) | Real `foot`, `grim`, `wl-copy`/`wl-paste`, `fuzzel`, nested WM, 1,000-client soak (`0` FD leaks), live Hyprland diff |
| **Hardware DRM, Lazy XWayland, Effects & Plugins** (PRIME DMABUF direct scanout, hardware cursor & gamma LUTs, VRR/tearing, lazy `Xwayland -rootless`, opacity/dimming, 5×7 `groupbar` titles, safe `PluginHost` `hy3`/`hyprbars`/`hyprexpo`, all 30+ `.socket2.sock` v2 events) | Full | Shared `wm_core` + `PluginHost` + `SetWinEventHook` | `36/36` `--release --guard` unit tests + live E2E |
| **Modular 1:1 Layout Packages (`osmund-layout-windows`, `osmund-layout-macos`)** (`left-dots` / `right-icons` / `none`, Snap/tiling hot-swap, 48px taskbar / 26px menubar + floating dock, zero-leftover `reload_layout` on uninstall) | Full | Full | Unit tests + live install/uninstall E2E |
| **Display Backends** | `headless`, `wayland` (nested), `drm` (bare-metal KMS + evdev) | Native Win32 multi-monitor `rcWork` (`--dry-run` & live) | Nested WM + real Win11 `DESKTOP-C3CGFUR` |
| **Native AI MCP (`osmund-wm mcp` — `servers.osmund-ui` 1:1, Strictly Opt-In)** (`37` tools: 13 canonical `ui_*` + 24 `wm_*`, `11` resources, default **OFF** with 0 overhead until turned on; zero-bloat `exec` handoff to `osmund-wm-mcp`; `TakeoverGate` `Esc×2`/`ui_stop`/lock-screen) | Full (**`0.71–1.43 µs`** in-process `ui_observe`+`ui_click`; **`<150 µs`** live stdio+AF_UNIX RTT) | Full (TCP loopback) | Automated opt-in default-OFF + 1:1 contract + `TakeoverGate` CI gate |
| **Model-Aware AI Diagnostics (`j/ai_diagnostics` / `wm_ai_diagnostics`)** | Full (dormant w/ 0 cost when no model; structured anomaly + health report when model detected) | Full | Unit tests + live IPC/MCP E2E |
| **Display Safe Area & Broken Screen Dead-Zone Masking (`~/.config/osmund/display-safe-areas.json`)** | Full (per-monitor `EdgeInsets` + `DeadZoneRect`, layer anchors, optional cursor clamp & pure-black AVX2 mask, `<1 ms` live reload) | Full (per-monitor `EdgeInsets` work area + live reload) | Unit tests + live `<1 ms` IPC E2E |
| **Dual-Kawase Liquid Glass Backdrop Blur** (13-tap down / 9-tap up, 8-rect damage propagation, lazy 0B pool, post-blur shadows) | Full (`117 ns` outside-reach skip, `4.59 ms` 400×64 glass bar, `0 B` idle) | Shared `wm_core` engine | Unit tests + `--bench-blur` CI gate |
| **Zero-Idle Demand-Driven Pipeline** (`PresentGate`, `DrawOutcome` backoff, lock-free split-gen `SurfaceAtlas`, `SharedPipelineCache`) | Full (`0.00%` idle CPU) | Shared `wm_core` engine | Unit tests + live VFR gate |
| **Headless Virtual-Output Visual Test Harness** (`BgraImage` readback, `SceneSnapshot`, z-order `hit_test`, `--virtual-outputs N`) | Full (`j/snapshot`, `j/readback`, `j/hitbox`) | Shared `wm_core` harness | `first_draw` + `present_hitbox` + CI E2E |
| **Declarative Layout Presets (`~/.config/osmund/current/layout.json`)** (`osmund`, `windows-11`, `omarchy`, `ubuntu`, `macos` + `"freedom"` + Aero Snap) | Full (`j/layoutpreset`, `dispatch layoutpreset`, `dispatch aerosnap`) | Full (`j/layoutpreset`, `dispatch layoutpreset`, `dispatch aerosnap`) | Unit tests + live hot-reload E2E |

---

## Automated CI/CD & Per-Change Benchmark Commenting

Every push and pull request runs a full **Dual-OS CI/CD pipeline**:
- [`.github/workflows/ci.yml`](.github/workflows/ci.yml):
  - **`Linux (Wayland / DRM / MCP)`** (`ubuntu-latest`): Enforces zero `std.Unsafe`, `blood check`, `blood lint` (`0` findings), `blood test --release --guard`, `libc.so.6`-only `ldd`, Idle/Active CPU %, RAM, startup/layout/AVX2 benchmarks, and real `grim` + `wl-copy`/`wl-paste` + nested WM + `socket2` + MCP E2E.
  - **`Windows (Win32 / DWM / MCP)`** (`windows-latest`): SHA-256 verified Bloodlang v0.0.26 Windows toolchain, `blood check`/`lint`/`test`, native `osmund-wm-win.exe` + `osmund-wm-mcp.exe` builds, Idle CPU %, RAM, layout/AVX2 benchmarks, and `--dry-run` Win32 + TCP MCP E2E.
  - **`Benchmark Summary & PR/Commit Comment`** (`bench/ci_report.py`): Downloads both OS artifacts, computes `Δ` vs [`bench/baseline.json`](bench/baseline.json) across **Idle CPU %, Active CPU %, RAM, Startup, Layout, Frame/SIMD Times, and Binary Size**, writes to `$GITHUB_STEP_SUMMARY`, and posts/updates a sticky benchmark comment on every PR & `main` commit.
- [`.github/workflows/release.yml`](.github/workflows/release.yml): On `v*` tags, builds & publishes SHA-256 checksummed Linux (`.tar.gz`) and Windows (`.zip`) release archives with SLSA build provenance (`actions/attest-build-provenance@v2`) verifiable via `gh attestation verify <file> --owner osmund-os`.

---

## Architecture

| Package | Role |
| --- | --- |
| [`wm_core`](wm_core/package.blood) | 100% OS-agnostic pure safe Bloodlang core (`layout`, `layout_preset`, `safe_area`, `semantic`, `ai_diagnostics`, `backdrop_blur`, `pipeline`, `headless_harness`, `regex`, `hypr_config`, `mods`, `theme`, `anim`, `input`, `render`). |
| [`wm`](wm/package.blood) | Linux Wayland/DRM/evdev compositor (`osmund-wm`), 39 protocols, `/usr/bin/hyprctl` & `.socket2.sock`. |
| [`wm_win`](wm_win/package.blood) | Windows 10/11 native Win32 + DWM + Winsock2 compositor (`osmund-wm-win.exe`), Super-key hotkeys, TCP IPC. |
| [`wm_mcp`](wm_mcp/package.blood) | Cross-platform first-party Bloodlang MCP server (`osmund-wm-mcp` / `osmund-wm-mcp.exe`, 21 tools, 7 resources). |

---

## Quick Start

```bash
# Linux — check, lint, test, build & benchmark
make check lint test build build-optz build-mcp
python3 bench/run_benchmark.py

# Run safely nested inside an existing Wayland desktop (OSmund / Hyprland / Sway / GNOME):
./build/osmund-wm --backend wayland --width 1280 --height 720 --config auto

# Run bare-metal on a Linux TTY via direct DRM/KMS + evdev:
./build/osmund-wm --backend drm --config auto --run-exec-once
```

```powershell
# Windows 10/11 (PowerShell) — check, lint, test, build & non-destructive benchmark
blood check wm_core wm_win wm_mcp
blood lint wm_core wm_win wm_mcp
blood test wm_core wm_win wm_mcp
blood build osmund_wm_win.main --release --opt 3 -o build\osmund-wm-win.exe
blood build osmund_wm_win.main --release --opt z -o build\osmund-wm-win-optz.exe
blood build osmund_wm_mcp.main --release --opt 3 -o build\osmund-wm-mcp.exe
python bench\run_windows_benchmark.py

# Run non-destructive inspection or live Win32/DWM tiling with Super hotkeys:
.\build\osmund-wm-win.exe --dry-run
.\build\osmund-wm-win.exe --config auto
```

See [`GOAL.md`](GOAL.md) for the complete milestone tracker and [`BENCHMARK.md`](BENCHMARK.md) for full methodology.

## License

MIT — see [`LICENSE`](LICENSE).
