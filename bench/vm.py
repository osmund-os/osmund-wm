#!/usr/bin/env python3
"""A throwaway QEMU machine for testing osmund-wm as a real login session.

It boots the host's /usr (shared read-only) on a RAM disk with real systemd, udev, logind and virtual consoles, and
starts a login session on tty1. Nothing on the host's own screen, session or input devices is touched.
Needs KVM and a readable kernel image: `apt-get download linux-image-$(uname -r)` and `dpkg-deb -x` give one without root.
"""
import atexit
import json
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from pathlib import Path

# A stopped test must not leave its machine running: turn SIGTERM into a normal exit, which runs the atexit hooks
signal.signal(signal.SIGTERM, lambda *_: exit(143))

# The test user has our own uid: files in the shared directory then belong to it inside the machine too
UID = os.getuid()

INIT = r"""#!/bin/busybox sh
/bin/busybox mkdir -p /proc /sys /dev /new
/bin/busybox mount -t proc proc /proc
/bin/busybox mount -t sysfs sys /sys
/bin/busybox mount -t devtmpfs dev /dev
for m in /mods/*.ko; do /bin/busybox insmod $m; done
/bin/busybox mount -t tmpfs -o size=1500m root /new
cd /new
/bin/busybox mkdir -p usr etc/systemd/system etc/pam.d proc sys dev run tmp var/lib var/log root home/tester share
/bin/busybox chmod 1777 tmp
/bin/busybox mount -t 9p -o trans=virtio,version=9p2000.L,ro,cache=loose,msize=512000 usr usr
/bin/busybox mount -t 9p -o trans=virtio,version=9p2000.L,rw,msize=512000 share share
for l in bin sbin lib lib64; do /bin/busybox ln -s usr/$l $l; done
/bin/busybox ln -s ../run var/run
/bin/busybox cp -r /new/share/etc/. etc/
/bin/busybox chown -R @UID@:@UID@ home/tester
/bin/busybox mount --move /dev dev
/bin/busybox mount --move /proc proc
/bin/busybox mount --move /sys sys
exec /bin/busybox switch_root /new /usr/lib/systemd/systemd systemd.log_target=console systemd.show_status=0
"""

ETC = {
    "passwd": "root:x:0:0:root:/root:/bin/bash\ntester:x:@UID@:@UID@::/home/tester:/bin/bash\nmessagebus:x:101:101::/nonexistent:/usr/sbin/nologin\nsystemd-network:x:998:998::/:/usr/sbin/nologin\n",
    "group": "root:x:0:\ntty:x:5:\nvideo:x:44:\ninput:x:104:\nrender:x:105:\nkvm:x:106:\nsgx:x:107:\ndisk:x:6:\nlp:x:7:\ndialout:x:20:\ncdrom:x:24:\ntape:x:26:\naudio:x:29:\nmessagebus:x:101:\nclock:x:108:\ntester:x:@UID@:\n",
    "nsswitch.conf": "passwd: files\ngroup: files\n",
    "hostname": "osmvm\n",
    "fonts/fonts.conf": '<?xml version="1.0"?><!DOCTYPE fontconfig SYSTEM "fonts.dtd"><fontconfig><dir>/usr/share/fonts</dir><cachedir>/tmp/fc</cachedir></fontconfig>\n',
    # /usr is the host's, and some hosts (GitHub's machines among them) forbid sleep there. The last name wins.
    "systemd/sleep.conf.d/zz-osm.conf": "[Sleep]\nAllowSuspend=yes\n",
    "machine-id": "0123456789abcdef0123456789abcdef\n",
    "pam.d/osm": "auth required pam_permit.so\naccount required pam_permit.so\nsession required pam_systemd.so type=wayland class=user\n",
    "pam.d/systemd-user": "account required pam_permit.so\nsession required pam_permit.so\nsession optional pam_systemd.so\n",
    "systemd/system/osm.target": "[Unit]\nDescription=osmund-wm test\nRequires=dbus.socket\nWants=systemd-udevd.service systemd-udev-trigger.service systemd-logind.service osm-agent.service osm-session.service\nAfter=systemd-udev-trigger.service\nAllowIsolate=yes\n",
    "systemd/system/osm-agent.service": "[Service]\nExecStart=/usr/bin/python3 /share/agent.py\nRestart=always\n",
    "systemd/system/osm-session.service": "[Unit]\nAfter=systemd-logind.service dbus.service systemd-udev-settle.service\nWants=dbus.service systemd-udev-settle.service\n[Service]\nUser=tester\nPAMName=osm\nTTYPath=/dev/tty1\nTTYReset=yes\nTTYVHangup=yes\nStandardInput=tty\nStandardOutput=append:/share/session.log\nStandardError=append:/share/session.log\nWorkingDirectory=/home/tester\nExecStart=/bin/bash /share/session.sh\n",
}

