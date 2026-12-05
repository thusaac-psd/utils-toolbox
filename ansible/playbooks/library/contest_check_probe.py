#!/usr/bin/python
"""Read the state check.yml checks on a contestant machine."""

DOCUMENTATION = r"""
module: contest_check_probe
short_description: Read the state check.yml checks on a contestant machine
description:
  - Reads the contest accounts, the firewall, name resolution, network
    reachability, TLS trust, USB storage, Bluetooth, the clock, free space
    and the boot time, and returns them without judging them; check.yml
    compares them with what the contest needs. Changes nothing.
  - Network probes run in parallel, each with a timeout of I(timeout)
    seconds.
options:
  accounts:
    description: Names of the contest accounts.
    type: list
    elements: str
    default: []
  account_uids:
    description:
      - The configured UID of each contest account. For an account that does
        not exist, the processes its UID still runs are counted.
    type: dict
    default: {}
  dns_names:
    description: Names to resolve to IPv4 addresses.
    type: list
    elements: str
    default: []
  tcp_targets:
    description: C(ip:port) addresses to try to connect to.
    type: list
    elements: str
    default: []
  tls_names:
    description: Names to open a TLS connection to on port 443, checking the certificate.
    type: list
    elements: str
    default: []
  time:
    description: Read the state of systemd-timesyncd.
    type: bool
    default: false
  space_paths:
    description: Paths whose filesystems' free space to read.
    type: list
    elements: str
    default: []
  usb_conf:
    description: The modprobe file disable-usb-storage.yml writes.
    type: str
    default: /etc/modprobe.d/contest-usb-storage.conf
  timeout:
    description: Seconds each network probe may take.
    type: float
    default: 3
"""

import grp
import os
import pwd
import re
import socket
import ssl
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

from ansible.module_utils.basic import AnsibleModule

USB_MODULES = ("usb_storage", "uas")
TIMESPAN_UNITS = {"us": 1e-6, "µs": 1e-6, "μs": 1e-6, "ms": 1e-3, "s": 1.0,
                  "min": 60.0, "h": 3600.0, "d": 86400.0}


def run(*command, any_status=False):
    """Return the stripped output of a command, or None if it failed.

    With any_status, a non-zero exit status still returns the output.
    """
    env = dict(os.environ, LC_ALL="C")
    try:
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                universal_newlines=True, env=env)
    except OSError:
        return None
    return result.stdout.strip() if result.returncode == 0 or any_status else None


def read_lines(path):
    try:
        with open(path) as stream:
            return stream.read().splitlines()
    except OSError:
        return []


def live_processes(uid):
    count = 0
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        real_uid = state = None
        for line in read_lines("/proc/%s/status" % pid):
            if line.startswith("Uid:"):
                real_uid = int(line.split()[1])
            elif line.startswith("State:"):
                state = line.split()[1]
        if real_uid == uid and state not in (None, "Z"):
            count += 1
    return count


def account_state(name, subid_lines):
    try:
        user = pwd.getpwnam(name)
    except KeyError:
        return None
    status = run("passwd", "-S", "--", name)
    session = run("loginctl", "show-user", "-p", "State", "--value", "--", name)
    return {
        "uid": user.pw_uid,
        "password": status.split()[1] if status else "unknown",
        "processes": live_processes(user.pw_uid),
        "logged_in": session in ("active", "online"),
        "groups": sorted(group.gr_name for group in grp.getgrall() if name in group.gr_mem),
        "subids": any(line.split(":", 1)[0] in (name, str(user.pw_uid)) for line in subid_lines),
    }


def ufw_state():
    status = run("ufw", "status", "verbose")
    if status is None:
        return {"installed": os.path.exists("/usr/sbin/ufw"), "active": False}
    defaults = re.search(r"^Default: (\S+) \(incoming\), (\S+) \(outgoing\)", status, re.MULTILINE)
    rules = [line.split()[3:10] for line in read_lines("/etc/ufw/user.rules")
             if line.startswith("### tuple ### ")]
    # ufw's own rules, not user.rules, decide whether pings may go out.
    ping_rules = (run("ip6tables", "-S", "ufw6-before-output") or "").splitlines()
    return {
        "installed": True,
        "active": re.search(r"^Status: active$", status, re.MULTILINE) is not None,
        "ipv6_ping_out": any(re.search(r"--icmpv6-type (128|echo-request)\b", line) and "-j ACCEPT" in line
                             for line in ping_rules),
        "default_incoming": defaults.group(1) if defaults else None,
        "default_outgoing": defaults.group(2) if defaults else None,
        # action, protocol, destination port, destination, source port, source, direction
        "rules": rules,
    }


