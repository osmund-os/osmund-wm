#!/usr/bin/env python3
"""A screen that is broken in part. osmund-wm runs inside another osmund-wm, whose picture is what the glass would show.

Usage: screen_damage_e2e.py [path/to/osmund-wm] [cpu|software|gpu]
"""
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
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from input_e2e import check, failures  # noqa: E402
from pointer_monitors_e2e import App, Mouse  # noqa: E402

WM = sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parent.parent / "build" / "osmund-wm")
RENDERER = sys.argv[2] if len(sys.argv) > 2 else "cpu"
W, H = 1000, 800
CONF = "general {\n gaps_in = 0\n gaps_out = 0\n border_size = 0\n}\nanimations {\n enabled = false\n}\n"
PAPER, WINDOW = 0xFF2060A0, 0xFFA06020


class Wm:
    def __init__(self, rt: str, env: dict, *args: str) -> None:
        conf = Path(f"{rt}/hypr.conf")
        conf.write_text(CONF)
        self.p = subprocess.Popen([WM, *args, "--width", str(W), "--height", str(H), "--config", str(conf)], env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        ready = self.p.stdout.readline()
        self.path, self.ipc_path = f"{rt}/" + re.search(r"socket=(\S*)", ready).group(1), re.search(r"ipc=(\S*)", ready).group(1)
        self.env = {**env, "WAYLAND_DISPLAY": Path(self.path).name}

    def ipc(self, cmd: str) -> str:
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(10)
        s.connect(self.ipc_path)
        s.sendall(cmd.encode())
        out = b""
        while chunk := s.recv(65536):
            out += chunk
        return out.decode()

    def picture(self, rt: str) -> tuple:
        subprocess.run(["grim", "-t", "ppm", f"{rt}/pic"], env=self.env, timeout=30, check=True)
        raw = Path(f"{rt}/pic").read_bytes()
        m = re.match(rb"P6\s+(\d+)\s+(\d+)\s+\d+\s", raw)
        return int(m[1]), int(m[2]), raw[m.end() :]

    def stop(self) -> None:
        self.p.send_signal(signal.SIGTERM)
        self.p.wait(10)


def at(pic: tuple, x: int, y: int) -> str:
    w, _, px = pic
    return px[(y * w + x) * 3 :][:3].hex()


def until(what, want, secs: float = 6.0):
    end = time.time() + secs
    while (got := what()) != want and time.time() < end:
        time.sleep(0.05)
    return got


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="osw_sd_") as rt:
        os.chmod(rt, 0o700)
        env = {k: v for k, v in os.environ.items() if k not in ("WAYLAND_DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE")}
        env.update(XDG_RUNTIME_DIR=rt, HOME=rt)
        glass = Wm(rt, env, "--backend", "headless")
        wm = None
        try:
            wm = Wm(rt, {**env, "WAYLAND_DISPLAY": Path(glass.path).name}, "--backend", "wayland", "--renderer", RENDERER)
            ipc = wm.ipc
            name = json.loads(ipc("j/monitors"))[0]["name"]
            file = Path(f"{rt}/.config/osmund/display-safe-areas.json")
            file.parent.mkdir(parents=True)

            def mark(**entry) -> str:
                file.write_text(json.dumps({"version": 2, "displays": [{"output": name, **entry}]}))
                return ipc("reload_safe_areas")

            def zone(x: int, y: int, w: int, h: int) -> dict:
                return {"x": x, "y": y, "width": w, "height": h}

            def mon() -> dict:
                return json.loads(ipc("j/monitors"))[0]

            def seen(*places) -> list[str]:
                """The colours on the glass."""
                pic = glass.picture(rt)
                return [at(pic, x, y) for x, y in places]

            app, hand = App(wm.path), Mouse(wm.path)
            for c in (app, hand):
                c.setup()
            app.win = app.toplevel()
            app.show(app.win, app.shm_buffer(8, 8, 1, lambda x, y: WINDOW), 8, 8, dst=(2000, 2000))
            app.sync()
            whole = json.loads(ipc("j/clients"))[0]["size"]
            on, off = f"{WINDOW & 0xFFFFFF:06x}", "000000"
            check("undamaged, the window fills the glass", until(lambda: seen((5, 400), (995, 400)), [on, on]) == [on, on] and "goodPart" not in mon(), seen((5, 400), (995, 400)))

            # A dead strip along the left: the monitor becomes the good part
            check("marking a strip is accepted", mark(dead_zones=[zone(0, 0, 150, H)]) == "ok")
            m = mon()
            check("the monitor is the size of the good part, and says so", (m["width"], m["height"]) == (850, 800) and m.get("goodPart") == zone(150, 0, 850, 800) and m.get("panel") == {"width": W, "height": H}, m)
            check("and so is the window", json.loads(ipc("j/clients"))[0]["size"] == [850, 800], ipc("j/clients")[:300])
            got = until(lambda: seen((149, 400), (151, 400), (995, 400)), [off, on, on])
            check("the strip is black on the glass and the picture starts beside it", got == [off, on, on], got)
            w, h, _ = wm.picture(rt)
            check("a screenshot is the good part only", (w, h) == (850, 800), (w, h))
            app.events.clear()
            hand.req(hand.mouse, 1, struct.pack("<5I", 0, 0, 400, 850, 800))
            hand.roundtrip()
            check("the left edge of the picture is where the pointer stops", app.at() == (0, 400), None)
            ipc("dispatch fullscreen 1")
            check("a fullscreen window stays out of the strip", until(lambda: seen((149, 5), (151, 5)), [off, on]) == [off, on], seen((149, 5), (151, 5)))
            ipc("dispatch fullscreen 1")

            # A blot in the middle stays inside, black, and takes no input
            mark(dead_zones=[zone(400, 300, 200, 200), zone(100, 100, 1, 1)])
            m = mon()
            check("a blot in the middle keeps the monitor's size", (m["width"], m["height"]) == (W, H) and m["goodPart"] == zone(0, 0, W, H), m)
            spots = ((399, 400), (400, 400), (599, 499), (600, 400), (100, 100), (101, 100))
            want = [on, off, off, on, off, on]
            got = until(lambda: seen(*spots), want)
            check("only the marked shapes are black, to the pixel", got == want, got)
            pic = wm.picture(rt)
            check("screenshots show the picture without them", [at(pic, *s) for s in spots] == [on] * 6, [at(pic, *s) for s in spots])
            kept = json.loads(ipc("j/safeareas"))["monitors"][0]["kept"]
            check("the shell can ask where they are", sorted((k["kind"], k["x"], k["y"], k["width"], k["height"]) for k in kept) == [("patch", 400, 300, 200, 200), ("spot", 100, 100, 1, 1)], kept)

            def to(x: int, y: int) -> tuple:
                app.events.clear()
                hand.req(hand.mouse, 1, struct.pack("<5I", 0, x, y, W, H))
                hand.roundtrip()
                return app.at()

            def by(dx: int, dy: int) -> tuple:
                app.events.clear()
                hand.by(dx, dy)
                return app.at()

            check("the pointer comes up to a patch", to(395, 400) == (395, 400))
            got = by(10, 0)
            check("and jumps across it the way it is going", got == (600, 400), got)
            got = by(-10, 0)
            check("and back", got == (399, 400), got)
            to(500, 295)
            got = by(0, 20)
            check("and downwards", got == (500, 500), got)
            check("a single dead pixel doesn't stop it", to(100, 100) == (100, 100))
            to(395, 400)
            hand.button(True)
            got = by(100, 0)
            check("while a button is held it crosses, so selecting isn't cut short", got == (495, 400), got)
            app.events.clear()
            hand.button(False)
            n = len(app.heard(app.pointer, 3))
            spot = app.at()
            check("the release arrives, and then it moves off the patch", n == 1 and spot is not None and not (400 <= spot[0] < 600 and 300 <= spot[1] < 500), (n, spot))

            to(500, 290)
            mark(dead_zones=[zone(400, 200, 200, 300)])
            time.sleep(0.1)
            got = json.loads(ipc("j/cursorpos"))
            check("a patch that appears under it pushes it out", not (400 <= got["x"] < 600 and 200 <= got["y"] < 500), got)

            # Trying marks out, and a page that needs the whole panel
            cut = (850, 800)
            size = lambda: (mon()["width"], mon()["height"])  # noqa: E731
            mark(dead_zones=[], trying={"dead_zones": [zone(0, 0, 150, H)]})
            check("marks to try do nothing by themselves", size() == (W, H), size())
            check("trying them works at once", ipc(f"dispatch safearea try {name} 1") == "ok" and size() == cut, size())
            check("and ends by itself", until(size, (W, H), 4) == (W, H), size())
            ipc(f"dispatch safearea try {name} 30")
            ipc(f"dispatch safearea back {name}")
            check("or when told to", size() == (W, H), size())
            ipc(f"dispatch safearea try {name} 1")
            check("keeping them stops the clock", ipc(f"dispatch safearea keep {name}") == "ok" and not time.sleep(1.5) and size() == cut, size())
            t = time.time()
            check("a page can have the whole panel", ipc(f"dispatch safearea whole {name}") == "ok" and size() == (W, H) and "goodPart" in mon(), mon())
            end = until(size, cut, 8)
            check("for five seconds, unless it asks again", end == cut and 4 < time.time() - t < 7.5, (end, time.time() - t))
            mark(only_trying=True, trying={"until": time.time() - 1, "token": "t", "dead_zones": [zone(0, 0, 150, H)]})
            check("a trial whose time has passed isn't started", ipc(f"dispatch safearea try {name} 5").startswith("err") and size() == (W, H), size())
            mark(only_trying=True, trying={"until": time.time() + 60, "token": "t", "dead_zones": [zone(0, 0, 150, H)]})
            check("one that hasn't is, with nothing kept yet", size() == (W, H) and ipc(f"dispatch safearea try {name} 5") == "ok" and size() == cut, size())
            ipc(f"dispatch safearea back {name}")
            check("nothing to try is an error", mark(dead_zones=[zone(0, 0, 150, H)]) == "ok" and ipc(f"dispatch safearea try {name} 5").startswith("err"))

            # The tool that marks screens also writes margins for Hyprland: they must not be counted as well
            conf = Path(f"{rt}/hypr.conf")
            plain = conf.read_text()
            reserved = lambda: mon()["reserved"]  # noqa: E731
            conf.write_text(plain + f"# BEGIN OSMUND SAFE-AREA\nmonitor = {name}, addreserved, 0, 0, 150, 0\n# END OSMUND SAFE-AREA\n")
            ipc("reload")
            check("its margins for Hyprland aren't counted on top", until(size, cut) == cut and reserved() == [0, 0, 0, 0], mon())
            file.rename(f"{file}.away")
            ipc("reload_safe_areas")
            check("nor do they come back when the marks are reset", size() == (W, H) and reserved() == [0, 0, 0, 0], mon())
            Path(f"{file}.away").rename(file)
            conf.write_text(plain + f"monitor = {name}, addreserved, 0, 0, 150, 0\n")
            ipc("reload")
            check("nor the same line written by hand, on a screen with marks", until(size, cut) == cut and reserved() == [0, 0, 0, 0], mon())
            file.rename(f"{file}.away")
            ipc("reload_safe_areas")
            check("without marks it does what it says", size() == (W, H) and reserved() == [150, 0, 0, 0], mon())
            Path(f"{file}.away").rename(file)
            conf.write_text(plain)
            ipc("reload")
            until(size, cut)
            check("`monitors all` lists them, as on Hyprland", json.loads(ipc("j/monitors all")) == json.loads(ipc("j/monitors")))

            # Blind, and locked
            for k in (125, 29, 56):
                hand.req(hand.keys, 1, struct.pack("<III", 0, k, 1))
            hand.req(hand.keys, 1, struct.pack("<III", 0, 34, 1))
            hand.req(hand.keys, 1, struct.pack("<III", 0, 34, 0))
            hand.roundtrip()
            check("Super+Ctrl+Alt+G gives the whole screen back", size() == (W, H), size())

            lock = App(wm.path)
            lock.setup()
            lk, out = lock.new(), next(iter(lock.outs))
            lock.req(lock.bind("ext_session_lock_manager_v1", 1), 1, struct.pack("<I", lk))
            surf, ls = lock.new(), lock.new()
            lock.req(lock.comp, 0, struct.pack("<I", surf))
            lock.req(lk, 1, struct.pack("<III", ls, surf, out))

            def lock_size() -> tuple:
                lock.roundtrip()
                lock.roundtrip()
                got = [struct.unpack("<III", b) for o, op, b in lock.events if (o, op) == (ls, 0)]
                for serial, *_ in got:
                    lock.req(ls, 1, struct.pack("<I", serial))
                lock.events = [e for e in lock.events if (e[0], e[1]) != (ls, 0)]
                return got[-1][1:] if got else ()

            size0 = lock_size()
            lock.show(surf, lock.shm_buffer(8, 8, 1, lambda x, y: PAPER), 8, 8, dst=size0)
            lock.roundtrip()
            hand.req(hand.keys, 1, struct.pack("<III", 0, 34, 1))
            hand.req(hand.keys, 1, struct.pack("<III", 0, 34, 0))
            hand.roundtrip()
            got = lock_size()
            check("it works while locked, and the lock screen is told its new size", size() == cut and size0 == (W, H) and got == cut, (size(), size0, got))
            lit = f"{PAPER & 0xFFFFFF:06x}"
            got = until(lambda: seen((149, 400), (500, 400)), [off, lit])
            check("the lock screen stays out of the broken part, and stays locked", got == [off, lit], got)
            check("a page can't ask for the whole panel while locked", ipc(f"dispatch safearea whole {name}").startswith("err") and ipc(f"dispatch safearea try {name}").startswith("err") and size() == cut, size())
            lock.req(lk, 2)
            lock.roundtrip()
            for k in (125, 29, 56):
                hand.req(hand.keys, 1, struct.pack("<III", 0, k, 0))
            hand.roundtrip()

            # A broken file, fractions, and giving it all back
            file.write_text('{"displays": [')
            check("a file that can't be read changes nothing", ipc("reload_safe_areas").startswith("err") and size() == cut, size())
            ipc(f"keyword monitor {name},preferred,auto,1.25")
            mark(dead_zones=[zone(0, 0, 101, 640), zone(400, 301, 51, 50)])
            m = mon()
            # 101 * 1.25 = 126.25: the picture starts at 127. The patch is 500 to 563.75, drawn as 500 to 564
            check("at 1.25x the good part is rounded inwards", m["width"] == W - 127 and m["goodPart"] == zone(101, 0, 699, 640), m)
            spots = ((126, 400), (127, 400), (499, 400), (500, 400), (563, 400), (564, 400))
            want = [off, on, on, off, off, on]
            got = until(lambda: seen(*spots), want)
            check("and patches outwards", got == want, got)
            ipc(f"keyword monitor {name},preferred,auto,1")
            file.unlink()
            ipc("reload_safe_areas")
            got = until(lambda: seen((5, 400), (500, 400)), [on, on])
            check("with the file gone everything is back", got == [on, on] and "goodPart" not in mon() and json.loads(ipc("j/clients"))[0]["size"] == whole, (got, mon()))
            check("every app is still connected", app.roundtrip() and app.error is None and lock.error is None, (app.error, lock.error))
        finally:
            if wm:
                wm.stop()
            glass.stop()
    print("FAILED: " + ", ".join(failures) if failures else "screen damage: all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
