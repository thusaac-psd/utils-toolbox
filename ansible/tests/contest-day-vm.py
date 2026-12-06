#!/usr/bin/env python3
"""Walks one contest day through the playbooks on an Ubuntu VM.

Each release boots in QEMU from the official cloud image, with the VM class
of usb-storage-vm.py, and goes through:

  setup     create-accounts.yml; setup-hosts-file.yml takes a contest name
            off an older /etc/hosts line, keeping the line's other name, and
            a rerun changes nothing; check.yml -e phase=setup passes, its
            dns check included
  race      op=unlock for day0 and for day1 at once leave exactly one of
            them unlocked
  during    day0 unlocked; a contestant writes files (links to /etc/shadow
            and /etc, a FIFO, a mode-000 file, a name with a space, 3 MB of
            random data) and leaves a process running; check.yml
            -e phase=during passes
  collect   refused while day0 is unlocked; -e live=true collects anyway;
            after op=logout the archive holds the links as links, the FIFO
            and the mode-000 file, the manifest's SHA-256 matches and
            nothing is left on the machine; a rerun keeps the archive,
            collects a truncated one again, one without its manifest and
            one with an edited file whose manifest has the new archive's
            SHA-256 too, and -e overwrite=true replaces it; a relative dest_dir lands under
            the directory ansible-playbook runs in; a src_path that is, or
            sits under, a link is refused; a missing path is reported
  restore   the archive comes back with the same names, types, sizes, modes,
            owner and links; refused onto a non-empty path, at another path,
            with a member outside src_path and on two machines; an archive
            with a file under a link it makes fails and leaves nothing
  time      sync-time.yml makes timesyncd follow a fake NTP server in the
            guest; check.yml -e phase=before fails while that server is
            stopped
  firewall  enable-ufw.yml, which hangs without the keepalives in ansible.cfg;
            a contestant can ping QEMU's host over IPv4 and IPv6 before it
            and over neither after it
  check     -e phase=before passes on firewall, network, time and the rest;
            a contest_start before the boot fails, as does the wrong phase;
            after remove-user.yml, -e phase=after passes; a bad phase is
            refused
  leftovers a file and a process under the UID of the removed account fail
            -e phase=after, the process alone -e phase=before; a rerun of
            remove-user.yml clears both and -e phase=after passes again

The host listens on two TCP ports that the guest reaches at 10.0.2.2, QEMU's
address for the host: one is allowed in ufw_outbound_rules, the other is a
check_blocked_targets entry. Nothing in the test leaves the machine.

Run it from the ansible directory, for example:

  python3 tests/contest-day-vm.py --release focal noble \\
      --ansible-playbook ~/ansible-2.19/bin/ansible-playbook

Ubuntu 20.04 needs ansible-core 2.19 (see README.md). Needs what
usb-storage-vm.py needs and shares its image cache. Each release works in its
own directory, kept on failure with the QEMU, console and Ansible logs.
"""

import argparse
import concurrent.futures
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import socketserver
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path

ANSIBLE_DIR = Path(__file__).resolve().parent.parent


