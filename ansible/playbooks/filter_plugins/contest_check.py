"""Filters for check.yml.

facts are what the contest_check_probe module returns for one machine;
expect describes what the contest needs there, as check.yml builds it.
"""

import re
from ipaddress import ip_network

CHECKS = ("accounts", "firewall", "dns", "network", "https", "firefox", "usb", "bluetooth", "time",
          "disk", "reboot")
PHASES = ("setup", "before", "during", "after")
PASSWORD_LABELS = {"L": "locked", "P": "unlocked", "NP": "without a password"}
DENYING_POLICIES = ("deny", "reject")
HOST_LIST_LIMIT = 20


def contest_expected_accounts(names, phase, account):
    """Map each contest account to absent, locked or unlocked for the phase.

    Accounts before the given one in contest_accounts are done with and
    removed, accounts after it wait locked. The given account is locked
    before its contest (and again once logged out), unlocked during it and
    removed after it. At setup every account is locked.
    """
    if phase == "setup":
        return {name: "locked" for name in names}
    index = list(names).index(account)
    current = {"before": "locked", "during": "unlocked", "after": "absent"}[phase]
    return {name: "absent" if position < index else "locked" if position > index else current
            for position, name in enumerate(names)}


def _rule_key(rule):
    return (str(rule.get("proto", "tcp")), str(rule["port"]), str(rule["ip"]))


def _as_network(address):
    """Return address as a network, so 10.0.0.1 and 10.0.0.1/32 compare equal.

    ufw writes a single address into user.rules without its /32.
    """
    try:
        return ip_network(str(address), strict=False)
    except ValueError:
        return str(address)


def contest_check_targets(expect):
    """List the ip:port addresses the probe must try to connect to."""
    targets = [f"{ip}:{port}" for proto, port, ip in map(_rule_key, expect["outbound_rules"])
               if proto == "tcp"]
    targets += [f"{target['ip']}:{target['port']}" for target in expect["blocked_targets"]]
    if expect.get("peer_address"):
        targets.append(f"{expect['peer_address']}:22")
    return list(dict.fromkeys(targets))


def _accounts(facts, expect):
    problems = []
    for name, wanted in expect["accounts"].items():
        state = facts["accounts"].get(name)
        if wanted == "absent":
            if state is not None:
                problems.append(f"{name} still exists")
                continue
            uid = expect["uids"].get(name)
            if facts.get("removed_processes", {}).get(name):
                problems.append(f"UID {uid} of the removed {name} still runs processes")
            if facts.get("removed_files", {}).get(name):
                problems.append(f"UID {uid} of the removed {name} still owns files")
            continue
        if state is None:
            problems.append(f"{name} is missing")
            continue
        password = state["password"]
        label = PASSWORD_LABELS.get(password, password)
        if wanted == "locked" and password != "L":
            problems.append(f"{name} is {label}, not locked")
        if wanted == "unlocked" and password != "P":
            problems.append(f"{name} is {label}, not unlocked")
        if wanted == "locked" and state["processes"]:
            problems.append(f"{name} has {state['processes']} processes")
    for name, state in facts["accounts"].items():
        if state and state["groups"]:
            problems.append(f"{name} is in the groups {', '.join(state['groups'])}")
        if state and state["subids"]:
            problems.append(f"{name} has subordinate IDs in /etc/subuid or /etc/subgid")
    return problems


