#!/usr/bin/env python3
"""Draws one scene with the CPU and the GPU renderer and compares the screenshots.

The scene covers buffer transforms, viewport crops, buffer scales, fractional output scale, translucency, rounded
borders, dimming, single-pixel buffers, and backdrop blur with its shadow. Dmabufs and tab bars are not covered.
Exits 77 (skipped) when the requested GPU renderer is not available.
Usage: gpu_parity.py [path/to/osmund-wm] [gpu|software] [output directory]
"""
import array
import json
import os
import re
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from explicit_sync_e2e import Client  # noqa: E402

WM = sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parent.parent / "build" / "osmund-wm")
KIND = sys.argv[2] if len(sys.argv) > 2 else "software"
OUT = Path(sys.argv[3]) if len(sys.argv) > 3 else None
W, H = 1280, 800
CONF = """
general {
    layout = freedom
    border_size = 3
}
decoration {
    rounding = 14
    dim_inactive = true
    dim_strength = 0.2
    blur {
        enabled = true
        size = 6
        passes = 2
    }
    shadow {
        enabled = true
    }
}
animations {
    enabled = false
}
layerrule = blur, glass
"""


class Painter(Client):
    """A client that maps shm windows with chosen content and surface state."""

    def setup(self) -> None:
        self.comp = self.bind("wl_compositor", 4)
        self.shm = self.bind("wl_shm", 1)
        self.base = self.bind("xdg_wm_base", 1)
        self.vp = self.bind("wp_viewporter", 1)
        self.layer = self.bind("zwlr_layer_shell_v1", 1)

    def shm_buffer(self, w: int, h: int, fmt: int, px) -> int:
        data = array.array("I", (px(x, y) for y in range(h) for x in range(w))).tobytes()
        fd = os.memfd_create("px")
        os.write(fd, data)
        pool, buf = self.new(), self.new()
        self.req(self.shm, 0, struct.pack("<Ii", pool, len(data)), fd)
        self.req(pool, 0, struct.pack("<IiiiiI", buf, 0, w, h, w * 4, fmt))
        os.close(fd)
        return buf

    def show(self, surf: int, buf: int, w: int, h: int, scale=1, transform=0, src=None, dst=None) -> None:
        if scale != 1:
            self.req(surf, 8, struct.pack("<i", scale))
        if transform:
            self.req(surf, 7, struct.pack("<i", transform))
        if src or dst:
            v = self.new()
            self.req(self.vp, 1, struct.pack("<II", v, surf))
            if src:
                self.req(v, 1, struct.pack("<iiii", *(int(c * 256) for c in src)))
            if dst:
                self.req(v, 2, struct.pack("<ii", *dst))
        self.req(surf, 1, struct.pack("<Iii", buf, 0, 0))
        self.req(surf, 2, struct.pack("<iiii", 0, 0, w, h))
        self.req(surf, 6)
        self.roundtrip()

    def configured(self, obj: int) -> bytes:
        while not (b := next((b for o, op, b in self.events if o == obj and op == 0), None)):
            assert self.pump(), "never configured"
        return b

    def toplevel(self) -> int:
        surf, xs, top = self.new(), self.new(), self.new()
        self.req(self.comp, 0, struct.pack("<I", surf))
        self.req(self.base, 2, struct.pack("<II", xs, surf))
        self.req(xs, 1, struct.pack("<I", top))
        self.req(surf, 6)
        self.req(xs, 4, self.configured(xs))
        return surf

    def panel(self, w: int, h: int) -> int:
        surf, ls = self.new(), self.new()
        self.req(self.comp, 0, struct.pack("<I", surf))
        ns = b"glass\0\0\0"
        self.req(self.layer, 0, struct.pack("<IIIII", ls, surf, 0, 2, 6) + ns)
        self.req(ls, 0, struct.pack("<II", w, h))
        self.req(surf, 6)
        self.req(ls, 6, self.configured(ls)[:4])
        return surf


