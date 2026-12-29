# `osmund-wm` Benchmark Report & Engineering Comparison

**Date:** 2026-12-29  
**Host:** Intel Core i7-13850HX (28 threads, x86-64-v3 / AVX2), Intel Raptor Lake-S UHD + NVIDIA RTX 2000 Ada, Ubuntu 26.04.1 LTS (kernel `7.0.0-48-generic`)  
**Toolchain:** [Bloodlang (`blood-lang.org` / `anomalyco/blood`)](https://blood-lang.org/) **`v0.0.26`** (`#9278c48e`), zero `std.Unsafe`  
**Baseline:** Live Ubuntu 26.04 packaged **Hyprland `0.53.3`** (5 live windows, `eDP-1 1920x1200@60Hz`)

---

## 1. Evolution: C-Bridge v0.1 (`libwayland-server`) → Pure Bloodlang v0.2 (`osmund-wm`) vs Hyprland `0.53.3`

Rewriting the entire Wayland wire server, XKB keymap delivery, SHM pool management (via Blood's compile-time linear `std.ReadMap`), AVX2 SIMD compositing (`std.simd.u32x8`), Hyprland config/IPC/mod compatibility, and first-party Bloodlang MCP server into **zero-`unsafe` pure Bloodlang** produced dramatic improvements across startup, memory, dependencies, and compositing speed:

| Metric | v0.1 C-Bridge PoC (`libwayland` + `xkbcommon`) | **v0.2 Pure Bloodlang (`osmund-wm`)** | Live Hyprland `0.53.3` |
|---|---:|---:|---:|
| Unsafe blocks in Bloodlang | 0 | **0** | N/A (C++) |
| Dynamic shared libraries (`ldd`) | 7 | **2 (`libc.so.6`, `ld-linux`)** | 135 |
| Runtime OS threads | 1 | **1** | 15 |
| Stripped binary (`--opt z` / `--opt 3`) | 198.6 KB / 350.6 KB | **486.4 KB / 782.4 KB** (full wire server + 10 protocols + Hyprland config/IPC/mods + XKB) | 9.97 MB |
| Cold startup (`--no-fb`, wall / internal) | 14.58 ms / 8.55 ms | **3.49 ms / 0.588 ms** (**4.2× / 14.5× faster!**) | ~400–1200+ ms |
| Cold startup (1080p FB, wall / internal) | 22.34 ms / 19.17 ms | **11.68 ms / 8.57 ms** (**1.9× / 2.2× faster!**) | ~400–1200+ ms |
| Idle RSS / PSS / Priv Dirty (`--no-fb`) | 3.53 / 1.06 / 0.61 MB | **2.46 / 0.86 / 0.168 MB** (**3.6× less priv dirty!**) | 38.95 / 24.53 / 16.93 MB (5 clients) |
| 5 clients RSS / PSS / Priv Dirty (`--no-fb`) | 3.62 / 1.09 / 0.64 MB | **2.51 / 0.91 / 0.223 MB** | 38.95 / 24.53 / 16.93 MB |
| 10 clients RSS / PSS / Priv Dirty (`--no-fb`) | 3.78 / 1.15 / 0.72 MB | **2.59 / 0.99 / 0.281 MB** | — |
| 5 clients RSS / PSS / Priv Dirty (1080p SW FB) | 24.09 / 15.22 / 8.54 MB | **22.85 / 15.02 / 8.14 MB** | 38.95 / 24.53 / 16.93 MB |
| 10 clients 1080p frame composite avg | 11.38 ms (scalar C+Blood) | **3.87 ms** (**2.94× faster via AVX2 `std.simd.u32x8`!**) | GPU 60Hz |
| Protocol-only frame dispatch (5 / 10 clients) | 14.8 µs / 39.0 µs | **4.47 µs / 14.0 µs** (**3.3× faster than `libwayland-server`!**) | — |
| BSP/dwindle recompute (5 / 10 / 50 wins, p50) | 0.264 / 0.468 / 2.030 µs | **0.261 / 0.517 / 2.283 µs** (`@budget(max_heap_allocs: 0)`) | — |
| 1080p AVX2 SIMD clear (2.07M px, p50) | — | **1.038 ms** (~8.0 GB/s single-thread) | GPU |

---

## 2. End-to-End Compatibility Verification

1. **Real `/usr/bin/foot` Terminal + Live `~/.config/hypr/hyprland.conf`:**
   - Recursively parsed **13 live Hyprland/Obuntu config files** (`~/.config/hypr/hyprland.conf`, `~/.config/obuntu/current/hyprland.conf`, `/usr/share/obuntu/hypr/bindings.conf`, etc.) and **214 keybindings** in **18.4 ms** startup!
   - `foot` connected to `osmund-wm`'s pure-Bloodlang Wayland wire server, negotiated **Server-Side Decorations (`zxdg_decoration_manager_v1`)**, received the built-in XKB GB keymap, mapped (`peak_windows=1`), committed 2 SHM frames, rendered 5 AVX2 SIMD frames (`2.33 ms` avg), and exited with **`rc = 0`**.
2. **Hyprland IPC Socket (`.socket.sock` + `.socket2.sock`):**
   - Verified `j/clients` (exact JSON rects/workspaces/titles/app_ids for all 5 live Wayland clients), `j/version`, `j/mods`, `dispatch togglemod smart-gaps -> ok`, `dispatch togglesplit -> ok`, and `keyword general:gaps_in 6 -> ok`.
3. **First-Party Bloodlang MCP Server (`osmund-wm-mcp`, 686 KB, `libc.so.6` only):**
   - Built with official `blood-lang.org` `mcp` + `mcp.stdio` packages (zero `unsafe`, dual-era `2025-11-25` & `2026-07-28`).
   - Verified live over stdio JSON-RPC against a running 5-client `osmund-wm`: `initialize`, `tools/list` (**11 tools**), `tools/call wm_list_windows`, and `tools/call wm_list_mods` all succeeded (`rc = 0`, `isError: false`).
4. **Visual Framebuffer Verification (`verify-5clients-simd.ppm`):**
   - 1920×1080 P6 PPM dump verified exact Admiralty Dark `#040b1c` background, `#1e3e82` inactive borders, 45° scarlet-to-navy active border gradient (`#c8102e` → `#012169`), and all 5 client SHM pixel surfaces blitted via `std.simd.u32x8` directly from safe linear `std.ReadMap`s (`125` distinct sampled colors).

---

## 3. Honest Apples-to-Apples Caveats & Roadmap to Daily-Driver Hyprland Replacement

What `osmund-wm` `v0.2` achieves today vs what remains for a bare-metal daily-driver Hyprland replacement:

- **Done in v0.2 (Pure Bloodlang, Zero Unsafe):**
  - Native Wayland binary wire server (`wl_compositor`, `wl_subcompositor`, `wl_shm` with linear `std.ReadMap`, `wl_data_device_manager`, `wl_seat` + XKB GB keymap, `wl_output`, `xdg_wm_base`, `zxdg_decoration_manager_v1` SSD, `zwlr_layer_shell_v1`, `zwlr_screencopy_manager_v1`).
  - Zero-alloc BSP/dwindle tiling engine + AVX2 SIMD compositor + Hyprland config/IPC/mod compatibility + first-party Bloodlang MCP server.
- **Next Milestones for Bare-Metal Daily Driving:**
  1. **M1 — Bare-Metal KMS/DRM & GPU Scanout:** Add `libdrm` + `libgbm` + `EGL`/`Vulkan` + `zwp_linux_dmabuf_v1` + explicit sync for zero-copy GPU compositing at 120Hz+ across Intel/NVIDIA hybrid GPUs.
  2. **M2 — `libseat` + `libinput` Hardware Input:** Direct keyboard/touchpad/gesture input with full `xkbcommon` dynamic layout switching.
  3. **M3 — Full Desktop Protocol Suite:** Complete `wl_data_device` clipboard/DND transfer, `ext-session-lock-v1` (lock screen), `ext-idle-notify-v1`, `wp_fractional_scale_v1`, `xdg-activation-v1`, and XWayland bridge.
  4. **M4 — Hot-Reloadable Community Mods (`--emit dylib`):** Use Bloodlang's native `--export-rt` + `--emit dylib` ABI so third-party Bloodlang mods load dynamically with full type & ownership safety.
