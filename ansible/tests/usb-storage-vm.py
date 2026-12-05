#!/usr/bin/env python3
"""Tests disable-usb-storage.yml and enable-usb-storage.yml on Ubuntu VMs with emulated USB devices.

Each release boots in QEMU from the official cloud image with a USB keyboard,
a USB tablet, a USB stick and a UAS disk attached, then goes through:

  baseline  both drivers load and both disks appear
  mounted   with the stick mounted, the playbook refuses and changes nothing
  block     the playbook unloads the drivers; keyboard and tablet stay bound
  rerun     a second run changes nothing
  hotplug   a stick plugged in afterwards gets no driver
  reboot    after a reboot with the sticks plugged in, no driver loads
  stale     with the initramfs from before the block, the stick's files are
            readable after a reboot, so the reboot check can fail
  heal      the playbook rebuilds that initramfs, and the block holds after
            another reboot
  enable    enable-usb-storage.yml makes the drives left plugged in readable
            and rebuilds the initramfs without the block; a second run
            changes nothing
  restale   with the blocked initramfs put back, it rebuilds that again
  replug    a stick plugged in afterwards works, and so do all four drives
            after a reboot

Run it from the ansible directory, for example:

  python3 tests/usb-storage-vm.py --release focal noble \\
      --ansible-playbook ~/ansible-2.19/bin/ansible-playbook

Ubuntu 20.04 needs ansible-core 2.19 (see README.md). Needs QEMU, OpenSSH and
xorriso (or genisoimage). Guests match the host architecture, so they run
with hardware acceleration; --arch picks another, emulated and much slower.
Images are cached in tests/.cache. Each release works in its own directory,
kept on failure with the QEMU, console and Ansible logs.
"""

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ANSIBLE_DIR = Path(__file__).resolve().parent.parent
CACHE = ANSIBLE_DIR / "tests" / ".cache"
DISABLE = "playbooks/disable-usb-storage.yml"
ENABLE = "playbooks/enable-usb-storage.yml"
BLOCK_IN_INITRAMFS = "etc/modprobe.d/contest-usb-storage.conf"
RELEASES = {"focal": "20.04", "jammy": "22.04", "noble": "24.04"}
MIB = 1024 * 1024
# Each emulated disk gets its own size so that the guest's disks can be told
# apart by size alone.
DISK_SIZES = {"stick1": 64 * MIB, "uas": 96 * MIB, "stick2": 48 * MIB, "stick3": 32 * MIB}
DISK_BY_SIZE = {size: name for name, size in DISK_SIZES.items()}
# -F /dev/null keeps the user's ~/.ssh/config, connection sharing included,
# out of the test.
SSH_OPTIONS = [
    "-F", "/dev/null",
    "-o", "StrictHostKeyChecking=no",
    "-o", "UserKnownHostsFile=/dev/null",
    "-o", "IdentitiesOnly=yes",
    "-o", "LogLevel=ERROR",
    "-o", "ConnectTimeout=5",
]

# Prints the USB storage state of the guest, one key=value line each, values
# separated by commas.
STATE_SCRIPT = r"""
udevadm settle --timeout=30
printf 'modules='; for m in usb_storage uas; do [ -e /sys/module/$m ] && printf '%s,' $m; done; echo
printf 'holders='; ls /sys/module/usb_storage/holders 2>/dev/null | tr '\n' ,; echo
printf 'disks='; lsblk -dbnro NAME,TRAN,SIZE | awk '$2 == "usb" { printf "%s:%s,", $1, $3 }'; echo
printf 'storage='
for i in /sys/bus/usb/devices/*:*; do
  [ "$(cat "$i/bInterfaceClass" 2>/dev/null)" = 08 ] || continue
  if [ -e "$i/driver" ]; then driver=$(basename "$(readlink "$i/driver")"); else driver=none; fi
  printf '%s=%s,' "$(basename "$i")" "$driver"
done; echo
printf 'hid='; ls /sys/bus/usb/drivers/usbhid | grep -c :
printf 'block='; [ -e /etc/modprobe.d/contest-usb-storage.conf ] && echo yes || echo no
"""


class TestFailure(Exception):
    pass


