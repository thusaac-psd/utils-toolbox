"""Filters for create-accounts.yml, account-control.yml and remove-user.yml.

Account states come from the script in account-control.yml: a mapping from
account name to None (no such account) or to its uid, password status as
printed by `passwd -S` (L locked, P usable, NP none), whether someone is
logged in and its number of live processes.
"""

LOCKED, UNLOCKED, NO_PASSWORD = "L", "P", "NP"
LABELS = {UNLOCKED: "unlocked", LOCKED: "locked", NO_PASSWORD: "no password", None: "missing"}
HOST_LIST_LIMIT = 20


def _records(database):
    """Map each name of a getent database to the list of its records.

    The getent module gives a name listed more than once a list of records
    in place of one record. With "passwd: files systemd" in nsswitch.conf,
    Ubuntu 20.04 lists root and nobody twice, once from each source.
    """
    return {name: [fields] if fields and isinstance(fields[0], str) else list(fields or [])
            for name, fields in database.items()}


def contest_account_clashes(accounts, passwd, group):
    """List why the accounts cannot all get their fixed UID and GID.

    passwd and group are getent databases: name -> [password, uid, gid, ...]
    and name -> [password, gid, members], or a list of such records for a
    name listed more than once.
    """
    passwd, group = _records(passwd), _records(group)
    problems = []
    seen = {}
    for account in accounts:
        name, number = account["name"], int(account["uid"])
        if not 1000 <= number < 60000:
            problems.append(f"{name} is configured with UID {number}, outside 1000-59999")
        if number in seen:
            problems.append(f"UID {number} is configured for both {seen[number]} and {name}")
        seen[number] = name

        for uid, gid in sorted({(int(user[1]), int(user[2])) for user in passwd.get(name, [])}):
            if (uid, gid) != (number, number):
                problems.append(f"user {name} has UID {uid} and GID {gid} instead of {number}")
        for gid in sorted({int(existing_group[1]) for existing_group in group.get(name, [])}):
            if gid != number:
                problems.append(f"group {name} has GID {gid} instead of {number}")
        problems += [f"UID {number} belongs to user {other}" for other, records in passwd.items()
                     if other != name and any(int(fields[1]) == number for fields in records)]
        problems += [f"GID {number} belongs to group {other}" for other, records in group.items()
                     if other != name and any(int(fields[1]) == number for fields in records)]
    return problems


def _password(states, name):
    return (states.get(name) or {}).get("password")


def contest_lock_changes(states, op, account):
    """Map each account whose lock must change to True (lock) or False (unlock).

    Accounts to lock come first, so that unlocking one account never leaves
    two open at once, even briefly. Missing accounts are skipped.
    """
    if op == "unlock":
        wanted = {name: True for name in states if name != account}
        wanted[account] = False
    elif op in ("lock", "logout"):
        wanted = {account: True}
    else:
        return {}
    return {name: lock for name, lock in wanted.items()
            if states.get(name) is not None and (_password(states, name) == LOCKED) != lock}


def contest_access_problems(after, before, op, account):
    """List how the account states after an operation differ from its goal."""
    problems = []
    current = _password(after, account)
    if op == "unlock":
        if current != UNLOCKED:
            problems.append(f"{account} is {LABELS.get(current, current)}, not unlocked")
        problems += [f"{name} is still unlocked" for name in after
                     if name != account and _password(after, name) == UNLOCKED]
    elif op in ("lock", "logout") and after.get(account) is not None:
        if current != LOCKED:
            problems.append(f"{account} is {LABELS.get(current, current)}, not locked")
        if op == "logout" and after[account]["processes"]:
            problems.append(f"{account} still has {after[account]['processes']} processes")
    elif op == "password":
        expected = UNLOCKED if _password(before, account) == UNLOCKED else LOCKED
        if current != expected:
            problems.append(f"{account} is {LABELS.get(current, current)}, not {LABELS[expected]}")
    return problems


def _host_list(hosts):
    shown = ", ".join(hosts[:HOST_LIST_LIMIT])
    hidden = len(hosts) - HOST_LIST_LIMIT
    return shown + (f" and {hidden} more" if hidden > 0 else "")


def contest_access_summary(hosts, states, names, failed):
    """Summarize the accounts across machines, one line per account.

    states lists each host's account states, or None for a host that never
    reported them. The most common state is given as a count only; every
    other state lists its hosts.
    """
    lines = []
    for name in names:
        by_state, logged_in = {}, []
        for host, host_states in zip(hosts, states):
            if host_states is None:
                continue
            state = host_states.get(name)
            by_state.setdefault(state and state["password"], []).append(host)
            if state and state["logged_in"]:
                logged_in.append(host)
        if not by_state:
            continue
        ordered = sorted(by_state.items(), key=lambda item: -len(item[1]))
        parts = [f"{LABELS.get(key, key)} {len(group)}" + (f": {_host_list(group)}" if index else "")
                 for index, (key, group) in enumerate(ordered)]
        if logged_in:
            parts.append(f"logged in on {len(logged_in)}"
                         + (f": {_host_list(logged_in)}" if len(logged_in) <= HOST_LIST_LIMIT else ""))
        lines.append(f"{name}: " + " | ".join(parts))
    if failed:
        lines.append(f"failed or unreachable ({len(failed)}): {_host_list(list(failed))}")
    return lines


def contest_wipe_summary(hosts, results, account, failed):
    """Summarize remove-user.yml across machines.

    results lists each host's contest_owned_files result, or None.
    """
    failed = list(failed)
    lines = [f"{account} and its files are gone from {len(hosts) - len(failed)} of {len(hosts)} machines"]
    stray = [f"{host} ({result['removed_count']})" for host, result in zip(hosts, results)
             if result and result.get("removed_count")]
    if stray:
        lines.append(f"files outside the home directory removed on {len(stray)}: {_host_list(stray)}")
    unreadable = [host for host, result in zip(hosts, results) if result and result.get("errors")]
    if unreadable:
        lines.append(f"find could not read some paths on {len(unreadable)}: {_host_list(unreadable)}")
    if failed:
        lines.append(f"failed or unreachable ({len(failed)}): {_host_list(failed)}")
    return lines


class FilterModule:
    def filters(self):
        return {
            "contest_account_clashes": contest_account_clashes,
            "contest_lock_changes": contest_lock_changes,
            "contest_access_problems": contest_access_problems,
            "contest_access_summary": contest_access_summary,
            "contest_wipe_summary": contest_wipe_summary,
        }
