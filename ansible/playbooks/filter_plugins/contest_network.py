"""Network filters for the contest playbooks."""

import re
from ipaddress import ip_address, ip_network

HOSTS_BEGIN = "# BEGIN contest names, managed by Ansible (setup-hosts-file.yml)"
HOSTS_END = "# END contest names"
HOST_NAME = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?")


def ip_in_network(address, network):
    return ip_address(address) in ip_network(network)


def ufw_allows(rules, ip, port, proto="tcp"):
    """Whether ufw_outbound_rules has an entry for ip, port and proto."""
    return any(str(rule["ip"]) == str(ip) and str(rule["port"]) == str(port)
               and rule.get("proto", "tcp") == proto for rule in rules)


def contest_hosts_problems(records):
    """List what keeps contest_dns_records out of /etc/hosts."""
    problems = []
    for record in records:
        name, address = str(record.get("name", "")), str(record.get("ip", ""))
        if not HOST_NAME.fullmatch(name):
            problems.append(f"{name!r} is not a host name")
        try:
            if ip_address(address).version != 4:
                raise ValueError
        except ValueError:
            problems.append(f"{address!r} of {name} is not an IPv4 address")
    return problems


def contest_hosts_file(text, records):
    """Return the /etc/hosts text with records in a managed block at its end.

    An earlier managed block is replaced. The record names are taken off
    every other line, and a line left without names is dropped, so that only
    the block maps them; other names on those lines stay. Names compare
    without regard to case, as the resolver does.
    """
    lines = text.splitlines()
    if HOSTS_BEGIN in lines and HOSTS_END in lines[lines.index(HOSTS_BEGIN):]:
        start = lines.index(HOSTS_BEGIN)
        end = lines.index(HOSTS_END, start)
        lines = lines[:start] + lines[end + 1:]
    names = {str(record["name"]).lower() for record in records}

    kept = []
    for line in lines:
        content, hash_mark, comment = line.partition("#")
        fields = content.split()
        if len(fields) >= 2 and any(field.lower() in names for field in fields[1:]):
            others = [field for field in fields[1:] if field.lower() not in names]
            if not others:
                continue
            line = "\t".join([fields[0], " ".join(others)]) + (f" #{comment}" if hash_mark else "")
        kept.append(line)
    while kept and not kept[-1].strip():
        kept.pop()

    by_address = {}
    for record in records:
        by_address.setdefault(str(record["ip"]), []).append(str(record["name"]).lower())
    if by_address:
        kept += [""] + [HOSTS_BEGIN] + [
            f"{address}\t{' '.join(dict.fromkeys(host_names))}" for address, host_names in by_address.items()
        ] + [HOSTS_END]
    return "\n".join(kept) + "\n"


class FilterModule:
    def filters(self):
        return {
            "ip_in_network": ip_in_network,
            "ufw_allows": ufw_allows,
            "contest_hosts_problems": contest_hosts_problems,
            "contest_hosts_file": contest_hosts_file,
        }