def pattern(x: int, y: int) -> int:
    """Asymmetric, so a wrong transform, crop or channel order shows up."""
    if x < 24 and y < 12:
        return 0xFFFF0000
    grid = 0x40 if (x // 16 + y // 16) % 2 else 0
    return 0xFF000000 | (min(x, 255) << 16) | (min(y, 255) << 8) | grid


def glass(x: int, y: int) -> int:
    a = 60 + x % 80
    return (a << 24) | (a // 2 << 16) | (a // 3 << 8) | a


def capture(kind: str, out: Path) -> dict | None:
    with tempfile.TemporaryDirectory(prefix="osw_gpu_") as rt:
        os.chmod(rt, 0o700)
        conf = Path(rt) / "hypr.conf"
        conf.write_text(CONF)
        env = {k: v for k, v in os.environ.items() if k not in ("WAYLAND_DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE")}
        env.update(XDG_RUNTIME_DIR=rt, HOME=rt)
        wm = subprocess.Popen(
            [WM, "--backend", "headless", "--renderer", kind, "--width", str(W), "--height", str(H), "--scale", "1.25", "--config", str(conf)],
            env=env, stdout=subprocess.PIPE, text=True,
        )
        try:
            ready = wm.stdout.readline()
            path = re.search(r"ipc=(\S*)", ready).group(1)
            sock = re.search(r"socket=(\S*)", ready).group(1)

            def ipc(cmd: str) -> str:
                s = socket.socket(socket.AF_UNIX)
                s.settimeout(10)
                s.connect(path)
                s.sendall(cmd.encode())
                data = b""
                while chunk := s.recv(65536):
                    data += chunk
                return data.decode()

            if kind != "cpu" and json.loads(ipc("j/telemetry"))["renderer"] == "cpu":
                return None
            c = Painter(f"{rt}/{sock}")
            c.setup()
            cases = [
                dict(w=250, h=150),
                dict(w=500, h=300, scale=2),
                dict(w=150, h=250, transform=1),
                dict(w=250, h=150, transform=2),
                dict(w=150, h=250, transform=7),
                dict(w=200, h=120, src=(20, 10, 100, 60), dst=(250, 150)),
                dict(w=313, h=188, dst=(250, 150)),
                dict(w=250, h=150, argb=True),
                dict(w=1, h=1, dst=(250, 150), argb=True),
            ]
            for i, k in enumerate(cases):
                k = dict(k)
                argb = k.pop("argb", False)
                surf = c.toplevel()
                wid = json.loads(ipc("j/clients"))[-1]["address"]
                x, y = 8 + (i % 4) * 254, 40 + (i // 4) * 190
                now = next(w for w in json.loads(ipc("j/clients")) if w["address"] == wid)
                ipc(f"dispatch focuswindow address:{wid}")
                ipc(f"dispatch resizeactive {256 - now['size'][0]} {156 - now['size'][1]}")
                ipc(f"dispatch moveactive {x - now['at'][0]} {y - now['at'][1]}")
                c.show(surf, c.shm_buffer(k["w"], k["h"], 0 if argb else 1, glass if argb else pattern), **k)
            panel = c.panel(420, 260)
            c.show(panel, c.shm_buffer(420, 260, 0, glass), 420, 260)
            time.sleep(0.3)
            subprocess.run(["grim", "-t", "ppm", str(out)], env={**env, "WAYLAND_DISPLAY": sock}, check=True, timeout=15)
            return json.loads(ipc("j/telemetry"))
        finally:
            wm.send_signal(signal.SIGTERM)
            wm.wait(8)


def read_ppm(p: Path) -> tuple[int, int, bytes]:
    data = p.read_bytes()
    m = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\s", data)
    return int(m[1]), int(m[2]), data[m.end():]


def write_png(p: Path, w: int, h: int, rgb: bytes) -> None:
    rows = b"".join(b"\0" + rgb[y * w * 3 : (y + 1) * w * 3] for y in range(h))
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))  # noqa: E731
    p.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b""))


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        a, b = Path(td) / "cpu.ppm", Path(td) / "gpu.ppm"
        info = capture(KIND, b)
        if info is None:
            print(f"SKIP: the {KIND} renderer is not available")
            return 77
        capture("cpu", a)
        w, h, cpu = read_ppm(a)
        _, _, gpu = read_ppm(b)
    diffs = [max(abs(cpu[i] - gpu[i]), abs(cpu[i + 1] - gpu[i + 1]), abs(cpu[i + 2] - gpu[i + 2])) for i in range(0, len(cpu), 3)]
    mean, far = sum(diffs) / len(diffs), sum(d > 16 for d in diffs) / len(diffs)
    if OUT:
        OUT.mkdir(parents=True, exist_ok=True)
        write_png(OUT / "cpu.png", w, h, cpu)
        write_png(OUT / f"{KIND}.png", w, h, gpu)
        write_png(OUT / f"{KIND}-diff.png", w, h, bytes(min(255, d * 8) for d in diffs for _ in range(3)))
    ok = len(set(cpu)) > 100 and mean < 1.0 and far < 0.005
    print(f"{'PASS' if ok else 'FAIL'} {info['renderer']}: mean difference {mean:.3f}/255, {far * 100:.3f}% of pixels differ by more than 16")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