def _firewall(facts, expect):
    ufw = facts["ufw"]
    if not ufw["installed"]:
        return ["ufw is not installed"]
    if not ufw["active"]:
        return ["ufw is inactive"]
    problems = []
    for direction in ("incoming", "outgoing"):
        policy = ufw[f"default_{direction}"]
        if policy not in DENYING_POLICIES:
            problems.append(f"{direction} traffic is not denied by default ({policy or 'unknown'})")

    expected = {(proto, port, _as_network(ip)): (proto, port, ip)
                for proto, port, ip in map(_rule_key, expect["outbound_rules"])}
    management = _as_network(expect["management_network"])
    found, ssh_allowed = set(), False
    for rule in ufw["rules"]:
        if len(rule) < 7:
            problems.append(f"unreadable rule {' '.join(rule)}")
            continue
        action, proto, port, destination, _, source, direction = rule[:7]
        key = (proto, port, _as_network(destination))
        if action == "allow" and direction == "out" and key in expected:
            found.add(key)
        elif (action == "allow" and direction == "in" and proto == "tcp"
              and _as_network(source) == management):
            ssh_allowed = True
        else:
            problems.append(f"unexpected rule: {action} {direction} {proto} "
                            f"from {source} to {destination} port {port}")
    problems += [f"no rule allows {ip} port {port}/{proto}"
                 for proto, port, ip in sorted(rule for key, rule in expected.items() if key not in found)]
    if not ssh_allowed:
        problems.append(f"no rule allows SSH from {expect['management_network']}")
    if ufw.get("ipv6_ping_out"):
        problems.append("IPv6 pings may go out; rerun enable-ufw.yml")
    return problems


def _dns(facts, expect):
    wanted = {}
    for record in expect["dns_records"]:
        wanted.setdefault(record["name"], set()).add(str(record["ip"]))
    problems = []
    for name, addresses in sorted(wanted.items()):
        resolved = facts["dns"].get(name)
        if isinstance(resolved, str):
            problems.append(f"{name} does not resolve: {resolved}")
        elif set(resolved or []) != addresses:
            problems.append(f"{name} resolves to {', '.join(resolved or []) or 'nothing'}, "
                            f"not {', '.join(sorted(addresses))}")
    return problems


def _network(facts, expect):
    problems = []
    for proto, port, ip in map(_rule_key, expect["outbound_rules"]):
        target = f"{ip}:{port}"
        if proto == "tcp" and facts["tcp"].get(target):
            problems.append(f"cannot reach {target}: {facts['tcp'][target]}")
    blocked = {f"{target['ip']}:{target['port']}": f"{target['ip']}:{target['port']}"
               for target in expect["blocked_targets"]}
    if expect.get("peer_address"):
        address = f"{expect['peer_address']}:22"
        blocked[address] = f"{expect['peer_name']} at {address}"
    problems += [f"can reach {label}" for target, label in blocked.items()
                 if target in facts["tcp"] and facts["tcp"][target] is None]
    return problems


def _https(facts, expect):
    return [f"{name}: {facts['tls'][name]}" for name in expect["tls_names"] if facts["tls"].get(name)]


def _firefox(facts, expect):
    return [f"{expect['firefox_url']}: {facts['firefox']}"] if facts.get("firefox") else []


def _usb(facts, expect):
    problems = [] if facts["usb"]["blocked"] else ["the block from disable-usb-storage.yml is missing"]
    if facts["usb"]["loaded"]:
        problems.append(f"{', '.join(facts['usb']['loaded'])} loaded")
    return problems


def _bluetooth(facts, expect):
    state = facts["bluetooth"]
    return [] if state in ("masked", "not-found") else [f"bluetooth.service is {state}, not masked"]


def _time(facts, expect):
    clock, server = facts["time"], expect["ntp_server"]
    problems = []
    if not clock["synchronized"]:
        problems.append("the clock is not synchronized")
    if clock["server"] != server:
        problems.append(f"follows {clock['server'] or 'no server'}, not {server}")
    if clock["offset"] is None:
        problems.append(f"no time from {server}: {clock['answer_error']}")
    elif abs(clock["offset"]) > float(expect["max_offset"]):
        problems.append(f"the clock is {clock['offset']:+.3f} s off {server}")
    return problems


def _disk(facts, expect):
    minimum = int(expect["min_free_mb"]) * 1024 * 1024
    problems = []
    for path, free in facts["free_bytes"].items():
        if free is None:
            problems.append(f"cannot read the free space of {path}")
        elif free < minimum:
            problems.append(f"{path} has {free // (1024 * 1024)} MiB free")
    return problems


def _contest_start(text):
    """Return 'YYYY-MM-DD HH:MM:SS' for a start given with or without seconds."""
    if not re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d(:\d\d)?", text):
        raise ValueError(f"contest_start must look like 2026-12-08 08:00, not {text!r}")
    return text if len(text) == 19 else text + ":00"