def resolve(name):
    try:
        return sorted({info[4][0] for info in socket.getaddrinfo(name, None, socket.AF_INET)})
    except OSError as error:
        return str(error)


def connect(target, timeout):
    host, port = target.rsplit(":", 1)
    try:
        socket.create_connection((host, int(port)), timeout=timeout).close()
        return None
    except OSError as error:
        return str(error) or type(error).__name__


def tls_handshake(name, timeout):
    context = ssl.create_default_context()
    try:
        with socket.create_connection((name, 443), timeout=timeout) as raw:
            with context.wrap_socket(raw, server_hostname=name):
                return None
    except (OSError, ssl.SSLError) as error:
        return str(error) or type(error).__name__


def parse_timespan(text):
    """Turn systemd's '-1.234ms' or '+1min 2.5s' into seconds."""
    text = text.strip()
    if text.lstrip("+-") == "0":
        return 0.0
    sign = -1.0 if text.startswith("-") else 1.0
    parts = re.findall(r"([0-9]+(?:\.[0-9]+)?)\s*([a-zµμ]+)", text.lstrip("+-"))
    if not parts or any(unit not in TIMESPAN_UNITS for _, unit in parts):
        return None
    return sign * sum(float(number) * TIMESPAN_UNITS[unit] for number, unit in parts)


def time_state():
    status = run("timedatectl", "timesync-status") or ""
    offset = re.search(r"^\s*Offset:\s*(.+)$", status, re.MULTILINE)
    return {
        "synchronized": run("timedatectl", "show", "-p", "NTPSynchronized", "--value") == "yes",
        "server": run("timedatectl", "show-timesync", "-p", "ServerAddress", "--value") or None,
        "offset": parse_timespan(offset.group(1)) if offset else None,
    }


def boot_time():
    for line in read_lines("/proc/stat"):
        if line.startswith("btime "):
            return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(line.split()[1])))
    return None


def main():
    module = AnsibleModule(
        argument_spec=dict(
            accounts=dict(type="list", elements="str", default=[]),
            account_uids=dict(type="dict", default={}),
            dns_names=dict(type="list", elements="str", default=[]),
            tcp_targets=dict(type="list", elements="str", default=[]),
            tls_names=dict(type="list", elements="str", default=[]),
            time=dict(type="bool", default=False),
            space_paths=dict(type="list", elements="str", default=[]),
            usb_conf=dict(type="str", default="/etc/modprobe.d/contest-usb-storage.conf"),
            timeout=dict(type="float", default=3),
        ),
        supports_check_mode=True,
    )
    params = module.params
    timeout = params["timeout"]

    with ThreadPoolExecutor(max_workers=16) as pool:
        dns = {name: pool.submit(resolve, name) for name in params["dns_names"]}
        tcp = {target: pool.submit(connect, target, timeout) for target in params["tcp_targets"]}
        tls = {name: pool.submit(tls_handshake, name, timeout) for name in params["tls_names"]}

        subid_lines = read_lines("/etc/subuid") + read_lines("/etc/subgid")
        accounts = {name: account_state(name, subid_lines) for name in params["accounts"]}
        facts = {
            "accounts": accounts,
            # Processes of a removed account outlive it under its bare UID.
            "removed_processes": {name: live_processes(int(uid))
                                  for name, uid in params["account_uids"].items()
                                  if name in accounts and accounts[name] is None},
            "ufw": ufw_state(),
            "usb": {"blocked": os.path.exists(params["usb_conf"]),
                    "loaded": [name for name in USB_MODULES if os.path.exists("/sys/module/" + name)]},
            # is-enabled exits non-zero for masked units too, and prints nothing for missing ones.
            "bluetooth": run("systemctl", "is-enabled", "bluetooth.service", any_status=True) or "not-found",
            "time": time_state() if params["time"] else None,
            "free_bytes": {},
            "boot_time": boot_time(),
        }
        for path in params["space_paths"]:
            try:
                stats = os.statvfs(path)
                facts["free_bytes"][path] = stats.f_bavail * stats.f_frsize
            except OSError:
                facts["free_bytes"][path] = None

        facts["dns"] = {name: future.result() for name, future in dns.items()}
        facts["tcp"] = {target: future.result() for target, future in tcp.items()}
        facts["tls"] = {name: future.result() for name, future in tls.items()}

    module.exit_json(changed=False, facts=facts)


if __name__ == "__main__":
    main()
