#!/usr/bin/env python3
"""What a phone's shell draws, on a hidden screen: full-screen and edge panels from shm buffers at the physical size,
captured with grim. Also the empty background, half-transparent pixels, and a panel that changes after it was captured.

Usage: panels_e2e.py [path/to/osmund-wm]
"""
import array
import os
import re
import signal
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gpu_parity import Painter  # noqa: E402

WM = sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parent.parent / "build" / "osmund-wm")
failures: list[str] = []


def check(name: str, ok: bool, info: object = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {info}"))
    if not ok:
        failures.append(name)


class Shell(Painter):
    def flat(self, w: int, h: int, colour: int) -> int:
        data = array.array("I", [colour]).tobytes() * (w * h)
        fd = os.memfd_create("px")
        os.write(fd, data)
        pool, buf = self.new(), self.new()
        self.req(self.shm, 0, struct.pack("<Ii", pool, len(data)), fd)
        self.req(pool, 0, struct.pack("<IiiiiI", buf, 0, w, h, w * 4, 0))
        os.close(fd)
        return buf

    def edge(self, level: int, w: int, h: int, anchor: int, colour: int, scale: float) -> int:
        surf, ls = self.new(), self.new()
        self.req(self.comp, 0, struct.pack("<I", surf))
        self.req(self.layer, 0, struct.pack("<IIIII", ls, surf, 0, level, 6) + b"phone\0\0\0")
        self.req(ls, 0, struct.pack("<II", w, h))
        self.req(ls, 1, struct.pack("<I", anchor))
        self.req(surf, 6)
        self.req(ls, 6, self.configured(ls)[:4])
        pw, ph = int(w * scale), int(h * scale)
        self.show(surf, self.flat(pw, ph, colour), pw, ph, dst=(w, h))
        return surf


def run(w: int, h: int, scale: str) -> None:
    lw, lh = int(w / float(scale)), int(h / float(scale))
    at = f"{w}x{h} at {scale}x: "
    with tempfile.TemporaryDirectory(prefix="osw_px_") as rt:
        os.chmod(rt, 0o700)
        env = {k: v for k, v in os.environ.items() if k not in ("WAYLAND_DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE")}
        env.update(XDG_RUNTIME_DIR=rt, HOME=rt)
        wm = subprocess.Popen([WM, "--backend", "headless", "--width", str(w), "--height", str(h), "--scale", scale], env=env, stdout=subprocess.PIPE, text=True)
        try:
            name = re.search(r"socket=(\S*)", wm.stdout.readline()).group(1)

            def picture() -> list[str]:
                """The colours at the top, middle and bottom."""
                subprocess.run(["grim", "-t", "ppm", f"{rt}/o"], env={**env, "WAYLAND_DISPLAY": name}, timeout=30, check=True)
                raw = Path(f"{rt}/o").read_bytes()
                m = re.match(rb"P6\s+(\d+)\s+(\d+)\s+\d+\s", raw)
                gw, gh = int(m[1]), int(m[2])
                return [raw[m.end() + (y * gw + gw // 2) * 3 :][:3].hex() for y in (gh // 100, gh // 2, gh - gh // 100)]

            empty = picture()
            check(at + "the empty background is not black", "000000" not in empty, empty)
            c = Shell(f"{rt}/{name}")
            c.setup()
            home = c.edge(0, lw, lh, 15, 0xFF804020, float(scale))
            c.edge(2, lw, 44, 13, 0xFF20C040, float(scale))
            c.edge(2, lw, 52, 14, 0xFF4060F0, float(scale))
            c.roundtrip()
            got = picture()
            check(at + "panels are drawn", got == ["20c040", "804020", "4060f0"], got)
            c.req(home, 1, struct.pack("<Iii", c.flat(w, h, 0xFF102030), 0, 0))
            c.req(home, 9, struct.pack("<iiii", 0, 0, w, h))
            c.req(home, 6)
            c.roundtrip()
            got = picture()
            check(at + "a change shows in the next picture", got[1] == "102030", got)
            # An app may delete a buffer as soon as it has shown it, and reuse its number. The picture stays until the next one.
            last = c.flat(w, h, 0xFF405060)
            c.req(home, 1, struct.pack("<Iii", last, 0, 0))
            c.req(home, 9, struct.pack("<iiii", 0, 0, w, h))
            c.req(home, 6)
            c.req(last, 0)
            c.roundtrip()
            got = picture()
            check(at + "a picture outlives its deleted buffer", got[1] == "405060", got)
            freed = [b for o, op, b in c.events if (o, op) == (1, 1) and struct.unpack("<I", b)[0] == last]
            check(at + "whose number is not free while it is shown", not freed, freed)
            c.req(home, 1, struct.pack("<Iii", c.flat(w, h, 0xFF102030), 0, 0))
            c.req(home, 9, struct.pack("<iiii", 0, 0, w, h))
            c.req(home, 6)
            c.roundtrip()
            c.roundtrip()
            got = picture()
            check(at + "until something replaces it", got[1] == "102030" and any((o, op) == (1, 1) and struct.unpack("<I", b)[0] == last for o, op, b in c.events), got)
            c.edge(3, lw, lh, 15, 0x80000080, float(scale))  # premultiplied half-transparent blue over everything
            c.roundtrip()
            got = picture()
            near = all(abs(int(a[i : i + 2], 16) - b) <= 1 for a, want in zip(got, ((16, 96, 160), (8, 16, 152), (32, 48, 248))) for i, b in zip((0, 2, 4), want))
            check(at + "a half-transparent panel blends over them", near, got)
        finally:
            wm.send_signal(signal.SIGTERM)
            wm.wait(10)


for size in ((1440, 3120, "3"), (1920, 1200, "1.25"), (800, 600, "1")):
    run(*size)
print("FAILED: " + ", ".join(failures) if failures else "panels: all checks passed")
sys.exit(1 if failures else 0)