def _reboot(facts, expect):
    start = _contest_start(expect["contest_start"])
    booted = facts["boot_time"]
    if booted is None:
        return ["cannot read the boot time"]
    return [f"booted at {booted}, after the start at {start}"] if booted > start else []


def _applicable(expect):
    applies = {
        "dns": bool(expect["dns_records"]),
        "https": bool(expect["tls_names"]),
        "firefox": bool(expect.get("firefox_url")),
        "time": bool(expect["ntp_server"]),
        "reboot": bool(expect["contest_start"]),
    }
    return [check for check in CHECKS if applies.get(check, True) and check not in expect["skip"]]


def contest_check_problems(facts, expect, owned_files=None):
    """Map every check that applies to the problems found, [] when none.

    owned_files is the result of contest_owned_files, run once without
    removing for the UIDs of the removed accounts; a skipped result has no
    by_uid and is ignored.
    """
    by_uid = (owned_files or {}).get("by_uid") or {}
    facts = dict(facts, removed_files={
        name: by_uid[str(uid)]["remaining_count"] for name, uid in expect["uids"].items()
        if str(uid) in by_uid})
    checks = {"accounts": _accounts, "firewall": _firewall, "dns": _dns, "network": _network,
              "https": _https, "firefox": _firefox, "usb": _usb, "bluetooth": _bluetooth, "time": _time,
              "disk": _disk, "reboot": _reboot}
    return {check: checks[check](facts, expect) for check in _applicable(expect)}


def contest_check_arguments(phase, account, names, skip, contest_start):
    """List what is wrong with the arguments of check.yml."""
    problems = []
    if phase not in PHASES:
        problems.append(f"-e phase= must be one of {', '.join(PHASES)}")
    elif phase != "setup" and account not in names:
        problems.append(f"-e account= must be one of {', '.join(names)}")
    unknown = [check for check in skip if check not in CHECKS]
    if unknown:
        problems.append(f"-e skip= names unknown checks {', '.join(unknown)}; "
                        f"the checks are {', '.join(CHECKS)}")
    if contest_start:
        try:
            _contest_start(contest_start)
        except ValueError as error:
            problems.append(str(error))
    return problems


def _host_list(hosts):
    shown = ", ".join(hosts[:HOST_LIST_LIMIT])
    hidden = len(hosts) - HOST_LIST_LIMIT
    return shown + (f" and {hidden} more" if hidden > 0 else "")


def contest_check_summary(hosts, results, failed):
    """Summarize check.yml across machines, one line per check.

    results lists each host's contest_check_problems, or None for a host
    that never reported. Each problem lists the machines that have it, most
    common problem first.
    """
    failed = list(failed)
    reported = [(host, result) for host, result in zip(hosts, results) if result is not None]
    lines = []
    for check in CHECKS:
        rows = [(host, result[check]) for host, result in reported if check in result]
        if not rows:
            continue
        hosts_by_problem = {}
        for host, problems in rows:
            for problem in problems:
                hosts_by_problem.setdefault(problem, []).append(host)
        bad = sum(1 for _, problems in rows if problems)
        parts = [f"ok {len(rows) - bad}"] + [
            f"{problem}: {_host_list(problem_hosts)}" for problem, problem_hosts
            in sorted(hosts_by_problem.items(), key=lambda item: -len(item[1]))]
        lines.append(f"{check}: " + " | ".join(parts))
    if failed:
        lines.append(f"failed or unreachable ({len(failed)}): {_host_list(failed)}")
    with_problems = [host for host, result in reported if any(result.values())]
    if with_problems or failed:
        lines.append(f"problems on {len(with_problems)} of {len(hosts)} machines, "
                     f"{len(failed)} unchecked")
    else:
        lines.append(f"every check passed on all {len(hosts)} machines")
    return lines


class FilterModule:
    def filters(self):
        return {
            "contest_expected_accounts": contest_expected_accounts,
            "contest_check_targets": contest_check_targets,
            "contest_check_problems": contest_check_problems,
            "contest_check_arguments": contest_check_arguments,
            "contest_check_summary": contest_check_summary,
        }