class State:
    def __init__(self, text):
        values = dict(line.split("=", 1) for line in text.strip().splitlines())
        items = {key: [v for v in value.split(",") if v] for key, value in values.items()}
        self.text = text.strip()
        self.modules = set(items["modules"])
        self.holders = set(items["holders"])
        # Device name of each emulated disk the guest sees, e.g. {"stick1": "sda"}.
        self.disks = {}
        for entry in items["disks"]:
            device, size = entry.split(":")
            self.disks[DISK_BY_SIZE.get(int(size), "unknown " + entry)] = device
        # Driver of each USB storage interface, "none" when unbound.
        self.storage = dict(entry.split("=") for entry in items["storage"])
        self.hid = int(values["hid"])
        self.block = values["block"] == "yes"

    def unbound(self):
        return all(driver == "none" for driver in self.storage.values())


class QMP:
    """Minimal QEMU Machine Protocol client."""

    def __init__(self, path, timeout=30):
        deadline = time.monotonic() + timeout
        while True:
            try:
                self.sock = socket.socket(socket.AF_UNIX)
                self.sock.connect(str(path))
                break
            except OSError:
                self.sock.close()
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.5)
        self.file = self.sock.makefile("rw")
        self.file.readline()  # greeting
        self.execute("qmp_capabilities")

    def execute(self, command, **arguments):
        self.file.write(json.dumps({"execute": command, "arguments": arguments}) + "\n")
        self.file.flush()
        while True:
            message = json.loads(self.file.readline())
            if "return" in message:
                return message["return"]
            if "error" in message:
                raise RuntimeError(f"QMP {command}: {message['error']['desc']}")
            # Anything else is an asynchronous event.

    def close(self):
        self.sock.close()


def run(command, **kwargs):
    return subprocess.run(command, check=True, text=True, capture_output=True, **kwargs)


def host_arch():
    return {"arm64": "arm64", "aarch64": "arm64", "x86_64": "amd64", "AMD64": "amd64"}[platform.machine()]


def accelerator(arch):
    if arch != host_arch():
        return "tcg"
    if sys.platform == "darwin":
        return "hvf"
    return "kvm" if os.access("/dev/kvm", os.R_OK | os.W_OK) else "tcg"


def uefi_firmware():
    """Returns the code and variable store of the arm64 UEFI firmware."""
    qemu = shutil.which("qemu-system-aarch64")
    candidates = []
    if qemu:
        share = Path(qemu).resolve().parent.parent / "share" / "qemu"
        candidates.append((share / "edk2-aarch64-code.fd", share / "edk2-arm-vars.fd"))
    candidates.append((Path("/usr/share/AAVMF/AAVMF_CODE.fd"), Path("/usr/share/AAVMF/AAVMF_VARS.fd")))
    for code, variables in candidates:
        if code.exists() and variables.exists():
            return code, variables
    raise SystemExit("No arm64 UEFI firmware found (edk2-aarch64-code.fd or AAVMF_CODE.fd).")


def cloud_image(release, arch):
    """Downloads the release's cloud image into the cache once and verifies it."""
    name = f"ubuntu-{RELEASES[release]}-server-cloudimg-{arch}.img"
    path = CACHE / name
    verified = CACHE / (name + ".sha256")
    if path.exists() and verified.exists():
        return path
    url = f"https://cloud-images.ubuntu.com/releases/{release}/release/"
    sums = run(["curl", "-sSfL", url + "SHA256SUMS"]).stdout
    expected = next(line.split()[0] for line in sums.splitlines() if line.split()[-1].lstrip("*") == name)
    CACHE.mkdir(parents=True, exist_ok=True)
    for attempt in ("cached", "downloaded"):
        if attempt == "downloaded" or not path.exists():
            print(f"Downloading {url}{name}", flush=True)
            subprocess.run(["curl", "-sSfL", "-o", f"{path}.part", url + name], check=True)
            os.replace(f"{path}.part", path)
        digest = hashlib.sha256()
        with open(path, "rb") as image:
            for chunk in iter(lambda: image.read(MIB), b""):
                digest.update(chunk)
        if digest.hexdigest() == expected:
            verified.write_text(expected + "\n")
            return path
    raise SystemExit(f"{name} does not match {url}SHA256SUMS.")


