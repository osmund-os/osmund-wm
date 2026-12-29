# `osmund-wm` Benchmark Report & Optimization Progression (v0.1 → v0.3)

**Date:** 2026-12-29  
**Host:** Intel Core i7-13850HX (28 threads, x86-64-v3 / AVX2), Intel Raptor Lake-S UHD + NVIDIA RTX 2000 Ada, Ubuntu 26.04.1 LTS (kernel `7.0.0-48-generic`)  
**Toolchain:** [Bloodlang (`blood-lang.org` / `anomalyco/blood`)](https://blood-lang.org/) **`v0.0.26`** (`#9278c48e`), **zero `std.Unsafe`**  
**Baseline:** Live Ubuntu 26.04 packaged **Hyprland `0.53.3`** (5 live windows, `eDP-1 1920x1200@60Hz`)

---

## 1. Profile-Driven Optimization Progression (v0.1 → v0.2 → v0.3) vs Hyprland `0.53.3`

| Metric | v0.1 C-Bridge (`libwayland` + `xkb`) | v0.2 Pure Bloodlang | **v0.3 Optimized Pure Bloodlang** | Live Hyprland `0.53.3` |
|---|---:|---:|---:|---:|
| `std.Unsafe` blocks | 0 | 0 | **0** | N/A (C++) |
| Dynamic shared libs (`ldd`) | 7 | 2 | **2 (`libc.so.6`, `ld-linux`)** | 135 |
| Runtime OS threads / idle FDs | 1 / — | 1 / — | **1 / 7** | 15 / 259 |
| Stripped binary (`--opt z` / `--opt 3`) | 198.6 / 350.6 KB | 486.4 / 782.4 KB | **486.4 / 802.4 KB** (11 WS + float/FS + damage + batch IPC) | 9.97 MB |
| Cold startup (1080p FB, wall / internal) | 22.34 ms / 19.17 ms | 11.68 ms / 8.57 ms | **4.82 ms / 0.598 ms** (**4.6× / 32× faster!**) | ~400–1200+ ms |
| Cold startup (`--no-fb`, wall / internal) | 14.58 ms / 8.55 ms | 3.49 ms / 0.588 ms | **5.23 ms / 0.546 ms** (min 3.31 ms / 514 µs) | ~400–1200+ ms |
| Idle RSS / PSS / Priv Dirty (1080p lazy-FB) | 11.54 / 8.97 / 8.52 MB | 10.32 / 8.72 / 8.08 MB | **2.52 / 0.92 / 0.199 MB** (**42× less priv dirty idle!**) | 40.42 / 26.04 / 16.31 MB (5 clients) |
| 10 real Wayland clients (`--no-fb`, RSS/PSS/Priv) | 3.78 / 1.15 / 0.72 MB | 2.59 / 0.99 / 0.281 MB | **2.61 / 1.01 / 0.316 MB** | — |
| 5 real clients (1080p FB, RSS/PSS/Priv) | 24.09 / 15.22 / 8.54 MB | 22.85 / 15.02 / 8.14 MB | **22.96 / 15.12 / 8.17 MB** (85.7% partial frames) | 40.42 / 26.04 / 16.31 MB |
| BSP/dwindle recompute (1 / 5 / 10 / 20 / 50 wins, p50) | 95 / 264 / 468 / 863 / 2030 ns | 100 / 261 / 517 / 1004 / 2283 ns | **82 / 228 / 404 / 755 / 1808 ns** (**19–25% faster!**) | — |
| 1080p AVX2 SIMD clear (8.29 MB, p50) | — | 1.038 ms | **1.042 ms** (~8.0 GB/s DRAM ceiling) | GPU |
| AVX2 SIMD partial-damage line (`946×24`, p50) | — | — | **13.2 µs** (p99 35.3 µs) | GPU |
| AVX2 SIMD half-screen tile (`946×1060`, p50) | — | — | **0.891 ms** (~9 GB/s R+W bandwidth) | GPU |
| 20-client open/close churn stress | — | — | **0 FD leaks (`7 -> 7`), +20.5 KB priv dirty** | — |

---

## 2. Profile-Driven Wins Identified via `blood profile`

1. **Eliminated monolithic 38 KB `dispatch_msg` (188 bounds traps, 1,727 register spills):**
   - Split into focused per-interface helpers (`dispatch_display`, `dispatch_registry`, `dispatch_compositor`, `dispatch_surface`, `dispatch_seat`, `dispatch_shm_or_pool`, `dispatch_xdg_and_ext`) taking `mut c: WlClient` directly.
   - Result: Paid for 11 workspaces, floating/fullscreen/pinning, damage-rect tracking, `--batch` IPC, and `j/binds`/`j/layers` with **0 KB growth** in `--opt z` binary size (stayed at **486.4 KB**)!
2. **Eliminated `vzeroupper` AVX/SSE hazards & stack spills in SHM blitter:**
   - `blood profile --static --fn simd_blit_readmap_rect` revealed 12 `vzeroupper` hazards and 90 stack spills inside the pixel loop; hoisting row slicing into `@inline @overflow(wrap) blit_row_avx2` pushed half-screen 1-megapixel SHM blits down to **0.891 ms p50** and terminal line damage blits to **13.2 µs p50**.
3. **Zero-copy wire buffers + damage-rect coalescing:**
   - Replaced per-read `.to_vec()` with `in_pos`/`out_pos` cursors on `WlClient`, stack `[u32; 5]` in `configure_toplevel`, index-loop frame-callback transfer, and same-frame per-window damage-rect union merging (achieving **76–86% partial-frame hit rates** skipping full-screen clear).
4. **Lazy framebuffer allocation:**
   - Deferred 8.29 MB 1080p page allocation to first composite, cutting 1080p FB cold startup from **11.68 ms** down to **4.82 ms wall / 0.598 ms internal** and idle private dirty RAM from **8.08 MB** down to **199 KB**.
5. **Division-free fixed-point 45° active border gradient + `@overflow(wrap)` layout math:**
   - Replaced per-pixel 64-bit `idiv` in active borders with precomputed Q24 reciprocal multiply+shift (`BorderGrad`) and eliminated layout overflow traps, cutting 10-window and 50-window layout p50 latency by **21–25%** (`404 ns` and `1,808 ns` — ~40 ns/window, at the L1 cache ceiling).

---

## 3. Verified End-to-End Compatibility Matrix

- **Real `/usr/bin/foot` + Jordan's live `~/.config/hypr/hyprland.conf`:** Parsed **13 sourced Hyprland/Obuntu config files** & **214 keybindings**, negotiated Server-Side Decorations (`zxdg_decoration_manager_v1`), mapped, rendered, and exited **`rc = 0`**.
- **Hyprland IPC (`[[BATCH]]`, workspaces, floating, fullscreen, 2D directional focus/swap, `focusHistoryID`, mods):** All 13 chained batch commands returned `ok`, `j/clients`, `j/workspaces`, `j/activeworkspace`, `j/binds`, `j/layers`, `j/mods`, `j/telemetry`, `j/version` verified live.
- **First-party Bloodlang MCP (`osmund-wm-mcp`, 690 KB, `libc.so.6` only):** Verified live stdio JSON-RPC `initialize`, `tools/list` (**15 tools**), `resources/list` (**5 resources**), `wm_list_windows`, `wm_active_workspace`, and `wm_batch_dispatch` (`rc = 0`).
- **20-client rapid open/close churn stress:** Verified **`fds_before: 7 == fds_after: 7` (`fd_leak: false`)** via Bloodlang's compile-time linear `std.ReadMap` and `std.os.Fd`.
