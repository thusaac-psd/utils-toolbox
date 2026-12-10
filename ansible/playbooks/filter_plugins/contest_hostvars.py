"""A filter for the summaries at the end of the playbooks."""


def contest_hostvar(hosts, hostvars, name):
    """List each host's variable name, with None for a host that lacks it.

    A host that became unreachable or failed before setting the variable
    lacks it. map(attribute=name, default=none) cannot stand in: Jinja takes
    a default of None for no default and keeps the undefined value, which
    ansible-core 2.19 refuses to render, so the summary itself fails exactly
    when a machine is missing.
    """
    return [hostvars[host][name] if name in hostvars[host] else None for host in hosts]


class FilterModule:
    def filters(self):
        return {"contest_hostvar": contest_hostvar}
