"""Filters for collect-files.yml."""

HOST_LIST_LIMIT = 20


def _host_list(hosts):
    shown = ", ".join(hosts[:HOST_LIST_LIMIT])
    hidden = len(hosts) - HOST_LIST_LIMIT
    return shown + (f" and {hidden} more" if hidden > 0 else "")


def _size(count):
    if count < 1024:
        return f"{count} B"
    for unit in ("KiB", "MiB", "GiB"):
        count /= 1024
        if count < 1024 or unit == "GiB":
            return f"{count:.1f} {unit}"


def contest_collect_summary(hosts, results, dest_dir, failed):
    """Summarize collect-files.yml across machines.

    results lists each host's collect_result, or None for a host that never
    set one: {"state": "collected", "files": n, "bytes": n, "warnings":
    bool}, {"state": "missing"} or {"state": "kept"}. "mismatched": true
    marks a machine whose archive from an earlier run did not match its
    manifest and was not kept.
    """
    failed = list(failed)
    collected = [(host, result) for host, result in zip(hosts, results)
                 if result and result["state"] == "collected"]
    by_state = {}
    for host, result in zip(hosts, results):
        if result and result["state"] != "collected":
            by_state.setdefault(result["state"], []).append(host)

    files = sum(result["files"] for _, result in collected)
    size = sum(result["bytes"] for _, result in collected)
    lines = [f"collected {len(collected)} of {len(hosts)} machines into {dest_dir}: "
             f"{files} files, {_size(size)}"]
    empty = [host for host, result in collected if result["files"] == 0]
    if empty:
        lines.append(f"no files in the path on {len(empty)}: {_host_list(empty)}")
    warned = [host for host, result in collected if result.get("warnings")]
    if warned:
        lines.append(f"tar warned, e.g. of files changing while it read them, on {len(warned)}: "
                     f"{_host_list(warned)}")
    mismatched = [host for host, result in zip(hosts, results) if result and result.get("mismatched")]
    if mismatched:
        lines.append(f"earlier archive unreadable or not matching its manifest, collected again, "
                     f"on {len(mismatched)}: {_host_list(mismatched)}")
    if by_state.get("kept"):
        lines.append(f"already collected, archive kept on {len(by_state['kept'])}: "
                     f"{_host_list(by_state['kept'])}")
    if by_state.get("missing"):
        lines.append(f"no such path on {len(by_state['missing'])}: {_host_list(by_state['missing'])}")
    if failed:
        lines.append(f"failed or unreachable ({len(failed)}): {_host_list(failed)}")
    return lines


class FilterModule:
    def filters(self):
        return {"contest_collect_summary": contest_collect_summary}
