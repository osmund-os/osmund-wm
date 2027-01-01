# `osmund-wm` — Hyprland 0.53 Port in Zero-Unsafe Bloodlang + Thin C OS Shims (Linux & Windows)

> [!WARNING]
> **Alpha: do not use `osmund-wm` as your real Linux login session yet.** Running it nested in a window (`--backend wayland`) or headless is fine. When it runs directly on hardware (`--backend drm`, which is what `osmund-wm.desktop` starts, or `--backend auto` from a text console):
>
> - several monitors on one graphics card work in tests with virtual screens only; monitors on a second graphics card are not used
> - touchpads, touchscreens and hotplugged devices are handled, but tested only with simulated devices
> - suspend, like everything here, has been tested only in a virtual machine, never on real hardware

**`osmund-wm`** is the official window manager of **[OSmund](https://osmund.uk)** ([`osmund-os/osmund`](https://github.com/osmund-os/osmund)) — a standalone Hyprland 0.53.x port built with a **pure zero-`unsafe` Bloodlang (`v0.0.26`) core** (`wm_core`, `wm`, `wm_win`, `wm_mcp`, about `32,600` lines including tests) paired with **thin C OS/kernel-UAPI shims** (about `2,100` lines of C for Linux POSIX/DRM/evdev/DMABUF, Win32/DWM, and MCP AF_UNIX/TCP), running natively on **BOTH Linux AND Windows 10/11** from a single shared pure-Bloodlang engine (`wm_core`) linking **no third-party shared libraries**; the GPU renderer loads the system's EGL and OpenGL ES drivers when it starts.

- **Website:** <https://osmund.uk>
- **Standalone Repository:** <https://github.com/osmund-os/osmund-wm>
- **Canonical Config Paths (`--config auto`):** `~/.config/osmund/wm.conf` → `~/.config/osmund/hyprland.conf` → `/usr/share/osmund/hypr/hyprland.conf` → `~/.config/hypr/hyprland.conf` (1-to-1 Hyprland fallback)

> **Low footprint ≠ slow:** By eliminating third-party C++ runtime stacks, hidden GC pauses, and redundant memory copies, `osmund-wm` ships as a **1.18 MiB (`--opt z`) / 1.74 MiB (`--opt 3`)** Linux binary (links `libc.so.6` + `ld-linux` only) and **571 KB (`--opt z`) / 829 KB (`--opt 3`)** Windows binary, with **0.00% idle CPU**, **1.7–1.8 MiB idle memory with the CPU renderer and no windows (56–75 MiB with the GPU renderer, see below)**, **~3.11 ms wall (`813 µs` internal) cold start**, **1.08×–1.30× comparable-payload median IPC speedup (3 runs)** vs live Hyprland 0.53.3, **64 default Wayland globals (`62` with `--no-dmabuf`)**, and **37 opt-in MCP tools / 11 resources**.

---

## Live Benchmarks: Low Footprint AND Blazing Speed (Linux & Windows)

Measured on **Ubuntu 26.04 LTS (`x86_64` AVX2)** against live system **Hyprland 0.53.3** and natively on **Windows 11 (`10.0.26300`, AMD64)** using [`bench/run_benchmark.py`](bench/run_benchmark.py), [`bench/compare_hyprland.py`](bench/compare_hyprland.py) (with `--config auto` and per-query payload byte sizes), and [`bench/run_windows_benchmark.py`](bench/run_windows_benchmark.py). Every PR & push automatically posts a live dual-OS benchmark table with `Δ` deltas via [`.github/workflows/ci.yml`](.github/workflows/ci.yml).

| Metric | Live Hyprland 0.53.3 (Linux C++) | `osmund-wm` (Linux, Bloodlang + C UAPI) | `osmund-wm-win.exe` (Windows 11, Bloodlang + Win32 C) | Why It Matters |
| --- | ---: | ---: | ---: | --- |
| **Unsafe Bloodlang (`std.Unsafe`)** | C++ manual pointers | **0** (CI-enforced; ~1,350 lines of C for system calls and GPU loading) | **0** (CI-enforced; thin ~492 LOC Win32 C shim) | Memory & FD safety in all WM/protocol logic |
| **Third-party shared libs / DLLs** | **135** libs | **0** (`libc.so.6` + `ld-linux` only) | **0** (Windows OS + CRT DLLs only) | Zero dependency bloat / instant load |
| **WM binary (`--opt z` / `--opt 3`)** | **9.97 MiB** | **1.18 MiB** / **1.74 MiB** | **571 KB** / **829 KB** | **5.7× – 8.4× smaller (Linux)** |
| **MCP server binary (37 tools / 11 res)** | N/A | **790.4 KB** (`0.77 MiB`) | **680.5 KB** | Native Bloodlang `mcp.stdio` + C IPC shim |
| **Idle CPU (1s VFR / event wait)** | — | **0.00%** | **0.00%** | Zero background wakeups when idle |
| **Active CPU (5-client burst)** | — | **~10–16%** | Event-driven `select()` | Minimal active CPU budget |
| **Idle RAM** | **24–140 MiB PSS** (`9–94 MiB` dirty) | **CPU renderer: 1.7–1.8 MiB** with no window, **~10 MiB** with one. **GPU renderer (the default on a screen): 56–75 MiB**, 64–83 MiB with one window | **2.67 MB Private** (`6.68 MB` WS) | Far lower on the CPU renderer; **about the same as Hyprland on the GPU**, where the driver takes nearly all of it |
| **10 Wayland clients RAM (`--no-fb`: nothing is drawn)** | — | **1.93–1.95 MiB PSS** (`420 KB` dirty) | — | **~15 KB per client** |
| **Cold Startup** | ~400–1,200+ ms | **3.11 ms wall** (`813 µs` internal) | **2.16 ms internal** (`16.36 ms` wall) | Sub-millisecond internal boot |
| **13-file `hyprland.conf` cold load** | ~400–1,200+ ms | **~1.2 ms internal** (226 binds, 21 rules) | Shared `wm_core` parser | Full real config boot |
| **Layout Recompute p50 (`1/5/10/50`w)** | — | **63 / 227 / 350 / 1,653 ns** | **44 / 84 / 142 / 550 ns** | `@budget(max_heap_allocs: 0)` |
| **5-Client 1080p Animated Frame Avg** | — | **~1.6 ms** (>600 FPS) | Native DWM composition | Zero-dst-read AVX2 SIMD |
| **AVX2 Clear / Partial `946×24` / Half-Tile** | — | **690 µs** / **6.0 µs** / **621 µs** | **380 µs** / **2.40 µs** / **300 µs** | Software AVX2 CPU pipeline |
| **Dual-Kawase Blur (`400×64`) / Outside-Reach Skip** | — | **8.90 ms** / **234 ns** (`0 B` idle pool) | Shared `wm_core` engine | Lazy 0B pool + 8-rect damage |
| **Native MCP `ui_observe + ui_click` (in-proc)** | N/A | **2.20 µs** (`118 µs` live stdio RTT) | TCP loopback (`37` tools) | Opt-in default OFF |
| **20-Client Churn FD Leaks** | — | **`7 → 7` FDs (`0` leaks)**, `+24 KB` | Guaranteed HWND restore on exit | Zero resource leaks |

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
| **Wayland Ecosystem (65 globals on a GPU with timeline sync / 64 without / 62 with `--no-dmabuf`)** | **Full live protocols:** `wl_shm`, `xdg-shell` (`xdg_wm_base` v7, `xdg_toplevel`, `xdg_popup`/`xdg_positioner`), `zwlr_layer_shell_v1` v5, `wl_subcompositor`/`wl_subsurface`, `wl_data_device_manager` v3 DnD + zero-copy `SCM_RIGHTS` clipboard (`zwlr_data_control_manager_v1`, `ext_data_control_manager_v1`, `zwp_primary_selection_device_manager_v1`), `zwlr_screencopy_manager_v1` v3 & `ext_image_copy_capture_manager_v1`, `wp_viewporter` + 8 buffer transforms, `wp_fractional_scale_manager_v1`, `wp_single_pixel_buffer_manager_v1`, `wp_alpha_modifier_v1`, `ext_session_lock_manager_v1` (fail-closed), `ext_idle_notifier_v1` & `zwp_idle_inhibit_manager_v1`, `wp_pointer_warp_v1`, `zwp_pointer_constraints_v1`, `zwp_relative_pointer_manager_v1`, `zwp_pointer_gestures_v1`, `zwlr_virtual_pointer_manager_v1`, `zwp_virtual_keyboard_manager_v1`, `zwlr_gamma_control_manager_v1`, `hyprland_ctm_control_manager_v1`, `hyprland_lock_notifier_v1`, `hyprland_surface_manager_v1`, `hyprland_toplevel_mapping_manager_v1`, `xdg_toplevel_tag_manager_v1`, `xdg_system_bell_v1`, `xwayland_shell_v1`, `zxdg_decoration_manager_v1`, `org_kde_kwin_server_decoration_manager`.<br>**GPU buffers:** `zwp_linux_dmabuf_v1` v5 & `wl_drm` v2. The GPU renderer samples client buffers in place, tiled or linear; the CPU renderer reads linear ones. `wp_linux_drm_syncobj_manager_v1` (explicit sync) is advertised where the kernel supports timelines. `--no-dmabuf` turns all of this off.<br>**Lightweight globals:** `wp_drm_lease_device_v1` (graceful `finished`), `zwp_tablet_manager_v2` (generic binding + evdev stylus state). | N/A (Native Win32 + DWM + `SetWinEventHook` + `PerMonitorV2` DPI) | Real `foot`, `grim`, `wl-copy`/`wl-paste`, `fuzzel`, `osmund-shell` (0 `SIGABRT`, real rendered PNG), live nested WM on host Hyprland 0.53.3, 20-client churn (`0` FD leaks), [`bench/compare_hyprland.py`](bench/compare_hyprland.py) |
| **Hardware DRM, Lazy XWayland, Effects & Plugins** (PRIME DMABUF fullscreen direct scanout + linear CPU `mmap` fallback, hardware cursor & gamma LUTs, VRR/tearing state, lazy `Xwayland -rootless`, opacity/dimming, 5×7 `groupbar` titles, safe `PluginHost` `hy3`/`hyprbars`/`hyprexpo`, all 30+ `.socket2.sock` v2 events) | Partial: CPU and OpenGL ES 3 renderers, several screens on one card. GPU frames are copied to the screen, not shown directly. No Vulkan. NVIDIA and real hardware untested | Shared `wm_core` + `PluginHost` + `SetWinEventHook` | `38/38` `--release --guard` unit tests + live E2E |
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


## Renderers

`--renderer auto|gpu|cpu|software`. `auto` uses the GPU on a real or nested screen and the CPU when headless, and falls back to the CPU if no GPU works.

- **GPU** (OpenGL ES 3, written in Bloodlang in [`wm/src/gpu.blood`](wm/src/gpu.blood)): client buffers are sampled in place. EGL and GLES are loaded at runtime, so the binary still links only libc. The driver costs memory and brings its own libraries: idle at 1920×1080 on an Intel iGPU, 56–75 MiB and 54 shared libraries, against 1.7–1.8 MiB and 2 on the CPU. PSS shares out memory used by several programs, so it depends on what else is running.
- **CPU** (AVX2): no driver, smallest footprint.
- **software**: Mesa's CPU rasteriser, for tests.

Frame times at 1920×1200, 1.25x, headless on an Intel iGPU: `mpv` through Vulkan 141 ms on the CPU, 4.8 ms on the GPU; `osmund-shell` 55 ms and 1.9 ms. [`bench/gpu_parity.py`](bench/gpu_parity.py) checks that both renderers draw the same picture.

Frames still reach the screen through a copy in memory. Presenting GPU frames directly is not done yet.

## MorphGlass (window fusion)

Pick the `morphglass` layout (`hyprctl keyword general:layout morphglass`), or use `freedom`, where `"enabled"` in `~/.config/osmund/morphglass.json` turns it on or off (on by default). Windows that are already open switch with the layout.

- Drag a window near another: a liquid bridge appears. Drop it close to fuse them.
- Drag a fused window: the whole group moves.
- Hold Shift while dragging: the window tears out. A short pull drops it back in its slot.
- Drag the shared edge, or use your resize bind: both sides resize.
- Minimise a fused window: the group hides. Focus any member to bring it back.

`--run-exec-once` only runs `exec-once` lines in a real login session (DRM), never nested or headless.

## Architecture

**Pure zero-`unsafe` Bloodlang core (about 32,600 lines including tests, across `wm_core`, `wm`, `wm_win`, `wm_mcp`) + thin C OS/kernel-UAPI shims (about 2,100 lines of C, no third-party libraries linked):**

| Package | Bloodlang Core (0 `std.Unsafe`) | Thin C OS / Kernel-UAPI Shim |
| --- | --- | --- |
| [`wm_core`](wm_core/package.blood) | 100% OS-agnostic pure safe Bloodlang engine (`layout`, `layout_preset`, `morphglass`, `safe_area`, `semantic`, `ai_diagnostics`, `backdrop_blur`, `pipeline`, `headless_harness`, `regex`, `hypr_config`, `mods`, `theme`, `anim`, `input`, `input_stack`, `dmabuf`, `surface_tree`, `protocols_live`, `effects`, `plugin_host`, `xwayland`, `render`). | None (pure Bloodlang) |
| [`wm`](wm/package.blood) | Linux Wayland/DRM/evdev compositor (`osmund-wm`), **65 (`64` without timeline sync, `62` with `--no-dmabuf`)** Wayland globals (full live protocols + lightweight compatibility globals), `/usr/bin/hyprctl` (18/18 JSON queries) & `.socket2.sock`, nested Wayland backend. | [`wm/csrc/gles.c`](wm/csrc/gles.c) (~300 lines): loads EGL and OpenGL ES. [`wm/csrc/scm_rights.c`](wm/csrc/scm_rights.c) (~1,050 lines): POSIX `SCM_RIGHTS` / `SO_PEERCRED` / `memfd` / `getpid`, Linux DRM/KMS & linear DMABUF `mmap` ioctls, `/dev/input/event*` evdev, detached `fork`/`exec` (`libc.so.6` only). |
| [`wm_win`](wm_win/package.blood) | Windows 10/11 native Win32 + DWM + Winsock2 compositor (`osmund-wm-win.exe`), Super-key hotkeys, TCP IPC. | [`wm_win/csrc/win32_wm.c`](wm_win/csrc/win32_wm.c) (~492 LOC) + Linux test stub [`win32_stub.c`](wm_win/csrc/win32_stub.c) (~163 LOC): Win32 `EnumWindows`/`SetWindowPos`/`RegisterHotKey`, DWM borders, Winsock2 loopback. |
| [`wm_mcp`](wm_mcp/package.blood) | Cross-platform first-party Bloodlang MCP server (`osmund-wm-mcp` / `osmund-wm-mcp.exe`, **37** tools, **11** resources, strictly opt-in). | [`wm_mcp/csrc/ipc_client.c`](wm_mcp/csrc/ipc_client.c) (~127 LOC): POSIX `AF_UNIX` & Windows Winsock2 TCP IPC client transport. |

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

## Command tool

`osmund-wm ctl COMMAND` talks to the running session: `osmund-wm ctl clients -j`, `osmund-wm ctl dispatch workspace 2`. Linked under the name `hyprctl`, it takes the same arguments and gives the same answers, so scripts written for that keep working without Hyprland:

```sh
ln -s "$(command -v osmund-wm)" ~/.local/bin/hyprctl
```

## License

MIT — see [`LICENSE`](LICENSE).

`osmund-wm` follows Hyprland's configuration format, commands and IPC so existing setups work, but contains none of its code. On 31 December 2026 the sources were compared with Hyprland 0.53.3 and its libraries (hyprlang, hyprutils, hyprcursor, aquamarine, hyprland-protocols) for shared strings, lines, phrases and number tables. What matches is names needed for compatibility and ordinary system calls. Fourteen setting descriptions that had used Hyprland's wording were rewritten.
