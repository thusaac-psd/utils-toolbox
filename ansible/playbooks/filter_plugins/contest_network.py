"""Network filters for the contest playbooks."""

from ipaddress import ip_address, ip_network


def ip_in_network(address, network):
    return ip_address(address) in ip_network(network)


def ufw_allows(rules, ip, port, proto="tcp"):
    """Whether ufw_outbound_rules has an entry for ip, port and proto."""
    return any(str(rule["ip"]) == str(ip) and str(rule["port"]) == str(port)
               and rule.get("proto", "tcp") == proto for rule in rules)


class FilterModule:
    def filters(self):
        return {"ip_in_network": ip_in_network, "ufw_allows": ufw_allows}
