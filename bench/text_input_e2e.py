#!/usr/bin/env python3
"""On-screen typing: an app with text fields (zwp_text_input_v3), an input method (zwp_input_method_v2) as an on-screen
keyboard would be, and the foot terminal if it is installed.

Usage: text_input_e2e.py [path/to/osmund-wm]
"""
import os
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gpu_parity import Painter  # noqa: E402

WM = sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parent.parent / "build" / "osmund-wm")
failures: list[str] = []


def check(name: str, ok: bool, info: object = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {info}"))
    if not ok:
        failures.append(name)


def text(s: str) -> bytes:
    b = s.encode() + b"\0"
    return struct.pack("<I", len(b)) + b + b"\0" * (-len(b) % 4)


def untext(b: bytes) -> tuple:
    """(string, the integers after it)"""
    n = struct.unpack_from("<I", b)[0]
    rest = b[4 + (n + 3) // 4 * 4 :]
    return (b[4 : 4 + n - 1].decode(), *struct.unpack(f"<{len(rest) // 4}i", rest))


class Client(Painter):
    def take(self, obj: int, names: list[str]) -> list[tuple]:
        """Events for `obj` since the last call, by name."""
        for _ in range(3):
            assert self.roundtrip(), f"disconnected: {self.error}"
            time.sleep(0.02)
        out = [(names[op], b) for o, op, b in self.events if o == obj]
        self.events.clear()
        return out


IM = ["activate", "deactivate", "surrounding", "cause", "type", "done", "unavailable"]
TI = ["enter", "leave", "preedit", "commit", "delete", "done"]


class App(Client):
    def setup(self) -> None:
        super().setup()
        seat, mgr = self.bind("wl_seat", 5), self.bind("zwp_text_input_manager_v3", 1)
        self.ti = self.new()
        self.req(mgr, 1, struct.pack("<II", self.ti, seat))
        self.win = self.toplevel()
        self.show(self.win, self.shm_buffer(8, 8, 1, lambda x, y: 0xFF203040), 8, 8, dst=(300, 300))

    def field(self, on: bool, purpose: int = 0, around: str = "") -> None:
        self.req(self.ti, 1 if on else 2)
        if on:
            self.req(self.ti, 3, text(around) + struct.pack("<ii", len(around), len(around)))
            self.req(self.ti, 5, struct.pack("<II", 0, purpose))
        self.req(self.ti, 7)


class Keyboard(Client):
    def setup(self) -> None:
        super().setup()
        self.seat, self.mgr = self.bind("wl_seat", 5), self.bind("zwp_input_method_manager_v2", 1)
        self.im = self.another()

    def another(self) -> int:
        im = self.new()
        self.req(self.mgr, 0, struct.pack("<II", self.seat, im))
        return im

    def type(self, s: str, serial: int = 1) -> None:
        self.req(self.im, 0, text(s))
        self.req(self.im, 3, struct.pack("<I", serial))


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="osw_ti_") as rt:
        os.chmod(rt, 0o700)
        env = {k: v for k, v in os.environ.items() if k not in ("WAYLAND_DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE")}
        env.update(XDG_RUNTIME_DIR=rt, HOME=rt)
        wm = subprocess.Popen([WM, "--backend", "headless", "--width", "800", "--height", "600"], env=env, stdout=subprocess.PIPE, text=True)
        procs = [wm]
        try:
            name = re.search(r"socket=(\S*)", wm.stdout.readline()).group(1)
            path = f"{rt}/{name}"
            kb, app = Keyboard(path), App(path)
            kb.setup()
            check("the keyboard is not asked for while nothing wants typing", kb.take(kb.im, IM) == [])
            app.setup()
            got = app.take(app.ti, TI)
            check("a focused app is told it may ask for typing", got == [("enter", struct.pack("<I", app.win))], got)

            app.field(True, purpose=3, around="07")  # a phone number field
            app.roundtrip()
            got = kb.take(kb.im, IM)
            check("tapping a text field calls the keyboard", [e[0] for e in got] == ["activate", "surrounding", "cause", "type", "done"], got)
            check("with what is there and the kind of text", len(got) == 5 and untext(got[1][1]) == ("07", 2, 2) and struct.unpack("<II", got[3][1]) == (0, 3), got)

            kb.type("é1")
            kb.roundtrip()
            got = app.take(app.ti, TI)
            check("what it types reaches the field", [e[0] for e in got] == ["commit", "done"] and untext(got[0][1]) == ("é1",) and struct.unpack("<I", got[1][1]) == (1,), got)
            kb.req(kb.im, 1, text("wor") + struct.pack("<ii", 3, 3))
            kb.req(kb.im, 2, struct.pack("<II", 2, 0))
            kb.req(kb.im, 3, struct.pack("<I", 1))
            kb.roundtrip()
            got = app.take(app.ti, TI)
            check("so do suggestions and backspace", [e[0] for e in got] == ["preedit", "delete", "done"] and untext(got[0][1]) == ("wor", 3, 3) and struct.unpack("<II", got[1][1]) == (2, 0), got)

            app.field(False)
            app.roundtrip()
            got = kb.take(kb.im, IM)
            check("leaving the field sends the keyboard away", [e[0] for e in got] == ["deactivate", "done"], got)
            kb.type("x")
            kb.roundtrip()
            check("and typing then goes nowhere", app.take(app.ti, TI) == [])

            app.field(True)
            app.roundtrip()
            kb.take(kb.im, IM)
            other = App(path)
            other.setup()
            other.roundtrip()
            got = kb.take(kb.im, IM)
            check("switching to another app sends it away", [e[0] for e in got] == ["deactivate", "done"], got)
            got = app.take(app.ti, TI)
            check("and tells the first app", got == [("leave", struct.pack("<I", app.win))], got)
            app.field(True)  # an app in the background can't ask for the keyboard
            app.roundtrip()
            check("an app without the focus can't call it", kb.take(kb.im, IM) == [])

            second = kb.another()
            got = kb.take(second, IM)
            check("a second keyboard is told there is one already", [e[0] for e in got] == ["unavailable"], got)

            other.field(True)
            other.roundtrip()
            kb.take(kb.im, IM)
            other.s.close()
            got = kb.take(kb.im, IM)
            check("an app that dies sends it away", got[:1] and got[0][0] == "deactivate", got)
            kb.req(kb.im, 6)
            kb.roundtrip()
            app.field(True)
            app.roundtrip()
            kb.im = kb.another()
            got = kb.take(kb.im, IM)
            check("a keyboard started late is told a field is waiting", bool(got) and got[0][0] == "activate", got)
            app.s.close()
            kb.take(kb.im, IM)

            if shutil.which("foot"):
                procs.append(subprocess.Popen(["foot", "sh", "-c", f"cat >{rt}/typed"], env={**env, "WAYLAND_DISPLAY": name}, stderr=subprocess.DEVNULL))
                got = []
                for _ in range(100):
                    got += kb.take(kb.im, IM)
                    if any(e[0] == "activate" for e in got):
                        break
                    time.sleep(0.1)
                check("foot calls the keyboard", any(e[0] == "activate" for e in got), got)
                time.sleep(0.5)
                kb.type("héllo 👋\n")
                kb.roundtrip()
                typed = Path(f"{rt}/typed")
                for _ in range(50):
                    if typed.exists() and typed.read_text():
                        break
                    time.sleep(0.1)
                check("and its text arrives in the terminal", typed.exists() and typed.read_text().rstrip("\n") == "héllo 👋", typed.read_text() if typed.exists() else None)
            else:
                print("SKIP foot is not installed")
        finally:
            for p in reversed(procs):
                p.send_signal(signal.SIGTERM)
                p.wait(10)
    print("FAILED: " + ", ".join(failures) if failures else "text input: all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