# Runs commands as root for the host: drop NAME.sh in, get NAME.out and NAME.rc back
AGENT = r"""
import os, pathlib, subprocess, time
d = pathlib.Path('/share/cmd')
(d / 'up').write_text('1')
while True:
    for f in sorted(d.glob('*.sh')):
        r = subprocess.run(['/bin/bash', str(f)], capture_output=True, text=True)
        (d / (f.stem + '.out')).write_text(r.stdout + r.stderr)
        (d / (f.stem + '.tmp')).write_text(str(r.returncode))
        f.unlink()
        os.rename(d / (f.stem + '.tmp'), d / (f.stem + '.rc'))
    time.sleep(0.03)
"""

MODULES = ["netfs", "9pnet", "9pnet_virtio", "9p"]


def kernel_release(image: str) -> str:
    """The version inside a bzImage, so its modules are used even when the host runs another kernel."""
    data = Path(image).read_bytes()[:65536]
    at = int.from_bytes(data[0x20E:0x210], "little") + 0x200
    return data[at : data.index(b"\0", at)].split()[0].decode()


class VM:
    def __init__(self, kernel: str, session: str, files: dict[str, Path], qemu: list[str], serial: bool = False) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="osmvm_"))
        self.proc: subprocess.Popen | None = None
        atexit.register(self.close)
        self.share = self.dir / "share"
        (self.share / "cmd").mkdir(parents=True)
        for name, text in ETC.items():
            p = self.share / "etc" / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text.replace("@UID@", str(UID)))
        (self.share / "etc/systemd/system/default.target").symlink_to("osm.target")
        (self.share / "agent.py").write_text(AGENT)
        (self.share / "session.sh").write_text(session)
        for name, src in files.items():
            shutil.copy(src, self.share / name)
        self._initramfs(kernel_release(kernel))
        self.n = 0
        if serial:
            qemu = [*qemu, "-serial", f"unix:{self.dir}/serial,server=on,wait=off"]
        qmp = self.dir / "qmp"
        self.proc = subprocess.Popen(
            ["qemu-system-x86_64", "-enable-kvm", "-cpu", "host", "-smp", "4", "-m", "3G", "-display", "none", "-nodefaults", "-no-reboot",
             "-kernel", kernel, "-initrd", str(self.dir / "initrd"), "-append", "console=ttyS0 quiet rdinit=/init",
             "-serial", f"file:{self.dir}/console.log", "-qmp", f"unix:{qmp},server=on,wait=off",
             "-virtfs", "local,path=/usr,mount_tag=usr,security_model=none,readonly=on,multidevs=remap",
             "-virtfs", f"local,path={self.share},mount_tag=share,security_model=none", *qemu],
            stderr=open(self.dir / "qemu.log", "w"),
        )
        self.qmp = socket.socket(socket.AF_UNIX)
        for _ in range(100):
            try:
                self.qmp.connect(str(qmp))
                break
            except OSError:
                time.sleep(0.05)
        self.qf = self.qmp.makefile("rw")
        if serial:
            self.tty = socket.socket(socket.AF_UNIX)
            self.tty.connect(f"{self.dir}/serial")
            self.tty.settimeout(20)
        self.qf.readline()
        self.cmd("qmp_capabilities")
        self.wait(lambda: (self.share / "cmd/up").exists(), 180, "the machine to boot")

    def _initramfs(self, release: str) -> None:
        root = self.dir / "initrd.d"
        (root / "bin").mkdir(parents=True)
        (root / "mods").mkdir()
        shutil.copy(shutil.which("busybox"), root / "bin/busybox")
        for i, m in enumerate(MODULES):
            src = subprocess.run(["modinfo", "-k", release, "-F", "filename", m], capture_output=True, text=True).stdout.strip()
            if src.endswith(".zst"):
                subprocess.run(["zstd", "-qdc", src], stdout=open(root / f"mods/{i}-{m}.ko", "wb"), check=True)
            elif src.startswith("/"):
                shutil.copy(src, root / f"mods/{i}-{m}.ko")
        assert any((root / "mods").iterdir()), f"no 9p modules for kernel {release}: install its linux-modules package"
        (root / "init").write_text(INIT.replace("@UID@", str(UID)))
        (root / "init").chmod(0o755)
        names = "\n".join(str(p.relative_to(root)) for p in sorted(root.rglob("*")))
        subprocess.run(["busybox", "cpio", "-o", "-H", "newc"], cwd=root, input=names.encode(), stdout=open(self.dir / "initrd", "wb"), stderr=subprocess.DEVNULL, check=True)

    def cmd(self, name: str, **args) -> dict:
        self.qf.write(json.dumps({"execute": name, "arguments": args}) + "\n")
        self.qf.flush()
        while True:
            r = json.loads(self.qf.readline())
            if "return" in r or "error" in r:
                return r

    def wait(self, cond, secs: float, what: str) -> None:
        end = time.monotonic() + secs
        while time.monotonic() < end:
            if cond():
                return
            if self.proc.poll() is not None:
                break
            time.sleep(0.05)
        tail = (self.dir / "console.log").read_text(errors="replace")[-3000:]
        raise TimeoutError(f"gave up waiting for {what}\n{tail}\n{(self.dir / 'qemu.log').read_text()[-500:]}")

    def run(self, script: str, secs: float = 20) -> str:
        """Runs `script` in the machine as root and returns its output."""
        self.n += 1
        stem = f"{self.n:04d}"
        tmp = self.share / "cmd" / f"{stem}.new"
        tmp.write_text(script)
        rc = self.share / "cmd" / f"{stem}.rc"
        tmp.rename(tmp.with_suffix(".sh"))
        self.wait(rc.exists, secs, f"`{script[:60]}`")
        return (self.share / "cmd" / f"{stem}.out").read_text().strip()

    def serial_start(self, script: str) -> None:
        """Starts `script` in a shell the test keeps on /dev/ttyS1; `serial_result` waits for it to finish."""
        self.n += 1
        # The shell echoes the line: the quotes keep the echo from looking like the markers
        self.tty.sendall(f"echo 'BE''GIN{self.n}'; {script}; echo 'E''ND{self.n}'\n".encode())

    def serial_so_far(self) -> str:
        """What the machine has answered, finished or not."""
        self.tty.settimeout(1)
        out = b""
        try:
            while chunk := self.tty.recv(65536):
                out += chunk
        except TimeoutError:
            pass
        self.tty.settimeout(20)
        return out.decode(errors="replace")

    def serial_result(self) -> str:
        out = b""
        while f"END{self.n}".encode() not in out:
            out += self.tty.recv(65536)
        return out.decode(errors="replace").split(f"BEGIN{self.n}")[-1].split(f"END{self.n}")[0].replace("\r", "").strip()

    def serial(self, script: str) -> str:
        self.serial_start(script)
        return self.serial_result()

    def keys(self, *chord: str) -> None:
        """Presses a chord on the virtual keyboard, then releases it."""
        for down in (True, False):
            order = chord if down else chord[::-1]
            self.cmd("input-send-event", events=[{"type": "key", "data": {"down": down, "key": {"type": "qcode", "data": k}}} for k in order])
            time.sleep(0.04)

    def type(self, text: str) -> None:
        for ch in text:
            self.keys({"\n": "ret", " ": "spc"}.get(ch, ch))

    def screenshot(self, path: Path) -> None:
        self.cmd("screendump", filename=str(path), format="png")

    def close(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        shutil.rmtree(self.dir, ignore_errors=True)