def make_iso(output, files):
    for tool in ("xorriso", "genisoimage", "mkisofs"):
        if shutil.which(tool):
            prefix = [tool, "-as", "mkisofs"] if tool == "xorriso" else [tool]
            run(prefix + ["-quiet", "-o", str(output), "-V", "cidata", "-J", "-r", *map(str, files)])
            return
    raise SystemExit("Needs xorriso or genisoimage to build the cloud-init seed.")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class VM:
    def __init__(self, release, arch, work, ansible_playbook):
        self.release = release
        self.arch = arch
        self.accel = accelerator(arch)
        self.slow = 1 if self.accel != "tcg" else 6
        self.work = work
        self.port = free_port()
        self.key = work / "id_ed25519"
        self.inventory = work / "inventory.yml"
        self.ansible_playbook = ansible_playbook
        self.runs = 0
        self.process = None
        self.qmp = None

    def prepare(self):
        run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.key)])
        public_key = (self.work / "id_ed25519.pub").read_text().strip()
        image = cloud_image(self.release, self.arch)
        run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", str(image),
             str(self.work / "root.qcow2"), "10G"])
        for name, size in DISK_SIZES.items():
            with open(self.work / f"{name}.img", "wb") as disk:
                disk.truncate(size)
        (self.work / "user-data").write_text(
            "#cloud-config\n"
            + json.dumps({
                "users": [{
                    "name": "tester",
                    "sudo": "ALL=(ALL) NOPASSWD:ALL",
                    "shell": "/bin/bash",
                    "lock_passwd": True,
                    "ssh_authorized_keys": [public_key],
                }],
                "ssh_pwauth": False,
                # Keeps apt from installing a kernel or rebuilding the
                # initramfs in the middle of the test.
                "runcmd": [["systemctl", "disable", "--now", "apt-daily.timer",
                            "apt-daily-upgrade.timer", "unattended-upgrades.service"]],
            })
            + "\n"
        )
        (self.work / "meta-data").write_text("instance-id: usb-storage-test\nlocal-hostname: usbtest\n")
        make_iso(self.work / "seed.iso", [self.work / "user-data", self.work / "meta-data"])
        self.inventory.write_text(json.dumps({"all": {"children": {"contestants": {"hosts": {
            f"vm-{self.release}": {
                "ansible_host": "127.0.0.1",
                "ansible_port": self.port,
                "ansible_user": "tester",
                "ansible_ssh_private_key_file": str(self.key),
                "ansible_ssh_common_args": " ".join(SSH_OPTIONS[:8]),
            }
        }}}}}, indent=2))

    def qemu_command(self):
        cpu = "max" if self.accel == "tcg" else "host"
        if self.arch == "arm64":
            code, variables = uefi_firmware()
            shutil.copyfile(variables, self.work / "vars.fd")
            command = ["qemu-system-aarch64", "-machine", f"virt,accel={self.accel}", "-cpu", cpu,
                       "-drive", f"if=pflash,format=raw,readonly=on,file={code}",
                       "-drive", f"if=pflash,format=raw,file={self.work / 'vars.fd'}"]
        else:
            command = ["qemu-system-x86_64", "-machine", f"q35,accel={self.accel}", "-cpu", cpu]
        w = self.work
        return command + [
            "-smp", "2", "-m", "2048", "-display", "none", "-monitor", "none",
            "-serial", f"file:{w / 'console.log'}",
            "-qmp", f"unix:{w / 'qmp.sock'},server=on,wait=off",
            "-drive", f"if=none,id=root,format=qcow2,file={w / 'root.qcow2'}",
            "-device", "virtio-blk-pci,drive=root,bootindex=0",
            "-drive", f"if=none,id=seed,format=raw,readonly=on,file={w / 'seed.iso'}",
            "-device", "virtio-blk-pci,drive=seed",
            "-netdev", f"user,id=net,hostfwd=tcp:127.0.0.1:{self.port}-:22",
            "-device", "virtio-net-pci,netdev=net",
            "-device", "qemu-xhci,id=xhci,p2=8,p3=8",
            "-device", "usb-kbd,bus=xhci.0",
            "-device", "usb-tablet,bus=xhci.0",
            "-drive", f"if=none,id=stick1,format=raw,file={w / 'stick1.img'}",
            "-device", "usb-storage,bus=xhci.0,drive=stick1",
            "-drive", f"if=none,id=uas-disk,format=raw,file={w / 'uas.img'}",
            "-device", "usb-uas,id=uas,bus=xhci.0",
            "-device", "scsi-hd,bus=uas.0,scsi-id=0,lun=0,drive=uas-disk",
        ]

    def start(self):
        log = open(self.work / "qemu.log", "w")
        self.process = subprocess.Popen(self.qemu_command(), stdout=log, stderr=subprocess.STDOUT)
        self.qmp = QMP(self.work / "qmp.sock")

    def stop(self):
        if self.qmp:
            try:
                self.qmp.execute("quit")
            except (OSError, RuntimeError, ValueError):
                pass
            self.qmp.close()
        if self.process and self.process.poll() is None:
            try:
                self.process.wait(30)
            except subprocess.TimeoutExpired:
                self.process.kill()

    def ssh(self, script, check=True, timeout=600):
        """Runs a shell script as root in the guest and returns its output."""
        result = subprocess.run(
            ["ssh", *SSH_OPTIONS, "-i", str(self.key), "-p", str(self.port),
             "tester@127.0.0.1", "sudo sh -s"],
            input=script, text=True, capture_output=True, timeout=timeout * self.slow,
        )
        if check and result.returncode != 0:
            raise TestFailure(f"Guest command failed ({result.returncode}):\n{script}\n{result.stdout}{result.stderr}")
        return result.stdout

    def wait_for_ssh(self, timeout=600):
        deadline = time.monotonic() + timeout * self.slow
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise TestFailure(f"QEMU exited; see {self.work / 'qemu.log'}")
            try:
                if self.ssh("echo up", check=False, timeout=20).strip() == "up":
                    return
            except subprocess.TimeoutExpired:
                pass
            time.sleep(3)
        raise TestFailure(f"No SSH after {timeout * self.slow} s; see {self.work / 'console.log'}")

    def boot_id(self):
        return self.ssh("cat /proc/sys/kernel/random/boot_id", check=False, timeout=20).strip()

    def reboot(self):
        old = self.boot_id()
        self.ssh("systemctl reboot", check=False, timeout=20)
        deadline = time.monotonic() + 600 * self.slow
        while time.monotonic() < deadline:
            time.sleep(5)
            try:
                current = self.boot_id()
            except subprocess.TimeoutExpired:
                continue
            if current and current != old:
                return
        raise TestFailure(f"The guest did not come back after a reboot; see {self.work / 'console.log'}")

    def state(self):
        return State(self.ssh(STATE_SCRIPT))

    def plug(self, name):
        """Plugs in the stick of that name, as a user would."""
        self.qmp.execute("blockdev-add", driver="raw", **{"node-name": name},
                         file={"driver": "file", "filename": str(self.work / f"{name}.img")})
        self.qmp.execute("device_add", driver="usb-storage", id=f"{name}-device", drive=name, bus="xhci.0")

    def wait_for(self, condition, timeout=30):
        """Returns the guest state once condition holds for it, or at the timeout."""
        deadline = time.monotonic() + timeout * self.slow
        while True:
            state = self.state()
            if condition(state) or time.monotonic() > deadline:
                return state
            time.sleep(1)

    def ansible_run(self, command):
        self.runs += 1
        env = dict(os.environ, ANSIBLE_HOST_KEY_CHECKING="False", ANSIBLE_NOCOLOR="1")
        result = subprocess.run(command, cwd=ANSIBLE_DIR, env=env, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        (self.work / f"ansible-{self.runs}.log").write_text(" ".join(command) + "\n\n" + result.stdout)
        return result

    def playbook(self, playbook=DISABLE):
        """Runs the playbook; returns its exit code, output and changed count."""
        result = self.ansible_run([self.ansible_playbook, "-i", str(self.inventory), playbook])
        recap = re.search(r"changed=(\d+)", result.stdout)
        return result.returncode, result.stdout, int(recap.group(1)) if recap else None

    def initramfs_blocked(self, kernel):
        """Whether the kernel's initramfs carries the block."""
        out = self.ssh(f"lsinitramfs /boot/initrd.img-{kernel} | grep -cxF {BLOCK_IN_INITRAMFS}", check=False)
        return out.strip() != "0"


def expect(condition, message, state=None):
    if not condition:
        details = f"\n--- guest state ---\n{state.text}" if state else ""
        raise TestFailure(message + details)


def test_release(vm, log):
    vm.prepare()
    vm.start()
    vm.wait_for_ssh()
    vm.ssh("cloud-init status --wait >/dev/null", check=False, timeout=900)
    kernel = vm.ssh("uname -r").strip()
    log(f"booted kernel {kernel} ({vm.accel})")

    s = vm.state()
    expect(s.modules == {"usb_storage", "uas"}, "baseline: both drivers should be loaded", s)
    expect(set(s.disks) == {"stick1", "uas"}, "baseline: the stick and the UAS disk should appear", s)
    expect("uas" in s.holders, "baseline: uas should hold usb_storage", s)
    expect(s.hid == 2, "baseline: keyboard and tablet should be bound to usbhid", s)
    vm.ssh(f"cp /boot/initrd.img-{kernel} /var/tmp/initrd.preblock")
    log("baseline: both drivers loaded, stick and UAS disk visible, keyboard and tablet on usbhid")

    stick = s.disks["stick1"]
    vm.ssh(f"mkfs.ext4 -q /dev/{stick} && mount /dev/{stick} /mnt && echo contest > /mnt/marker && sync")
    rc, out, _ = vm.playbook()
    s = vm.state()
    expect(rc != 0 and "USB disks are in use" in out, "mounted: the playbook should refuse", s)
    expect(not s.block and s.modules == {"usb_storage", "uas"}, "mounted: nothing should change", s)
    vm.ssh("umount /mnt")
    log("mounted: refused, nothing changed")

    rc, out, _ = vm.playbook()
    s = vm.state()
    expect(rc == 0, f"block: the playbook failed; see {vm.work}/ansible-{vm.runs}.log", s)
    expect(s.block and not s.modules and not s.disks, "block: drivers should be gone with no USB disk left", s)
    expect(len(s.storage) == 2 and s.unbound(), "block: both devices should stay plugged in without a driver", s)
    expect(s.hid == 2, "block: keyboard and tablet should stay on usbhid", s)
    log("block: drivers unloaded, devices left without a driver, keyboard and tablet unaffected")

    rc, out, changed = vm.playbook()
    expect(rc == 0 and changed == 0, f"rerun: expected no changes, got changed={changed}")
    log("rerun: changed=0")

    vm.plug("stick2")
    s = vm.wait_for(lambda s: len(s.storage) == 3)
    expect(len(s.storage) == 3, "hotplug: the new stick should be enumerated", s)
    expect(s.unbound() and not s.modules and not s.disks, "hotplug: the new stick should get no driver", s)
    log("hotplug: new stick enumerated, no driver loaded")

    vm.reboot()
    s = vm.state()
    expect(len(s.storage) == 3 and s.unbound(), "reboot: all three devices should be there without a driver", s)
    expect(not s.modules and not s.disks, "reboot: no driver should load", s)
    expect(s.hid == 2, "reboot: keyboard and tablet should be on usbhid", s)
    log("reboot: no driver loaded, keyboard and tablet on usbhid")

    vm.ssh(f"cp /var/tmp/initrd.preblock /boot/initrd.img-{kernel}")
    vm.reboot()
    s = vm.state()
    expect("usb_storage" in s.modules and "stick1" in s.disks,
           "stale: with the old initramfs the stick should be back, or this test cannot catch a stale one", s)
    marker = vm.ssh(f"mount -o ro /dev/{s.disks['stick1']} /mnt && cat /mnt/marker; umount /mnt").strip()
    expect(marker == "contest", f"stale: expected to read the stick's file, got {marker!r}", s)
    log("stale: old initramfs loads the driver at boot and the stick's file is readable")

    rc, out, _ = vm.playbook()
    rebuilt = re.search(r"TASK \[Rebuild[^\n]*\n(changed: [^\n]*\n)+", out)
    s = vm.state()
    expect(rc == 0 and rebuilt, f"heal: the playbook should rebuild the initramfs; see {vm.work}/ansible-{vm.runs}.log", s)
    expect(not s.modules and not s.disks, "heal: the drivers should be unloaded again", s)
    vm.reboot()
    s = vm.state()
    expect(not s.modules and not s.disks and s.hid == 2, "heal: the block should hold after a reboot", s)
    log("heal: initramfs rebuilt, block holds after reboot")

    plugged = {"stick1", "uas", "stick2"}
    expect(vm.initramfs_blocked(kernel), "enable: the initramfs should carry the block before enabling")
    vm.ssh(f"cp /boot/initrd.img-{kernel} /var/tmp/initrd.blocked")
    rc, out, _ = vm.playbook(ENABLE)
    rebuilt = re.search(r"TASK \[Rebuild[^\n]*\n(changed: [^\n]*\n)+", out)
    # usb-storage waits a moment after binding before it looks for disks.
    s = vm.wait_for(lambda s: set(s.disks) == plugged)
    expect(rc == 0 and rebuilt, f"enable: the playbook should rebuild the initramfs; see {vm.work}/ansible-{vm.runs}.log", s)
    expect(not s.block and s.modules == {"usb_storage", "uas"}, "enable: the block should be gone and both drivers loaded", s)
    expect(set(s.disks) == plugged, "enable: the drives left plugged in should appear again", s)
    expect(s.hid == 2, "enable: keyboard and tablet should stay on usbhid", s)
    expect(not vm.initramfs_blocked(kernel), "enable: the initramfs should no longer carry the block")
    marker = vm.ssh(f"mount -o ro /dev/{s.disks['stick1']} /mnt && cat /mnt/marker; umount /mnt").strip()
    expect(marker == "contest", f"enable: expected to read the stick's file, got {marker!r}", s)
    log("enable: block removed, drives left plugged in readable, initramfs rebuilt without the block")

    rc, out, changed = vm.playbook(ENABLE)
    expect(rc == 0 and changed == 0, f"enable: a rerun should change nothing, got changed={changed}")
    log("enable: rerun changed=0")

    vm.ssh(f"cp /var/tmp/initrd.blocked /boot/initrd.img-{kernel}")
    rc, out, changed = vm.playbook(ENABLE)
    rebuilt = re.search(r"TASK \[Rebuild[^\n]*\n(changed: [^\n]*\n)+", out)
    expect(rc == 0 and changed == 1 and rebuilt and not vm.initramfs_blocked(kernel),
           f"restale: only the blocked initramfs should be rebuilt, got changed={changed}; "
           f"see {vm.work}/ansible-{vm.runs}.log")
    log("restale: blocked initramfs rebuilt, nothing else changed")

    vm.plug("stick3")
    s = vm.wait_for(lambda s: "stick3" in s.disks)
    expect("stick3" in s.disks, "replug: a new stick should work", s)
    vm.reboot()
    s = vm.wait_for(lambda s: set(s.disks) == plugged | {"stick3"})
    expect(set(s.disks) == plugged | {"stick3"}, "replug: all four drives should work after a reboot", s)
    expect(s.hid == 2, "replug: keyboard and tablet should be on usbhid", s)
    log("replug: a new stick works, and all four drives after a reboot")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--release", nargs="+", choices=RELEASES, default=["focal", "noble"])
    parser.add_argument("--arch", choices=["arm64", "amd64"], default=host_arch())
    parser.add_argument("--ansible-playbook", default=shutil.which("ansible-playbook") or "ansible-playbook")
    parser.add_argument("--workdir", type=Path, help="parent of the per-release directories (default: a temporary one)")
    args = parser.parse_args()
    # Lets the VM be shut down when the test is killed.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))

    parent = args.workdir or Path(tempfile.mkdtemp(prefix="usb-storage-test-"))
    failed = []
    for release in args.release:
        work = parent / release
        if work.exists():
            shutil.rmtree(work)
        work.mkdir(parents=True)
        vm = VM(release, args.arch, work, str(Path(args.ansible_playbook).expanduser()))
        start = time.monotonic()

        def log(message):
            print(f"[{release} {time.monotonic() - start:4.0f}s] {message}", flush=True)

        try:
            test_release(vm, log)
            log("PASS")
            vm.stop()
            shutil.rmtree(work)
        except (TestFailure, RuntimeError, subprocess.SubprocessError) as error:
            log(f"FAIL: {error}")
            log(f"logs kept in {work}")
            vm.stop()
            failed.append(release)
        except BaseException:
            vm.stop()
            raise
    if not failed and not any(parent.iterdir()):
        parent.rmdir()
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
