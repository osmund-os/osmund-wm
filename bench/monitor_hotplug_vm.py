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

    def monitor() -> tuple:
        m = json.loads(hyprctl(vm, "j/monitors"))[0]
        return m["name"], float(m["scale"])

    def window() -> list[int]:
        w = json.loads(hyprctl(vm, "j/clients"))
        return [*w[0]["at"], *w[0]["size"]] if w else []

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
        check("starts on the connected screen", lit() == ["Virtual-1"] and monitor() == ("Virtual-1", 1.0), (lit(), monitor()))
        full = window()
        check("and can be typed on", types("one"), read("typed"))

        plug(2, True)
        time.sleep(1)
        check("another screen being plugged in changes nothing yet", lit() == ["Virtual-1"], lit())
        plug(1, False)
        check("pulling out the one in use moves to the other", eventually(lambda: lit() == ["Virtual-2"]), (lit(), read("wm.err")))
        check("with that screen's own scale", monitor() == ("Virtual-2", 2.0), monitor())
        half = window()
        check("the window fits it", bool(half) and half[2] < full[2] * 0.6 and half[0] + half[2] <= 512 and half[1] + half[3] <= 384, (full, half))
        check("and typing carries on", types("two"), read("typed"))

        plug(2, False)
        check("with no screen left it says so", eventually(lambda: "waiting for one" in read("wm.err")), read("wm.err"))
        cpu = "set -- $(cat /proc/$(pidof osmund-wm)/stat); echo $((${14} + ${15}))"
        check("the session lives on", types("blind") and not read("wm.rc"), (read("typed"), read("wm.rc")))
        time.sleep(0.5)
        t = int(vm.run(cpu))
        time.sleep(1)
        check("and sits idle", int(vm.run(cpu)) - t <= 2)
        plug(2, True)
        check("plugging one in brings the picture back", eventually(lambda: lit() == ["Virtual-2"]), lit())
        plug(1, True)
        check("the first screen is used again when it returns", eventually(lambda: lit() == ["Virtual-1"] and monitor() == ("Virtual-1", 1.0)), (lit(), monitor()))
        check("with the window as it was", eventually(lambda: window() == full), (full, window()))

        active = lambda: vm.run("cat /sys/class/tty/tty0/active")  # noqa: E731
        vm.keys("ctrl", "alt", "f2")
        eventually(lambda: active() == "tty2")
        plug(1, False)
        time.sleep(0.5)
        vm.keys("ctrl", "alt", "f1")
        eventually(lambda: active() == "tty1")
        check("a change while on another console is noticed on return", eventually(lambda: lit() == ["Virtual-2"]), (lit(), read("wm.err")))
        check("and typing works", types("back"), read("typed"))

        hyprctl(vm, "dispatch dpms off")
        eventually(lambda: lit() == [])
        plug(1, True)
        check("a screen that is switched off stays dark when a cable moves", not eventually(lambda: lit() != [], 2) and monitor()[0] == "Virtual-1", (lit(), monitor()))
        hyprctl(vm, "dispatch dpms on")
        check("and lights up when switched on", eventually(lambda: lit() == ["Virtual-1"]), lit())
        for i in range(8):  # a loose cable
            plug(1, i % 2 == 1)
        check("a loose cable ends on the right screen", eventually(lambda: lit() == ["Virtual-1"]) and types("end"), (lit(), read("typed"), read("wm.err")[-300:]))
    finally:
        vm.close()
    print("FAILED: " + ", ".join(failures) if failures else "monitor hotplug: all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
