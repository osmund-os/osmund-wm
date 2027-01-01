#!/usr/bin/env python3
"""Plugs a touchpad, a wheel mouse and a touchscreen into a running osmund-wm login session, in a virtual machine.

The devices are made with uinput, so the kernel, udev, logind and osmund-wm treat them as real. A client inside the
session logs what it receives.
Usage: input_devices_vm.py KERNEL [path/to/osmund-wm]
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from login_safety import CONF, SESSION, check, eventually, failures, hyprctl  # noqa: E402
from vm import UID, VM  # noqa: E402

HERE = Path(__file__).resolve().parent
KERNEL = sys.argv[1]
WM = Path(sys.argv[2]) if len(sys.argv) > 2 else HERE.parent / "build" / "osmund-wm"

# Creates the devices, and plays events from /share/do/N.json: [device, [[type, code, value] | milliseconds, ...]]
HANDS = r"""
import fcntl, json, os, pathlib, struct, time
def make(name, props=(), keys=(), rels=(), abs_=()):
    fd = os.open('/dev/uinput', os.O_WRONLY)
    for ev, codes, req in ((1, keys, 0x40045565), (2, rels, 0x40045566), (3, [a[0] for a in abs_], 0x40045567)):
        if codes:
            fcntl.ioctl(fd, 0x40045564, ev)
            for c in codes: fcntl.ioctl(fd, req, c)
    for p in props: fcntl.ioctl(fd, 0x4004556E, p)
    for code, lo, hi, res in abs_: fcntl.ioctl(fd, 0x401C5504, struct.pack('<HHiiiiii', code, 0, 0, lo, hi, 0, 0, res))
    fcntl.ioctl(fd, 0x405C5503, struct.pack('<HHHH80sI', 3, 1, len(name), 1, name.encode(), 0))
    fcntl.ioctl(fd, 0x5501)
    return fd
MT = lambda w, h, res: [(47, 0, 9, 0), (53, 0, w, res), (54, 0, h, res), (57, 0, 65535, 0), (0, 0, w, res), (1, 0, h, res)]
KINDS = {
    'pad': lambda: make('test pad', (0, 2), (272, 325, 330, 333), (), MT(1000, 600, 10)),
    'mouse': lambda: make('test mouse', (), (272, 273, 274), (0, 1, 8, 11)),
    'late': lambda: make('late mouse', (), (272, 273, 274), (0, 1, 8, 11)),
    'screen': lambda: make('test screen', (1,), (330,), (), MT(1000, 2000, 10)),
}
devs, d = {}, pathlib.Path('/share/do')
while True:
    for f in sorted(d.glob('*.json')):
        name, events = json.loads(f.read_text())
        if events == 'plug': devs[name] = KINDS[name]()
        elif events == 'unplug': os.close(devs.pop(name))
        else:
            for e in events:
                if isinstance(e, int): time.sleep(e / 1000)
                else: os.write(devs[name], struct.pack('<qqHHi', 0, 0, *e))
        f.rename(f.with_suffix('.done'))
    time.sleep(0.01)
"""

# Maps a window and logs its input as JSON lines
WATCH = r"""
import json, os, struct, sys
sys.path.insert(0, '/share')
sys.argv = sys.argv[:1] + sys.argv[1:]
from gpu_parity import Painter
touch = sys.argv[1] == 'touch'
c = Painter(os.environ['XDG_RUNTIME_DIR'] + '/' + os.environ['WAYLAND_DISPLAY'])
c.setup()
seat = c.bind('wl_seat', 8)
names = {}
ptr = c.new(); c.req(seat, 0, struct.pack('<I', ptr))
names[ptr] = ['enter', 'leave', 'motion', 'button', 'axis', 'frame', 'axis_source', 'axis_stop', 'axis_discrete', 'axis_value120']
if touch:
    t = c.new(); c.req(seat, 2, struct.pack('<I', t))
    names[t] = ['down', 'up', 'touch_motion', 'touch_frame', 'cancel']
names[seat] = ['capabilities', 'name']
w = c.toplevel()
c.show(w, c.shm_buffer(8, 8, 1, lambda x, y: 0xFF305070), 8, 8, dst=(1260, 780))
c.s.settimeout(None)
log = open(sys.argv[2], 'w', buffering=1)
log.write('[]\n')
while c.pump():
    for o, op, b in c.events:
        if o in names and names[o][op] != 'name': log.write(json.dumps([names[o][op], *struct.unpack(f'<{len(b)//4}i', b)]) + '\n')
    c.events.clear()
