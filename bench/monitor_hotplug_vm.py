#!/usr/bin/env python3
"""Plugs and unplugs the screens of a running osmund-wm login session, in a virtual machine.

The screens are the kernel's own virtual ones (vkms), so the hotplug events and connector states are the real thing.
Usage: monitor_hotplug_vm.py KERNEL [path/to/osmund-wm]
"""
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from login_safety import CONF, SESSION, check, client, eventually, failures, hyprctl  # noqa: E402
from vm import VM  # noqa: E402

HERE = Path(__file__).resolve().parent
KERNEL = sys.argv[1]
WM = Path(sys.argv[2]) if len(sys.argv) > 2 else HERE.parent / "build" / "osmund-wm"

# Two screens, each with its own CRTC. The first is connected.
SCREENS = r"""
mount -t configfs none /sys/kernel/config 2>/dev/null
modprobe vkms create_default_dev=0
mkdir /sys/kernel/config/vkms/two && cd /sys/kernel/config/vkms/two
for i in 0 1; do
  mkdir planes/p$i crtcs/c$i encoders/e$i connectors/n$i
  echo 1 >planes/p$i/type
  ln -s $PWD/crtcs/c$i planes/p$i/possible_crtcs/c$i
  ln -s $PWD/crtcs/c$i encoders/e$i/possible_crtcs/c$i
  ln -s $PWD/encoders/e$i connectors/n$i/possible_encoders/e$i
done
echo 1 >connectors/n0/status; echo 2 >connectors/n1/status; echo 1 >enabled; sleep 0.5
ls /dev/dri
"""


