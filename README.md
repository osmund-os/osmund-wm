# `osmund-wm` — Full Cross-Platform Hyprland Port in Pure Zero-Unsafe Bloodlang (Linux & Windows)

**`osmund-wm`** is a standalone, zero-`unsafe`, pure **[Bloodlang](https://blood-lang.org/)** (`v0.0.26`) Hyprland 0.53.x tiling window manager running natively on **BOTH Linux AND Windows 10/11** from a single shared pure-Bloodlang core (`wm_core`):

- **Linux (`osmund-wm`)**: Full 39-protocol Wayland compositor (headless, nested Wayland, bare-metal DRM/KMS + evdev), zero third-party shared libraries (`libc.so.6` + `ld-linux` only), **698 KB (`--opt z`)**, **1.10 ms cold start**, **1.20 MB idle PSS**, **0.98 ms 5-client 1080p AVX2 frame**, **537 µs 13-file `hyprland.conf` load**, verified live with `/usr/bin/hyprctl`, `/usr/bin/foot`, `/usr/bin/grim`, `/usr/bin/wl-copy`/`wl-paste`, `/usr/bin/fuzzel`, and nested `osmund-wm`.
- **Windows (`osmund-wm-win.exe`)**: Native Win32 + DWM tiling window manager (`user32`, `dwmapi`, `gdi32`, `shell32`, `ws2_32` only — zero third-party DLLs), **346.5 KB (`--opt z`) / 478.5 KB (`--opt 3`)**, **2.67 MB Private Bytes**, **4.71 ms internal startup**, **100–1,400 ns zero-alloc layout**, native Windows 11 DWM Admiralty Dark / Dover Chalk border colors & rounded corners, multi-monitor `rcWork`, global hotkeys, 16 workspaces, and loopback TCP Hyprland IPC.
- **Cross-Platform MCP (`osmund-wm-mcp` / `osmund-wm-mcp.exe`)**: First-party Bloodlang `mcp` + `mcp.stdio` server (**21 tools, 7 resources**) supporting both Linux `AF_UNIX` sockets and Windows/Linux TCP loopback (`594 KB` on Windows, `706 KB` on Linux).
- **Zero `std.Unsafe`** across 100% of Bloodlang source code (`wm_core`, `wm`, `wm_win`, `wm_mcp`), CI-enforced on both `ubuntu-latest` and `windows-latest`.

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