"""


def finger(slot: int, x: int | None = None, y: int | None = None, new: int | None = None) -> list:
    out = [[3, 47, slot]]
    if new is not None:
        out.append([3, 57, new])
    if x is not None:
        out += [[3, 53, x], [3, 54, y]]
    return out


SYN = [[0, 0, 0]]


def slide(fingers: list[tuple[int, int]], dx: int, dy: int, steps: int = 10, ms: int = 10, tid: int = 1) -> list:
    """Puts fingers down, moves them together, and leaves them down."""
    ev = sum((finger(i, x, y, tid + i) for i, (x, y) in enumerate(fingers)), []) + SYN + [ms]
    for s in range(1, steps + 1):
        ev += sum((finger(i, x + dx * s // steps, y + dy * s // steps) for i, (x, y) in enumerate(fingers)), []) + SYN + [ms]
    return ev


def lift(n: int) -> list:
    return sum((finger(i, new=-1) for i in range(n)), []) + SYN


def main() -> int:
    files = {"osmund-wm": WM, **{f: HERE / f for f in ("gpu_parity.py", "explicit_sync_e2e.py")}}
    vm = VM(KERNEL, SESSION, files, ["-device", "virtio-vga,xres=1280,yres=800"])
    s = vm.share
    (s / "hypr.conf").write_text(CONF)
    (s / "hands.py").write_text(HANDS)
    (s / "watch.py").write_text(WATCH)
    (s / "do").mkdir()
    n = 0

    def do(dev: str, events) -> None:
        nonlocal n
        n += 1
        f = s / "do" / f"{n:04d}"
        f.with_suffix(".tmp").write_text(json.dumps([dev, events]))
        f.with_suffix(".tmp").rename(f.with_suffix(".json"))
        vm.wait(f.with_suffix(".done").exists, 20, f"{dev} events")
        time.sleep(0.15)

    def start(mode: str, log: str) -> None:
        vm.run(
            f"W=$(ls /run/user/{UID} | grep -E '^wayland-[0-9]+$' | head -1); setsid setpriv --reuid {UID} --regid {UID} --clear-groups "
            f"env XDG_RUNTIME_DIR=/run/user/{UID} WAYLAND_DISPLAY=$W python3 /share/watch.py {mode} /share/{log} >/share/{log}.err 2>&1 &"
        )
        vm.wait(lambda: (s / log).exists() and (s / log).read_text(), 30, "the test window")
        time.sleep(0.3)

    def events(log: str = "log") -> list:
        return [e for e in map(json.loads, (s / log).read_text().splitlines()) if e]

    def settle() -> None:
        """Waits until nothing new has been logged for half a second: a busy machine delivers late."""
        size, since, end = -1, time.monotonic(), time.monotonic() + 15
        while time.monotonic() < min(since + 0.5, end):
            now = sum(f.stat().st_size for f in s.glob("log*"))
            if now != size:
                size, since = now, time.monotonic()
            time.sleep(0.05)

    def during(dev: str, ev, log: str = "log") -> list:
        a = len(events(log))
        do(dev, ev)
        settle()
        return events(log)[a:]

    try:
        if not eventually(lambda: (s / "wm.log").exists() and "READY" in (s / "wm.log").read_text(), 60):
            check("starts", False, (s / "wm.err").read_text() if (s / "wm.err").exists() else "")
            return 1
        vm.run("setsid python3 /share/hands.py >/share/hands.err 2>&1 &")
        start("touch", "log")

        do("pad", "plug")
        time.sleep(1)
        got = during("pad", slide([(300, 300)], 200, 0) + lift(1))
        moved = [e for e in got if e[0] in ("motion", "enter")]
        check("a touchpad plugged in while running moves the pointer", len(moved) >= 5, got or (s / "hands.err").read_text())
        check("to the right, and only sideways", moved and moved[-1][-2] > moved[0][-2] + 20 * 256 and moved[-1][-1] == moved[0][-1], moved)
        check("sliding is not a click", not [e for e in got if e[0] == "button"], got)
        for k, code in ((1, 272), (2, 273), (3, 274)):
            got = during("pad", slide([(300 + 150 * i, 200) for i in range(k)], 0, 0, 2, 10) + lift(k))
            check(f"{k}-finger tap clicks button {code}", [e[3:] for e in got if e[0] == "button"] == [[code, 1], [code, 0]], got)
        got = during("pad", slide([(400, 100), (600, 100)], 0, 200) + lift(2))
        axis = [e for e in got if e[0] == "axis"]
        check("two fingers scroll", len(axis) >= 5 and all(e[2] == 0 and e[3] < 0 for e in axis), got)
        check("as a finger scroll that ends when they lift", ["axis_source", 1] in got and [e[2] for e in got if e[0] == "axis_stop"] == [0, 1], got)
        check("and the pointer stays put", not [e for e in got if e[0] == "motion"], got)

        do("mouse", "plug")
        time.sleep(1)
        got = during("mouse", [[2, 11, -120], [2, 8, -1], *SYN])
        check("one wheel notch scrolls one step", [e[1:] for e in got if e[0] == "axis_value120"] == [[0, 120]] and [e[2:] for e in got if e[0] == "axis"] == [[0, 15 * 256]], got)
        got = during("mouse", [[2, 0, 7], [2, 1, 5], *SYN])
        check("a diagonal mouse move is one motion", len([e for e in got if e[0] == "motion"]) == 1, got)

        got = during("screen", "plug")
        check("a touchscreen is announced to running apps", eventually(lambda: ["capabilities", 7] in events()), events()[-3:])
        got = during("screen", finger(0, 500, 1000, 1) + SYN + [20] + finger(1, 250, 500, 2) + SYN + [20] + finger(0, 600, 1000) + SYN)
        downs = [e for e in got if e[0] == "down"]
        check("touch reaches the finger's own spot", len(downs) == 2 and abs(downs[0][5] / 256 - 629) < 4 and abs(downs[0][6] / 256 - 389) < 4 and downs[1][4] == 1, downs)
        check("movement and frames follow", [e[2] for e in got if e[0] == "touch_motion"] == [0] and len([e for e in got if e[0] == "touch_frame"]) == 3, got)
        got = during("screen", lift(2))
        check("and both fingers lift", sorted(e[3] for e in got if e[0] == "up") == [0, 1], got)

        # A broken strip, a quarter of the screen: touches there are for nobody, and the rest still lands under the finger
        hyprctl(vm, "dispatch safearea * 0 0 320 0")
        settle()
        got = during("screen", finger(0, 100, 1000, 3) + SYN + [20] + finger(0, 150, 1000) + SYN + lift(1))
        check("a touch on a broken strip reaches nobody", not [e for e in got if e[0] in ("down", "up", "touch_motion")], got)
        got = during("screen", finger(0, 500, 1000, 4) + SYN + lift(1))
        downs = [e for e in got if e[0] == "down"]
        check("beside it, a touch is where the finger is", len(downs) == 1 and abs(downs[0][5] / 256 - 309) < 4 and abs(downs[0][6] / 256 - 389) < 4, got)
        # Swipes there, for a phone whose touch still works under a dead picture
        (s / "listen.py").write_text(
            "import glob, socket\ns = socket.socket(socket.AF_UNIX)\n"
            f"s.connect(glob.glob('/run/user/{UID}/hypr/*/.socket2.sock')[0])\n"
            "f = open('/share/swipes', 'wb', 0)\nwhile d := s.recv(4096):\n    f.write(d)\n"
        )
        vm.run("setsid python3 /share/listen.py >/share/listen.err 2>&1 &")
        vm.wait((s / "swipes").exists, 30, "the event listener")
        swiped = lambda: [x for x in (s / "swipes").read_text().split() if x.startswith("safeareaswipe>>")]  # noqa: E731

        def swipe(x0: int, y0: int, x1: int, y1: int, tid: int) -> list:
            return during("screen", finger(0, x0, y0, tid) + SYN + [20] + finger(0, (x0 + x1) // 2, (y0 + y1) // 2) + SYN + [20] + finger(0, x1, y1) + SYN + lift(1))

        swipe(100, 1800, 100, 900, 20)
        check("with swipes off, one on the broken part does nothing", swiped() == [], swiped())
        hyprctl(vm, "dispatch safearea_touch * on")
        got = swipe(100, 1800, 100, 900, 21) + swipe(50, 1000, 240, 1000, 22)
        check("switched on, up is home and sideways is back", [x.split(">>")[1].split(",")[0] for x in swiped()] == ["home", "back"], (swiped(), (s / "swipes").read_text()[-300:]))
        check("and no app hears of it", not [e for e in got if e[0] in ("down", "up", "touch_motion")], got)
        had = len(swiped())
        during("screen", finger(0, 100, 1000, 23) + SYN + [20] + lift(1))
        swipe(500, 1800, 500, 900, 24)
        check("a tap there, or a swipe beside it, is neither", len(swiped()) == had, swiped())
        hyprctl(vm, "dispatch safearea_clear *")
        hyprctl(vm, "dispatch safearea_deadzone * 540 300 200 200")
        settle()
        got = during("screen", finger(0, 500, 1000, 5) + SYN + [20] + finger(0, 300, 1000) + SYN + lift(1))
        check("a touch that starts on a broken patch is dropped to its end", not [e for e in got if e[0] in ("down", "up", "touch_motion")], got)
        got = during("screen", finger(0, 300, 1000, 6) + SYN + [20] + finger(0, 500, 1000) + SYN + [20] + lift(1))
        check("one that starts beside it goes on across, and lifts there", [e[0] for e in got if e[0] in ("down", "up", "touch_motion")] == ["down", "touch_motion", "up"], got)
        hyprctl(vm, "dispatch safearea_clear *")
        settle()

        do("screen", finger(0, 500, 1000, 7) + SYN)
        settle()
        a = len(events())
        hyprctl(vm, "dispatch dpms off")
        settle()
        check("switching the screen off cancels a touch", [e[0] for e in events()[a:]] == ["cancel"], events()[a:])
        got = during("screen", finger(0, 600, 1000) + SYN + lift(1) + finger(0, 500, 900, 8) + SYN + [20] + finger(0, 550, 900) + SYN + lift(1))
        got += during("pad", slide([(300, 300)], 100, 0) + lift(1) + [250] + slide([(300, 300)], 0, 0, 2) + lift(1))
        got += during("mouse", [[2, 8, -1], *SYN, [1, 272, 1], *SYN, [1, 272, 0], *SYN])
        check("with the screen off, nothing touched reaches an app", not [e for e in got if e[0] not in ("frame", "touch_frame")] and not [e for e in got if e[0] == "button"], got)
        hyprctl(vm, "dispatch dpms on")
        got = during("screen", finger(0, 500, 1000, 9) + SYN + [20] + lift(1))
        a = len(events())
        do("mouse", [[1, 273, 1], *SYN])
        hyprctl(vm, "dispatch dpms off")
        got2 = during("mouse", [[1, 273, 0], *SYN])
        hyprctl(vm, "dispatch dpms on")
        check("a button held when it goes off is let go, once", [e[3:] for e in events()[a:] if e[0] == "button"] == [[273, 1], [273, 0]] and not got2, events()[a:])
        check("and touch works once it is on", [e[0] for e in got] == ["down", "touch_frame", "up", "touch_frame"], got)

        start("mouse-only", "log2")
        got = during("screen", finger(0, 750, 1000, 5) + SYN + [30] + lift(1), "log2")
        check("an app without touch gets clicks instead", [e[3:] for e in got if e[0] == "button"] == [[272, 1], [272, 0]], got)

        do("mouse", [[1, 272, 1], *SYN])
        settle()
        b = len(events("log2"))
        vm.keys("ctrl", "alt", "f2")
        eventually(lambda: vm.run("cat /sys/class/tty/tty0/active") == "tty2")
        got = during("pad", slide([(300, 300)], 200, 0) + lift(1), "log2")
        check("on another console nothing arrives", not got, got)
        do("late", "plug")
        settle()
        check("a button held while leaving is let go", [e[3:] for e in events("log2")[b:] if e[0] == "button"] == [[272, 0]], events("log2")[b:])
        do("mouse", [[1, 272, 0], *SYN])
        vm.keys("ctrl", "alt", "f1")
        eventually(lambda: vm.run("cat /sys/class/tty/tty0/active") == "tty1")
        time.sleep(0.5)
        got = during("pad", slide([(300, 300)], -200, 0) + lift(1), "log2")
        late = during("late", [[2, 0, 9], *SYN], "log2")
        check("a mouse plugged in while away works on return", len([e for e in late if e[0] == "motion"]) == 1, late)
        check("and back again the touchpad works", len([e for e in got if e[0] in ("motion", "enter")]) >= 5, got)

        got = during("pad", slide([(400, 100), (600, 100)], 0, 100), "log2")
        a = len(events("log2"))
        check("(scrolling before the unplug)", [e for e in got if e[0] == "axis"], got)
        do("pad", "unplug")
        settle()
        check("unplugged in mid-scroll, the scroll ends", [e[2] for e in events("log2")[a:] if e[0] == "axis_stop"] == [0, 1], events("log2")[a:])
        cpu = "set -- $(cat /proc/$(pidof osmund-wm)/stat); echo $((${14} + ${15}))"
        t = int(vm.run(cpu))
        time.sleep(1)
        check("and nothing spins", int(vm.run(cpu)) - t <= 2)
        got = during("mouse", [[2, 0, 9], *SYN], "log2")
        check("the other devices carry on", len([e for e in got if e[0] in ("motion", "enter")]) == 1, got)
    finally:
        vm.close()
    print("FAILED: " + ", ".join(failures) if failures else "input devices: all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