def main() -> int:
    vm = VM(KERNEL, SESSION, {"osmund-wm": WM}, [])
    s = vm.share
    # Different scales show which screen's rule is in force
    (s / "hypr.conf").write_text(CONF + "\nmonitor = Virtual-1, preferred, auto, 1\nmonitor = Virtual-2, preferred, auto, 2\n")
    read = lambda f: (s / f).read_text(errors="replace") if (s / f).exists() else ""  # noqa: E731

    def plug(n: int, on: bool) -> None:
        vm.run(f"echo {1 if on else 2} >/sys/kernel/config/vkms/two/connectors/n{n - 1}/status")

    def lit() -> list[str]:
        """The screens the kernel is driving right now."""
        state = vm.run("cat $(ls -d /sys/kernel/debug/dri/*/state | head -1)")
        active = set(re.findall(r"^crtc\[\d+\]: (\S+)\n(?:\t.*\n)*?\tactive=1", state, re.M))
        return [c for c, crtc in re.findall(r"^connector\[\d+\]: (\S+)\n\tcrtc=(\S+)", state, re.M) if crtc in active]

    def monitors() -> dict:
        """Each monitor: scale, workspace, place, and whether it has the focus."""
        return {m["name"]: (float(m["scale"]), m["activeWorkspace"]["id"], m["x"], m["focused"]) for m in json.loads(hyprctl(vm, "j/monitors"))}

    def window() -> tuple:
        """Which monitor the window is on, its place on it, and its size."""
        w = json.loads(hyprctl(vm, "j/clients"))
        if not w:
            return ()
        m = next(m for m in json.loads(hyprctl(vm, "j/monitors")) if m["id"] == w[0]["monitor"])
        return m["name"], w[0]["at"][0] - m["x"], w[0]["at"][1] - m["y"], *w[0]["size"]

    def types(word: str) -> bool:
        vm.type(word + "\n")
        return eventually(lambda: read("typed").endswith(word + "\n"), 5)

    try:
        eventually(lambda: "1" in read("wm.rc"), 40)  # the first start finds no screen
        out = vm.run(SCREENS)
        if "card" not in out:
            print(f"SKIPPED: this kernel can't create virtual screens while running (vkms configfs)\n{out[-600:]}")
            return 77
        for f in ("wm.rc", "wm.log", "wm.err"):
            (s / f).unlink(missing_ok=True)
        vm.run("mount -t debugfs none /sys/kernel/debug 2>/dev/null; systemctl stop osm-session; sleep 0.5; systemctl start --no-block osm-session")
        if not eventually(lambda: "READY" in read("wm.log"), 30):
            check("starts", False, (out, read("wm.err")))
            return 1
        client(vm, "/share/typed")
        both = ["Virtual-1", "Virtual-2"]
        check("starts on the connected screen", lit() == ["Virtual-1"] and list(monitors()) == ["Virtual-1"], (lit(), monitors()))
        full = window()
        check("and can be typed on", types("one"), read("typed"))

        plug(2, True)
        check("a second screen lights up beside it", eventually(lambda: lit() == both), (lit(), read("wm.err")))
        m = monitors()
        check("with its own scale and workspace, without taking the focus", m == {"Virtual-1": (1.0, 1, 0, True), "Virtual-2": (2.0, 2, 1024, False)}, m)
        check("and the window stays where it was", window() == full and types("two"), (full, window()))
        hyprctl(vm, "dispatch movewindow mon:Virtual-2")
        half = window()
        check("the window can be moved to it", half[0] == "Virtual-2" and half[3] < full[3] * 0.6 and types("there"), (full, half))

        plug(1, False)
        check("pulling out the first leaves the second", eventually(lambda: lit() == ["Virtual-2"] and list(monitors()) == ["Virtual-2"]), (lit(), monitors()))
        check("untouched", window() == half and types("still"), (half, window()))
        plug(1, True)
        check("it lights up again when it returns", eventually(lambda: lit() == both), lit())
        m = monitors()
        check("in its old place", m.get("Virtual-1", (0, 0, -1))[2] == 0 and m["Virtual-2"][2] == 1024, m)

        plug(2, False)
        check("pulling out the one with the window moves it to the other", eventually(lambda: lit() == ["Virtual-1"] and window()[:1] == ("Virtual-1",)), (lit(), window()))
        check("where it fits and can be typed on", window() == full and types("moved"), (full, window()))
        plug(2, True)
        check("and it goes back when that screen returns", eventually(lambda: lit() == both and window() == half), (lit(), half, window()))
        check("with typing", types("home"), (read("typed"), monitors()))

        plug(1, False)
        plug(2, False)
        check("with no screen left it says so", eventually(lambda: "waiting for one" in read("wm.err")), read("wm.err"))
        cpu = "set -- $(cat /proc/$(pidof osmund-wm)/stat); echo $((${14} + ${15}))"
        check("the session lives on", types("blind") and not read("wm.rc"), (read("typed"), read("wm.rc")))
        time.sleep(0.5)
        t = int(vm.run(cpu))
        time.sleep(1)
        check("and sits idle", int(vm.run(cpu)) - t <= 2)
        plug(1, True)
        check("a screen brings the picture back", eventually(lambda: lit() == ["Virtual-1"] and list(monitors()) == ["Virtual-1"]), (lit(), monitors()))
        check("with the window on it", window() == full and types("seen"), (full, window()))

        active = lambda: vm.run("cat /sys/class/tty/tty0/active")  # noqa: E731
        vm.keys("ctrl", "alt", "f2")
        eventually(lambda: active() == "tty2")
        plug(2, True)
        time.sleep(0.5)
        vm.keys("ctrl", "alt", "f1")
        eventually(lambda: active() == "tty1")
        check("a change while on another console is noticed on return", eventually(lambda: lit() == both), (lit(), read("wm.err")))
        check("and typing works", types("back"), read("typed"))

        hyprctl(vm, "dispatch dpms off Virtual-2")
        check("one screen can be switched off alone", eventually(lambda: lit() == ["Virtual-1"]) and types("alone"), lit())
        hyprctl(vm, "dispatch dpms off")
        check("and all of them", eventually(lambda: lit() == []), lit())
        plug(1, False)
        plug(1, True)
        check("they stay dark when a cable moves", not eventually(lambda: lit() != [], 2), lit())
        hyprctl(vm, "dispatch dpms on")
        check("and all light up when switched on", eventually(lambda: lit() == both), lit())
        for i in range(8):  # a loose cable
            plug(2, i % 2 == 1)
        check("a loose cable ends with both lit", eventually(lambda: lit() == both) and types("end"), (lit(), read("typed"), read("wm.err")[-300:]))

        # What each screen really shows, read back from the kernel
        hyprctl(vm, "dispatch focusmonitor Virtual-1")
        fbs = re.findall(r"^plane\[\d+\]: \S+\n\tcrtc=(crtc-\d)\n\tfb=(\d+)", vm.run("cat $(ls -d /sys/kernel/debug/dri/*/state | head -1)"), re.M)
        check("each screen has a picture of its own", len(fbs) == 2 and len({f for _, f in fbs}) == 2, fbs)
    finally:
        vm.close()
    print("FAILED: " + ", ".join(failures) if failures else "monitor hotplug: all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
