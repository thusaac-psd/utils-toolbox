#!/usr/bin/python
"""Remove every file a UID owns on the machine's local filesystems."""

DOCUMENTATION = r"""
module: contest_owned_files
short_description: Remove every file a UID owns on the local filesystems
description:
  - Runs GNU find on each local, writable filesystem, removes the files and
    empty directories that I(uid) owns, then searches again and returns what
    is left.
  - find never crosses into another filesystem and mount points are never
    removed, so network shares, removable media under /media and other users'
    runtime directories are left alone. Paths longer than PATH_MAX and names
    with newlines are handled.
options:
  uid:
    description: The UID whose files to remove.
    type: int
    required: true
  remove:
    description: Remove the files. When false, or in check mode, only search.
    type: bool
    default: true
"""

RETURN = r"""
filesystems:
  description: Mount points searched.
  type: list
removed_count:
  description: Number of files and directories removed.
  type: int
removed:
  description: The first 50 paths removed, long ones shortened in the middle.
  type: list
remaining_count:
  description: Number of paths the UID still owns after removal.
  type: int
remaining:
  description: The first 50 paths the UID still owns, shortened like removed.
  type: list
errors:
  description: Messages from find, such as mount points it could not read.
  type: list
"""

import os
import re

from ansible.module_utils.basic import AnsibleModule

# Local filesystems a user can write to. Removable media, network shares, FUSE
# and pseudo filesystems such as proc and cgroup are left out.
LOCAL_FSTYPES = {"btrfs", "ext2", "ext3", "ext4", "f2fs", "jfs", "mqueue",
                 "overlay", "tmpfs", "xfs", "zfs"}
REMOVABLE_MEDIA = ("/media", "/run/media")
SAMPLE_SIZE = 50
SHOWN_PATH_LENGTH = 200


def unescape(field):
    """Decode the octal escapes /proc/self/mountinfo uses for spaces and such."""
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), field)


def read_mounts():
    """Return (path, fstype, read_only) for every mount, in mount order."""
    mounts = []
    with open("/proc/self/mountinfo") as mountinfo:
        for line in mountinfo:
            fields = line.split()
            separator = fields.index("-")
            mounts.append((unescape(fields[4]), fields[separator + 1], "ro" in fields[5].split(",")))
    return mounts


def is_under(path, top):
    return path == top or path.startswith(top.rstrip("/") + "/")


def search_roots(mounts, uid):
    roots = []
    for path, fstype, read_only in mounts:
        if fstype not in LOCAL_FSTYPES or read_only or path in roots:
            continue
        if any(is_under(path, media) for media in REMOVABLE_MEDIA):
            continue
        # Other users' runtime directories are private to them, and root
        # cannot even stat the FUSE mounts (gvfs, document portal) inside.
        runtime = re.match(r"^/run/user/(\d+)(/|$)", path)
        if runtime and int(runtime.group(1)) != uid:
            continue
        roots.append(path)
    return roots


def glob_escape(path):
    return re.sub(r"([*?\[\]\\])", r"\\\1", path)


def run_find(module, root, mount_points, uid, remove):
    argv = ["find", root, "-xdev", "-mindepth", "1", "-uid", str(uid)]
    # find visits a mount point inside root without descending into it; never
    # report or remove one, whoever owns it.
    for mount_point in mount_points:
        if mount_point != root and is_under(mount_point, root):
            argv += ["!", "-path", glob_escape(mount_point)]
    if remove:
        # -delete works depth first, so a directory is empty by the time it is
        # tested unless it holds files of other users.
        argv += ["(", "!", "-type", "d", "-o", "-empty", ")", "-delete"]
    argv.append("-print0")
    rc, out, err = module.run_command(argv, encoding=None)
    paths = [path.decode("utf-8", "backslashreplace") for path in out.split(b"\0") if path]
    errors = err.decode("utf-8", "backslashreplace").splitlines() if rc else []
    return paths, errors


def sample(paths):
    """The first paths, each cut to a readable length."""
    half = SHOWN_PATH_LENGTH // 2
    return [path if len(path) <= SHOWN_PATH_LENGTH else path[:half] + "..." + path[-half:]
            for path in paths[:SAMPLE_SIZE]]


def main():
    module = AnsibleModule(
        argument_spec={"uid": {"type": "int", "required": True},
                       "remove": {"type": "bool", "default": True}},
        supports_check_mode=True,
    )
    uid = module.params["uid"]
    if uid < 1000:
        module.fail_json(msg="Refusing to remove the files of system UID %d." % uid)
    remove = module.params["remove"] and not module.check_mode

    mounts = read_mounts()
    mount_points = [path for path, _, _ in mounts]
    roots = [root for root in search_roots(mounts, uid) if os.path.isdir(root)]

    removed, remaining, errors = [], [], []
    for root in roots:
        if remove:
            paths, messages = run_find(module, root, mount_points, uid, remove=True)
            removed += paths
            errors += messages
        paths, messages = run_find(module, root, mount_points, uid, remove=False)
        remaining += paths
        errors += messages

    module.exit_json(
        changed=bool(removed) or (module.check_mode and module.params["remove"] and bool(remaining)),
        filesystems=roots,
        removed_count=len(removed),
        removed=sample(removed),
        remaining_count=len(remaining),
        remaining=sample(remaining),
        errors=errors,
    )


if __name__ == "__main__":
    main()
