# `osmund-wm` — Zero-Unsafe Pure-Bloodlang Wayland Compositor (Hyprland Rewrite)

A minimal, zero-GC, **zero-`unsafe`** Wayland tiling compositor written in **[Bloodlang](https://blood-lang.org/)** (`v0.0.26`), engineered to rewrite Hyprland's core compositor, protocol server, IPC, config/mod compatibility, and AI/MCP control plane with extreme speed and minimal footprint.

- **Zero `std.Unsafe`** across 100% of the Bloodlang codebase.
- **Zero third-party shared libraries:** No `libwayland-server`, no `libwayland-client`, no `libxkbcommon`, no `libffi`, no Pango/Cairo/Abseil. `ldd build/osmund-wm` links **only `libc.so.6`** (vs Hyprland's **135 shared libraries**).
- **100% Pure Bloodlang Wayland Binary Wire Server** ([wm/src/wl_wire.blood](wm/src/wl_wire.blood), [wm/src/wl_server.blood](wm/src/wl_server.blood)):
  - `wl_display`, `wl_registry`, `wl_callback`, `wl_compositor` v4, `wl_subcompositor` v1, `wl_shm` v1 (backed by compile-time linear `std.ReadMap` — guaranteed zero mmap leaks!), `wl_data_device_manager` v3, `wl_seat` v5 (built-in valid XKB v1 GB keymap), `wl_output` v2, `xdg_wm_base` v2 (`xdg_surface`, `xdg_toplevel`, `xdg_positioner`, `xdg_popup`), **`zxdg_decoration_manager_v1`** (Server-Side Decorations), **`zwlr_layer_shell_v1`** (Quickshell / waybar / mako / fuzzel), and **`zwlr_screencopy_manager_v1`**.
  - Only a 70-line POSIX `libc`-only shim ([wm/csrc/scm_rights.c](wm/csrc/scm_rights.c)) for `SCM_RIGHTS` fd passing (`recvmsg`/`sendmsg`) and `memfd_create` until Bloodlang's `std.os` exposes `SCM_RIGHTS` directly.
- **AVX2 256-bit SIMD Compositor (`std.simd.u32x8`)** + compiler-verified `@budget(max_heap_allocs: 0)` BSP/dwindle tiling engine with generational `(index, gen)` slot handles.
- **Existing Hyprland / Obuntu Mod Compatibility:**
  - Parses real `~/.config/hypr/hyprland.conf` recursively (`source = ...`, `$var` substitution, `general`, `decoration`, `input`, `bind`/`bindl`/`binde` with `# @desc:` metadata, `windowrule`/`windowrulev2`, `exec-once`) — verified loading 13 live Obuntu config files & 214 keybindings in 18.4 ms.
  - Exposes live Hyprland-compatible IPC sockets (`$XDG_RUNTIME_DIR/hypr/<sig>/.socket.sock` and `.socket2.sock` event stream) supporting `j/clients`, `j/activewindow`, `j/workspaces`, `j/monitors`, `j/version`, `j/mods`, `j/telemetry`, `dispatch`, `keyword`, and `reload`.
  - Built-in safe Bloodlang Mod engine ([wm/src/mods.blood](wm/src/mods.blood)): `hypr-window-rules`, `smart-gaps`, `auto-ssd`, and `focus-history`.
- **First-Party Bloodlang MCP Server (`osmund-wm-mcp`):** Built on `https://blood-lang.org/`'s zero-unsafe `mcp` + `mcp.stdio` packages (dual-era MCP `2025-11-25` & `2026-07-28`), exposing 11 live compositor tools and 3 state resources over stdio JSON-RPC.

---

## Measured Benchmarks vs Live Hyprland `0.53.3` (Ubuntu 26.04.1 LTS, i7-13850HX)

See **[BENCHMARK.md](BENCHMARK.md)** for full methodology, caveats, and raw numbers.

| Metric | `osmund-wm` (Pure Bloodlang) | Live Hyprland `0.53.3` | Improvement |
|---|---:|---:|---:|
| Stripped binary (`--opt z` / `--opt 3`) | **486 KB** / **782 KB** | 9.97 MB | **13× – 20.5× smaller** |
| Dynamic shared libraries (`ldd`) | **2** (`libc.so.6` + `ld-linux`) | 135 | **67.5× fewer** |
| Runtime OS threads | **1** | 15 | **15× fewer** |
| Cold startup (`--no-fb`, 10 runs) | **3.49 ms** wall (**0.59 ms** internal) | ~400–1200+ ms | **>100× faster** |
| Cold startup (1080p AVX2 FB, 10 runs) | **11.68 ms** wall (**8.57 ms** internal) | ~400–1200+ ms | **>35× faster** |
| Idle memory (`--no-fb`) | **0.86 MB PSS** / **172 KB priv dirty** | 24.5–30.4 MB PSS / 16.9–17.5 MB priv dirty | **~28×–100× lower** |
| 10 real Wayland clients (`--no-fb`) | **0.99 MB PSS** / **288 KB priv dirty** | — | **~11 KB/client** |
| 5 real clients (1080p AVX2 SW FB) | **15.02 MB PSS** / **8.14 MB priv dirty** | 24.53 MB PSS / 16.93 MB priv dirty | **2.1× lower priv dirty** |
| BSP/dwindle layout recompute (5 / 10 / 50 wins) | **0.261 µs** / **0.517 µs** / **2.283 µs** (p50) | — | Zero-alloc proven |
| 1080p AVX2 SIMD clear (2.07M px) | **1.038 ms** p50 (~8 GB/s, 1 thread) | GPU | Pure safe Bloodlang |
| Real `/usr/bin/foot` + 13 Hyprland configs | **Pass (`rc = 0`, 214 binds, SSD active)** | Pass | Full wire parity |
| First-party Bloodlang MCP (`osmund-wm-mcp`) | **Pass (`rc = 0`, 11 tools, 686 KB, `libc` only)** | External tool needed | Built-in |

---

## Quick Start

### Prerequisites
- Linux x86-64 (glibc 2.27+, Clang 16+)
- [Bloodlang `v0.0.26`](https://blood-lang.org/) (`curl -fsSL https://blood-lang.org/install.sh | sh`)

### Build, Test & Benchmark

```bash
# Typecheck, lint, and run all unit + @budget(max_heap_allocs: 0) tests
make check lint test

# Build release compositor (--opt 3 and --opt z) + Bloodlang MCP server
make build build-optz build-mcp

# Run the compositor with your existing Hyprland/Obuntu config (safe headless mode)
./build/osmund-wm --config ~/.config/hypr/hyprland.conf --stats-json

# Run pure-Bloodlang layout & AVX2 SIMD microbenchmarks
./build/osmund-wm --bench-layout 10000
./build/osmund-wm --bench-simd 500

# Run the full head-to-head E2E + benchmark suite (requires libwayland-dev & wayland-protocols for bench client)
make client && python3 bench/run_benchmark.py
```

### Connecting AI Agents via `osmund-wm-mcp`

Point any MCP client (Claude, Codex, T3 Code, OSmund MCP) at `build/osmund-wm-mcp` with `OSMUND_WM_IPC` (or `HYPRLAND_INSTANCE_SIGNATURE`) set:

```json
{
  "mcpServers": {
    "osmund-wm": {
      "command": "/path/to/osmund-wm/build/osmund-wm-mcp",
      "env": {
        "OSMUND_WM_IPC": "/run/user/1000/hypr/<instance-sig>/.socket.sock"
      }
    }
  }
}
```

Available MCP tools: `wm_list_windows`, `wm_active_window`, `wm_list_workspaces`, `wm_list_monitors`, `wm_list_mods`, `wm_telemetry`, `wm_reload_config`, `wm_dispatch`, `wm_set_theme`, `wm_toggle_mod`, `wm_set_keyword`.

## License

MIT — see [LICENSE](LICENSE).