def load_vm_module():
    """Loads usb-storage-vm.py, whose name cannot be imported directly."""
    spec = importlib.util.spec_from_file_location("usb_storage_vm", Path(__file__).with_name("usb-storage-vm.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


vmlib = load_vm_module()
TestFailure, expect = vmlib.TestFailure, vmlib.expect

# A minimal SNTP server: answers every request with the guest's own clock,
# echoing the client's transmit time as the origin time timesyncd checks.
FAKE_NTP = r'''
import socket, struct, time
OFFSET = 2208988800
def stamp(t):
    return struct.pack("!II", int(t) + OFFSET, int((t % 1) * 2**32))
sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sock.bind(("127.0.0.2", 123))
while True:
    data, peer = sock.recvfrom(512)
    received = time.time()
    if len(data) < 48:
        continue
    now = time.time()
    sock.sendto(struct.pack("!BBbbII4s", 0x24, 2, 4, -20, 0, 0, b"TEST")
                + stamp(now) + data[40:48] + stamp(received) + stamp(now), peer)
'''

CONTEST_FILES = r'''
sudo -u day0 sh -c '
set -e
mkdir -p /home/day0/contest/a
cd /home/day0/contest
printf "int main() {}\n" > a/a.cpp
printf secret > hidden
chmod 000 hidden
ln -s /etc/shadow shadow-link
ln -s /etc etc-link
printf x > "name with space"
head -c 3000000 /dev/urandom > big.bin
mkfifo pipe
'
systemd-run --quiet --uid=day0 --unit=day0-sleep sleep 1000
'''
CONTEST_MEMBERS = {"contest", "contest/a", "contest/a/a.cpp", "contest/hidden", "contest/shadow-link",
                   "contest/etc-link", "contest/name with space", "contest/big.bin", "contest/pipe"}

# One line per entry: path, type, size, mode, owner and link target.
LISTING = r"cd /home/day0 && find {} -printf '%P|%y|%s|%m|%u|%l\n' | sort"


class Closing(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.close()


def listen():
    """Accepts TCP connections on a free port of the host; returns the port."""
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Closing)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_address[1]


def summary(output):
    """The messages of a run's summary and report tasks."""
    lines = []
    for block in re.findall(r"TASK \[(?:Summarize|Report)[^\n]*\n(.*?)(?=\nTASK |\nPLAY RECAP)", output, re.S):
        lines += [line.strip().strip('",') for line in block.splitlines()
                  if line.strip().startswith('"') and not line.strip().startswith('"msg"')]
        lines += re.findall(r'"msg": "([^"]*)"', block)
    return lines


def edit_member(archive, manifest_path, name, content):
    """Replaces one file in the archive and gives the manifest the new archive's
    SHA-256, leaving the member's own SHA-256 as it was."""
    members = []
    with tarfile.open(archive) as tar:
        for member in tar:
            data = tar.extractfile(member).read() if member.isreg() else None
            if member.name == name:
                data, member.size = content, len(content)
            members.append((member, data))
    with tarfile.open(archive, "w:gz", format=tarfile.PAX_FORMAT) as tar:
        for member, data in members:
            tar.addfile(member, io.BytesIO(data) if data is not None else None)
    manifest = json.loads(manifest_path.read_text())
    manifest["archive_sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest))


def contest_inventory(vm, allowed_port, blocked_port):
    """Adds the contest variables to the VM's inventory; returns its host name and a
    second inventory with an extra, unreachable machine."""
    inventory = json.loads(vm.inventory.read_text())
    host = next(iter(inventory["all"]["children"]["contestants"]["hosts"]))
    inventory["all"]["vars"] = {
        "contest_accounts": [{"name": "day0", "uid": 2000}, {"name": "day1", "uid": 2001}],
        "ufw_management_network": "10.0.2.0/24",
        "ufw_outbound_rules": [{"ip": "10.0.2.2", "port": allowed_port},
                               {"ip": "127.0.0.2", "port": 123, "proto": "udp"}],
        "contest_ntp_server": "127.0.0.2",
        # Two addresses for one name and two names for one address.
        "contest_dns_records": [{"name": "oj.contest.internal", "ip": "10.0.2.2"},
                                {"name": "oj.contest.internal", "ip": "10.0.2.3"},
                                {"name": "files.contest.internal", "ip": "10.0.2.2"}],
        "check_blocked_targets": [{"ip": "10.0.2.2", "port": blocked_port}],
        "check_min_free_mb": 100,
    }
    vm.inventory.write_text(json.dumps(inventory, indent=2))
    inventory["all"]["children"]["contestants"]["hosts"]["ghost"] = {"ansible_host": "192.0.2.1"}
    two = vm.work / "two-machines.yml"
    two.write_text(json.dumps(inventory, indent=2))
    return host, two


def test_release(vm, log, allowed_port, blocked_port):
    vm.prepare()
    host, two_machines = contest_inventory(vm, allowed_port, blocked_port)
    vm.start()
    vm.wait_for_ssh()
    vm.ssh("cloud-init status --wait >/dev/null", check=False, timeout=900)
    log(f"booted kernel {vm.ssh('uname -r').strip()} ({vm.accel})")

    def step(label, playbook, *args, ok=True, contains=(), inventory=None):
        result = vm.ansible_run([vm.ansible_playbook, "-i", str(inventory or vm.inventory),
                                 f"playbooks/{playbook}.yml", *args])
        logfile = f"{vm.work}/ansible-{vm.runs}.log"
        expect((result.returncode == 0) == ok,
               f"{label}: {playbook}.yml exited {result.returncode}; see {logfile}")
        for text in contains:
            expect(text in result.stdout, f"{label}: the output lacks {text!r}; see {logfile}")
        log(f"{label}: " + " / ".join(summary(result.stdout) or [f"exit {result.returncode}"]))
        return result.stdout

    collected = vm.work / "collected"
    archive = collected / "day0" / f"{host}.tar.gz"
    day0 = ("-e", "account=day0")
    contest = ("-e", "src_path=/home/day0/contest")
    early = ("-e", "skip=usb,firewall,network,time")

    step("setup", "create-accounts", "-e", "initial_password=contest-day-test")
    vm.ssh("printf '10.9.9.9 OJ.contest.internal keepme\\n' >> /etc/hosts")
    step("hosts", "setup-hosts-file")
    older = vm.ssh("grep keepme /etc/hosts").strip()
    expect(older == "10.9.9.9\tkeepme", f"hosts: the older line reads {older!r}")
    out = step("hosts again", "setup-hosts-file")
    expect(re.search(r"changed=0\b", out), "hosts again: a rerun changed /etc/hosts")
    step("setup check", "check", "-e", "phase=setup", *early, contains=["every check passed"])

    def unlock_alone(account):
        command = [vm.ansible_playbook, "-i", str(vm.inventory), "playbooks/account-control.yml",
                   "-e", "op=unlock", "-e", f"account={account}"]
        env = dict(os.environ, ANSIBLE_HOST_KEY_CHECKING="False", ANSIBLE_NOCOLOR="1")
        result = subprocess.run(command, cwd=ANSIBLE_DIR, env=env, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        (vm.work / f"ansible-race-{account}.log").write_text(" ".join(command) + "\n\n" + result.stdout)
        return result.returncode

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        codes = list(pool.map(unlock_alone, ["day0", "day1"]))
    status = vm.ssh("for u in day0 day1; do passwd -S $u | cut -d ' ' -f 2; done").split()
    expect(status.count("P") == 1 and 0 in codes,
           f"race: two unlocks at once exited {codes} and left day0, day1 {status}")
    log(f"race: two unlocks at once exited {codes}, leaving day0, day1 {' '.join(status)}")

    step("unlock", "account-control", "-e", "op=unlock", *day0)
    vm.ssh(CONTEST_FILES)
    step("during check", "check", "-e", "phase=during", *day0, *early, contains=["every check passed"])

    step("collect unlocked", "collect-files", *day0, *contest, "-e", f"dest_dir={collected}/day0",
         ok=False, contains=["day0 is unlocked"])
    expect(not archive.exists(), "collect unlocked: an archive was written")
    step("collect live", "collect-files", "-e", "live=true", *contest, "-e", f"dest_dir={collected}/live",
         contains=["collected 1 of 1"])

    step("logout", "account-control", "-e", "op=logout", *day0)
    step("collect", "collect-files", *day0, *contest, "-e", f"dest_dir={collected}/day0",
         contains=["collected 1 of 1", "4 files"])
    with tarfile.open(archive) as tar:
        members = {member.name: member for member in tar}
        hidden = tar.extractfile(members["contest/hidden"]).read()
    expect(set(members) == CONTEST_MEMBERS, f"collect: the archive holds {sorted(members)}")
    link = members["contest/shadow-link"]
    expect(link.issym() and link.linkname == "/etc/shadow", "collect: the link to /etc/shadow was followed")
    expect(members["contest/pipe"].isfifo(), "collect: the FIFO was not kept as a FIFO")
    expect(hidden == b"secret", f"collect: the mode-000 file reads {hidden!r}")
    manifest = json.loads((collected / "day0" / f"{host}.manifest.json").read_text())
    entry = next(entry for entry in manifest["members"] if entry["path"] == "contest/hidden")
    expect(entry["sha256"] == hashlib.sha256(b"secret").hexdigest(), "collect: the manifest's SHA-256 is wrong")
    expect(not list((collected / "day0").glob("*.part")), "collect: a .part file was left on the controller")
    leftovers = vm.ssh("ls -d /var/tmp/contest-collect-* 2>/dev/null; true").strip()
    expect(not leftovers, f"collect: left on the machine: {leftovers}")
    log("collect: links kept as links, FIFO and mode-000 file packed, manifest right, nothing left behind")

    step("collect again", "collect-files", *day0, *contest, "-e", f"dest_dir={collected}/day0",
         contains=["already collected, archive kept on 1"])
    good = archive.read_bytes()
    manifest_path = collected / "day0" / f"{host}.manifest.json"
    for damage in ("truncated", "no manifest", "edited"):
        if damage == "truncated":
            archive.write_bytes(good[:len(good) // 2])
        elif damage == "no manifest":
            manifest_path.unlink()
        else:
            edit_member(archive, manifest_path, "contest/a/a.cpp", b"edited\n")
        step(f"collect {damage}", "collect-files", *day0, *contest, "-e", f"dest_dir={collected}/day0",
             contains=["collected 1 of 1", "not matching its manifest, collected again, on 1"])
        with tarfile.open(archive) as tar:
            expect({member.name for member in tar} == CONTEST_MEMBERS, f"collect {damage}: wrong members")
            source = tar.extractfile("contest/a/a.cpp").read()
        expect(source == b"int main() {}\n", f"collect {damage}: a.cpp reads {source!r}")
        expect(manifest_path.exists(), f"collect {damage}: no manifest")
    step("collect overwrite", "collect-files", *day0, *contest, "-e", f"dest_dir={collected}/day0",
         "-e", "overwrite=true", contains=["collected 1 of 1"])
    relative = os.path.relpath(collected / "relative", ANSIBLE_DIR)
    step("collect relative", "collect-files", *day0, *contest, "-e", f"dest_dir={relative}",
         contains=["collected 1 of 1"])
    expect((collected / "relative" / f"{host}.tar.gz").exists(), "collect relative: the archive went elsewhere")
    vm.ssh("sudo -u day0 ln -s /etc /home/day0/elink")
    step("collect link", "collect-files", *day0, "-e", "src_path=/home/day0/elink",
         "-e", f"dest_dir={collected}/link", ok=False, contains=["it is a symbolic link"])
    step("collect under link", "collect-files", *day0, "-e", "src_path=/home/day0/elink/ssh",
         "-e", f"dest_dir={collected}/link", ok=False, contains=["/home/day0/elink is a symbolic link"])
    step("collect missing", "collect-files", *day0, "-e", "src_path=/home/day0/nothing",
         "-e", f"dest_dir={collected}/missing", contains=["no such path on 1"])

    before = vm.ssh(LISTING.format("contest"))
    vm.ssh("mv /home/day0/contest /home/day0/contest.old")
    restore = (*day0, *contest, "-e", f"archive={archive}")
    step("restore", "restore-files", *restore, contains=["Restored 4 files"])
    after = vm.ssh(LISTING.format("contest"))
    expect(before == after, f"restore: the files differ from the original\n{before}\n---\n{after}")
    vm.ssh("cmp /home/day0/contest/big.bin /home/day0/contest.old/big.bin")
    log("restore: same names, types, sizes, modes, owner and links as the original")
    step("restore again", "restore-files", *restore, ok=False, contains=["a directory with files"])
    step("restore elsewhere", "restore-files", *day0, "-e", "src_path=/home/day0/other",
         "-e", f"archive={archive}", ok=False, contains=["not other"])
    outside = vm.work / "outside.tar.gz"
    with tarfile.open(outside, "w:gz") as tar:
        for name, kind in (("outside", tarfile.DIRTYPE), ("outside/../escaped.txt", tarfile.REGTYPE)):
            info = tarfile.TarInfo(name)
            info.type = kind
            tar.addfile(info, io.BytesIO(b"") if kind == tarfile.REGTYPE else None)
    step("restore outside", "restore-files", *day0, "-e", "src_path=/home/day0/outside",
         "-e", f"archive={outside}", ok=False, contains=["point outside it"])
    through_link = vm.work / "through-link.tar.gz"
    with tarfile.open(through_link, "w:gz") as tar:
        for name, kind, link in (("partial", tarfile.DIRTYPE, ""), ("partial/link", tarfile.SYMTYPE, "/tmp"),
                                 ("partial/link/escaped.txt", tarfile.REGTYPE, "")):
            info = tarfile.TarInfo(name)
            info.type, info.linkname, info.mode = kind, link, 0o755
            tar.addfile(info, io.BytesIO(b"") if kind == tarfile.REGTYPE else None)
    step("restore through link", "restore-files", *day0, "-e", "src_path=/home/day0/partial",
         "-e", f"archive={through_link}", ok=False, contains=["What it wrote was removed again"])
    left = vm.ssh("ls -d /home/day0/partial /tmp/escaped.txt 2>/dev/null; true").strip()
    expect(not left, f"restore through link: left behind: {left}")
    step("restore two machines", "restore-files", *restore, inventory=two_machines, ok=False,
         contains=["would reach 2 machines"])

    vm.ssh("cat > /usr/local/bin/fake-ntp.py <<'EOF'\n" + FAKE_NTP + "EOF\n"
           "systemd-run --quiet --unit=fake-ntp python3 /usr/local/bin/fake-ntp.py")
    step("time", "sync-time", contains=["1 of 1 machines follow 127.0.0.2"])

    # QEMU answers pings to its host at 10.0.2.2 and fec0::2.
    pings = "for a in 10.0.2.2 fec0::2; do sudo -u day1 ping -c 1 -W 2 $a >/dev/null 2>&1 && echo $a; done; true"
    reached = vm.ssh(pings).split()
    expect(reached == ["10.0.2.2", "fec0::2"], f"firewall: before it, pings reached only {reached}")
    started = time.monotonic()
    step("firewall", "enable-ufw")
    log(f"firewall: enabled in {time.monotonic() - started:.0f} s")
    reached = vm.ssh(pings).split()
    expect(not reached, f"firewall: pings still reach {reached}")

    before_start = ("-e", "phase=before", *day0, "-e", "skip=usb")
    step("before check", "check", *before_start, "-e", "contest_start='2099-01-01 00:00'",
         contains=["every check passed"])
    step("reboot check", "check", *before_start, "-e", "contest_start='2020-01-01 00:00'",
         ok=False, contains=["booted at"])
    vm.ssh("systemctl stop fake-ntp")
    step("time server down", "check", *before_start, ok=False,
         contains=["no time from 127.0.0.2: timed out"])
    vm.ssh("systemd-run --quiet --unit=fake-ntp python3 /usr/local/bin/fake-ntp.py")
    step("wrong phase", "check", "-e", "phase=during", *day0, "-e", "skip=usb",
         ok=False, contains=["day0 is locked, not unlocked"])
    step("remove", "remove-user", "-e", "user_to_remove=day0")
    step("after check", "check", "-e", "phase=after", *day0, "-e", "skip=usb", contains=["every check passed"])

    vm.ssh("touch /var/tmp/leftover && chown 2000:2000 /var/tmp/leftover\n"
           "systemd-run --quiet --unit=leftover setpriv --reuid=2000 --regid=2000 --clear-groups sleep 1000")
    step("leftovers after", "check", "-e", "phase=after", *day0, "-e", "skip=usb", ok=False,
         contains=["UID 2000 of day0 still owns 1 paths: /var/tmp/leftover",
                   "UID 2000 of the removed day0 still owns files",
                   "UID 2000 of the removed day0 still runs processes"])
    out = step("leftovers before", "check", "-e", "phase=before", "-e", "account=day1", "-e", "skip=usb",
               ok=False, contains=["UID 2000 of the removed day0 still runs processes"])
    expect("still owns files" not in out, "leftovers before: phase=before searched the disk")
    step("remove again", "remove-user", "-e", "user_to_remove=day0")
    left = vm.ssh("ls /var/tmp/leftover 2>/dev/null; ps -o pid= -u 2000; true").strip()
    expect(not left, f"remove again: left behind: {left}")
    step("after check again", "check", "-e", "phase=after", *day0, "-e", "skip=usb",
         contains=["every check passed"])
    step("bad phase", "check", "-e", "phase=later", ok=False, contains=["-e phase= must be one of"])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--release", nargs="+", choices=vmlib.RELEASES, default=["focal", "noble"])
    parser.add_argument("--arch", choices=["arm64", "amd64"], default=vmlib.host_arch())
    parser.add_argument("--ansible-playbook", default=shutil.which("ansible-playbook") or "ansible-playbook")
    parser.add_argument("--workdir", type=Path, help="parent of the per-release directories (default: a temporary one)")
    args = parser.parse_args()
    # Lets the VM be shut down when the test is killed.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))

    allowed_port, blocked_port = listen(), listen()
    parent = args.workdir or Path(tempfile.mkdtemp(prefix="contest-day-test-"))
    failed = []
    for release in args.release:
        work = parent / release
        if work.exists():
            shutil.rmtree(work)
        work.mkdir(parents=True)
        vm = vmlib.VM(release, args.arch, work, str(Path(args.ansible_playbook).expanduser()))
        start = time.monotonic()

        def log(message):
            print(f"[{release} {time.monotonic() - start:4.0f}s] {message}", flush=True)

        try:
            test_release(vm, log, allowed_port, blocked_port)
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
