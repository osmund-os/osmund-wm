# `osmund-wm` — Full Hyprland Port in Pure Zero-Unsafe Bloodlang

**`osmund-wm`** is a standalone, zero-`unsafe`, pure **[Bloodlang](https://blood-lang.org/)** (`v0.0.26`) Wayland compositor implementing Hyprland 0.53.x — complete with 39 Wayland protocols, BSP/Dwindle & Master-Stack layouts, tabbed window groups, cubic-bezier animations, AVX2 alpha/rounded compositing, headless/nested-Wayland/bare-metal-DRM+evdev backends, real `/usr/bin/hyprctl` & `.socket2.sock` compatibility, existing `~/.config/hypr/hyprland.conf` + Obuntu mod support, and a first-party Bloodlang MCP server (`osmund-wm-mcp`).

- **Zero `std.Unsafe`** across 100% of Bloodlang source code (CI-enforced).
- **Zero third-party shared libraries** (`ldd` links **only `libc.so.6` and `ld-linux-x86-64.so.2`** — 2 libraries vs Hyprland's 135; no `libwayland`, `wlroots`, `aquamarine`, `libdrm`, `libinput`, `libxkbcommon`, or `pcre2`).
- **686 KB (`--opt z`) / 1.04 MB (`--opt 3`)** binary size vs Hyprland's **9.97 MB** (**9.5×–14.9× smaller**).
- **2.20 ms cold startup** (446 µs internal), **1.16 MB idle PSS** (252 KB private dirty), **58–1,275 ns zero-allocation layout recompute**, **5.16 µs AVX2 partial-damage blit**, and **0 FD leaks** on 20-client churn.
- Verified live with real **`/usr/bin/hyprctl`**, **`/usr/bin/foot`**, **`/usr/bin/grim`**, **`/usr/bin/wl-copy` / `/usr/bin/wl-paste`**, **`/usr/bin/fuzzel`**, nested **`osmund-wm --backend wayland`**, and **`~/.config/hypr/hyprland.conf`**.

---

## Architecture

| Module | Purpose |
| --- | --- |
| `wm/src/wl_wire.blood` & `wm/src/wl_server.blood` | 100% pure Bloodlang Wayland binary wire protocol & 39-global server (Wayland core, XDG shell/decorations/activation/output, `zwlr_layer_shell_v1`, real `zwlr_screencopy_manager_v1` with ref-counted linear `std.ReadMap` SHM pools, zero-copy `SCM_RIGHTS` clipboard across `wl_data_device`/`zwlr_data_control`/`ext_data_control`, `wp_fractional_scale_v1`, `wp_single_pixel_buffer_v1`, `ext_session_lock_v1`, `zwlr_virtual_pointer`/`zwp_virtual_keyboard`, Hyprland extensions). |
| `wm/src/layout.blood` | `@budget(max_heap_allocs: 0)` proven **BSP/Dwindle** (`DwindleTree`) & **Master-Stack** (`MasterLayout`) engines + **Tabbed Window Groups** (`WindowGroup`), 2D directional focus/swap (`l/r/u/d`). |
| `wm/src/regex.blood` & `wm/src/hypr_config.blood` | Pure Bloodlang DoS-safe regex matcher + full Hyprland 0.53 config parser (`windowrule { ... }`, `layerrule { ... }`, `windowrulev2`, recursive `source = ...`, `$var`, `monitor`, `env`, `workspace`, `exec-once`, `bind`/`bindl`/`binde`/`bindr`/`bindm`/`submap`, `dwindle`, `master`, `animations`, `decoration`, `group { groupbar }`, `input`). |
| `wm/src/mods.blood` & `wm/src/theme.blood` | Full Hyprland rule pipeline (`monitor_w*F`/`monitor_h*F` math) + composable safe Bloodlang mods (`smart-gaps`, `auto-ssd`, `focus-history`, `animations`, `group-tabs`) + OSmund Admiralty Dark & White Cliffs of Dover Chalk palettes with division-free Q24 gradient borders. |
| `wm/src/anim.blood` & `wm/src/render.blood` | 120 Hz VFR cubic-bezier animation engine + 4×-unrolled AVX2 `u32x8` clear, hybrid AVX2 `.all()` + division-free `div255` Porter-Duff `SrcOver` alpha blender, rounded gradient borders, `groupbar` strips, and software cursor. |
| `wm/src/input.blood` & `wm/src/backend.blood` | Linux evdev keycode/modifier/keybind matcher + unified `Headless`, pure-Bloodlang `NestedWayland` client, and direct Linux kernel `DrmKms` + `evdev` backends. |
| `wm/src/compositor.blood`, `wm/src/hypr_ipc.blood`, `wm/src/main.blood` | Multi-monitor + layer-shell exclusive-zone compositor state machine, single-threaded `epoll` event loop, real `/usr/bin/hyprctl` IPC + `.socket2.sock` live events. |
| `wm/csrc/scm_rights.c` & `wm/src/os_unix.blood` | Minimal `libc`-only POSIX + Linux kernel UAPI shim (`SCM_RIGHTS`, `SO_PEERCRED`, `memfd_create`, `spawn`, direct `DRM_IOCTL_MODE_*`, `evdev` read). |
| `wm_mcp/src/main.blood` | First-party Bloodlang `mcp` + `mcp.stdio` server (`21` tools, `7` resources). |

---

## Quick Start

```bash
# Build & verify everything (requires Bloodlang v0.0.26 in PATH)
make check lint test build build-optz build-mcp

# Run nested safely inside an existing Wayland desktop (Hyprland/Sway/GNOME):
./build/osmund-wm --backend wayland --width 1280 --height 720 --config ~/.config/hypr/hyprland.conf

# Run bare-metal on a Linux TTY via direct DRM/KMS + evdev:
./build/osmund-wm --backend drm --config ~/.config/hypr/hyprland.conf --run-exec-once

# Run headless for CI / remote / benchmarking:
./build/osmund-wm --backend headless --socket wayland-osmund --config ~/.config/hypr/hyprland.conf

# Control live via standard system hyprctl OR first-party Bloodlang MCP:
HYPRLAND_INSTANCE_SIGNATURE=<sig> hyprctl -j clients
HYPRLAND_INSTANCE_SIGNATURE=<sig> ./build/osmund-wm-mcp
```

See [`BENCHMARK.md`](BENCHMARK.md) for complete head-to-head numbers and real-app verification results, and [`GOAL.md`](GOAL.md) for the completed v1.0 milestone checklist.

## License

MIT — see [`LICENSE`](LICENSE).
