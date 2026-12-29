# `osmund-wm` — Zero-Unsafe Pure-Bloodlang Wayland Compositor (Hyprland Rewrite)

A minimal, zero-GC, **zero-`unsafe`** Wayland tiling compositor written in **[Bloodlang](https://blood-lang.org/)** (`v0.0.26`), engineered to rewrite Hyprland's core compositor, protocol server, multi-workspace tiling engine, IPC, config/mod compatibility, and AI/MCP control plane with extreme speed and minimal footprint.

- **Zero `std.Unsafe`** across 100% of the Bloodlang codebase (enforced in CI).
- **Zero third-party shared libraries:** No `libwayland-server`, no `libwayland-client`, no `libxkbcommon`, no `libffi`, no Pango/Cairo/Abseil. `ldd build/osmund-wm` and `ldd build/osmund-wm-mcp` link **only `libc.so.6`** (vs Hyprland's **135 shared libraries**).
- **100% Pure Bloodlang Wayland Binary Wire Server** ([wm/src/wl_wire.blood](wm/src/wl_wire.blood), [wm/src/wl_server.blood](wm/src/wl_server.blood)):
  - Modular per-interface dispatch, zero-copy `in_pos`/`out_pos` ring cursors, stack `[u32; 5]` configure states, linear `std.ReadMap` SHM pools (compile-time guaranteed zero mmap/FD leaks — proven across 20-client churn stress test: `7 -> 7` open FDs!), and per-surface damage bounding-box tracking.
  - Supports `wl_display`, `wl_registry`, `wl_callback`, `wl_compositor` v4, `wl_subcompositor` v1, `wl_shm` v1, `wl_data_device_manager` v3, `wl_seat` v5 (built-in valid XKB v1 GB keymap), `wl_output` v2, `xdg_wm_base` v2, **`zxdg_decoration_manager_v1`** (Server-Side Decorations), **`zwlr_layer_shell_v1`** (Quickshell / waybar / mako / fuzzel), and **`zwlr_screencopy_manager_v1`**.
  - Only a 70-line POSIX `libc`-only shim ([wm/csrc/scm_rights.c](wm/csrc/scm_rights.c)) for `SCM_RIGHTS` fd passing (`recvmsg`/`sendmsg`) and `memfd_create`.
- **Damage-Tracked AVX2 SIMD Compositor & Zero-Alloc Layout Engine:**
  - Lazy 1080p framebuffer allocation (**4.82 ms wall / 0.598 ms internal cold startup** even with FB enabled).
  - Row-sliced AVX2 `std.simd.u32x8` SHM blit (**13.2 µs** terminal line partial-damage blit; **0.891 ms** half-screen 1-megapixel blit) + same-frame per-window damage coalescing (76–86% partial-frame hit rate) + division-free fixed-point 45° active border gradient.
  - **11 independent workspaces** (`1..=10` + special scratchpad `0`) with `@budget(max_heap_allocs: 0)` zero-alloc BSP/dwindle trees (**0.082 µs / 0.228 µs / 0.404 µs / 1.808 µs** for 1/5/10/50 windows), 2D geometric `movefocus l|r|u|d` & `swapwindow l|r|u|d`, floating, fullscreen, and pinned windows.
- **Existing Hyprland / Obuntu Mod Compatibility:**
  - Parses real `~/.config/hypr/hyprland.conf` recursively (`source = ...`, `$var`, `general`, `decoration`, `input`, `bind`/`bindl`/`binde`, `windowrulev2` + Hyprland 0.53+ `windowrule match:class`, `exec-once`) — verified loading **13 live Obuntu config files & 214 keybindings**.
  - Live Hyprland IPC sockets (`.socket.sock` + `.socket2.sock`) supporting `[[BATCH]]`, `j/clients` (with `focusHistoryID`, `floating`, `fullscreen`, `pinned`), `j/activewindow`, `j/workspaces`, `j/activeworkspace`, `j/monitors`, `j/binds`, `j/layers`, `j/mods`, `j/telemetry`, `dispatch`, `keyword`, and `reload`.
  - Safe Bloodlang Mod engine ([wm/src/mods.blood](wm/src/mods.blood)): `hypr-window-rules`, `smart-gaps`, `auto-ssd`, and `focus-history`.
- **First-Party Bloodlang MCP Server (`osmund-wm-mcp`):** Built on `https://blood-lang.org/`'s zero-unsafe `mcp` + `mcp.stdio` packages (dual-era MCP `2025-11-25` & `2026-07-28`), exposing **15 live tools** and **5 state resources** over stdio JSON-RPC.

---

## Measured Benchmarks vs Live Hyprland `0.53.3` (Ubuntu 26.04.1 LTS, i7-13850HX)

See **[BENCHMARK.md](BENCHMARK.md)** for full methodology, v0.1 → v0.2 → v0.3 progression, and caveats.

| Metric | `osmund-wm` v0.3 (Pure Bloodlang) | Live Hyprland `0.53.3` | Ratio |
|---|---:|---:|---:|
| Stripped binary (`--opt z` / `--opt 3`) | **486 KB** / **802 KB** | 9.97 MB | **12.4× – 20.5× smaller** |
| Dynamic shared libraries (`ldd`) | **2** (`libc.so.6` + `ld-linux`) | 135 | **67.5× fewer** |
| Runtime OS threads / Open FDs (idle) | **1 thread / 7 FDs** | 15 threads / 259 FDs | **15× / 37× fewer** |
| Cold startup (1080p lazy-FB, 10 runs) | **4.82 ms** wall (**0.598 ms** internal) | ~400–1200+ ms | **>80× faster** |
| Idle memory (both `--no-fb` & lazy-FB) | **0.88–0.92 MB PSS** / **199 KB priv dirty** | 26.04 MB PSS / 16.31 MB priv dirty | **~29× / 82× lower** |
| 10 real Wayland clients (`--no-fb`) | **1.01 MB PSS** / **316 KB priv dirty** | — | **~12 KB/client** |
| BSP/dwindle recompute (1 / 5 / 10 / 50 wins) | **0.082 / 0.228 / 0.404 / 1.808 µs** (p50) | — | Zero-alloc proven |
| AVX2 SIMD partial-damage line (`946×24`) | **13.2 µs** p50 | GPU | 1,260× inside 60Hz |
| AVX2 SIMD half-screen tile (`946×1060`) | **0.891 ms** p50 (~9 GB/s R+W) | GPU | Pure safe Bloodlang |
| 20-client open/close churn stress | **0 FD leaks (`7 -> 7`)**, +20.5 KB delta | — | Linear-type proven |
| Real `/usr/bin/foot` + 13 Hyprland configs | **Pass (`rc = 0`, 214 binds, SSD active)** | Pass | Full wire parity |
| First-party Bloodlang MCP (`osmund-wm-mcp`) | **Pass (`rc = 0`, 15 tools, 5 resources, 690 KB)** | External | Built-in |

---

## Quick Start

```bash
# Typecheck, lint (0 findings), and run all unit + zero-alloc @budget tests
make check lint test

# Build release compositor (--opt 3 and --opt z) + Bloodlang MCP server
make build build-optz build-mcp

# Run with existing Hyprland/Obuntu config
./build/osmund-wm --config ~/.config/hypr/hyprland.conf --stats-json

# Microbenchmarks (layout, 1080p AVX2 clear, AVX2 partial-damage blit)
./build/osmund-wm --bench-layout 10000
./build/osmund-wm --bench-simd 500
./build/osmund-wm --bench-damage 1000

# Full head-to-head E2E, Hyprland parity, MCP, and 20-client churn stress suite
make client && python3 bench/run_benchmark.py
```

## License

MIT — see [LICENSE](LICENSE).
